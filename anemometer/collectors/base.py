"""Building blocks shared by the collectors.

A collector turns a source's statistics into

* :class:`ReviewRow` -- one per query (``global_query_review``), and
* history rows -- one per query, host and time window
  (``global_query_review_history``), as column -> value dicts,

and remembers where it stopped in a small JSON *state*. :class:`StorageWriter`
saves rows and state in one transaction, so a failed run is simply repeated.
"""

from __future__ import annotations

import importlib
import json
import math
import statistics
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from typing import Any, ClassVar

from anemometer.db import Connection

__all__ = [
    "Collector",
    "CollectorError",
    "Event",
    "Result",
    "ReviewRow",
    "StorageWriter",
    "collector_class",
    "metric_columns",
    "register",
    "summarize_events",
    "to_storage_time",
]

HistoryRow = dict[str, Any]

STATE_TABLE = "anemometer_collector_state"

_COLLECTORS: dict[str, type[Collector]] = {}


class CollectorError(Exception):
    """A collector is misconfigured or its source can't be read."""


@dataclass
class ReviewRow:
    checksum: str
    fingerprint: str
    sample: str
    first_seen: datetime
    last_seen: datetime


@dataclass
class Result:
    reviews: list[ReviewRow] = field(default_factory=list)
    history: list[HistoryRow] = field(default_factory=list)
    state: dict[str, Any] = field(default_factory=dict)


@dataclass
class Event:
    """One observed execution (for sources that log single operations)."""

    checksum: str
    fingerprint: str
    sample: str
    ts: datetime  # timezone-aware
    hostname: str
    db: str | None = None
    user: str | None = None
    client: str | None = None
    query_time: float = 0.0  # seconds
    rows_sent: int | None = None
    rows_examined: int | None = None
    rows_affected: int | None = None
    full_scan: bool | None = None
    filesort: bool | None = None


def to_storage_time(moment: datetime, tz: tzinfo | None) -> datetime:
    """Convert an aware datetime to the naive local time stored in the review tables.

    pt-query-digest stores the slow log's (server local) times, and the UI's
    relative dates use local time too, so collectors do the same; ``tz``
    overrides the local zone.
    """
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz).replace(tzinfo=None)


def _percentile(values: Sequence[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1)]


def metric_columns(name: str, values: Sequence[float]) -> dict[str, float]:
    """``<name>_sum/_min/_max/_pct_95/_stddev/_median`` for a list of values."""
    if not values:
        return {}
    return {
        f"{name}_sum": sum(values),
        f"{name}_min": min(values),
        f"{name}_max": max(values),
        f"{name}_pct_95": _percentile(values, 0.95),
        f"{name}_stddev": statistics.pstdev(values),
        f"{name}_median": statistics.median(values),
    }


def summarize_events(events: Iterable[Event], tz: tzinfo | None) -> Result:
    """Group events by query and host into review and history rows.

    Each group becomes one history row whose window is the time span of its
    events, the way pt-query-digest summarizes one run of a slow log.
    """
    groups: dict[tuple[str, str], list[Event]] = {}
    for event in events:
        groups.setdefault((event.checksum, event.hostname), []).append(event)

    result = Result()
    reviews: dict[str, ReviewRow] = {}
    for (checksum, hostname), group in groups.items():
        group.sort(key=lambda e: e.ts)
        first, last = group[0], group[-1]
        row: HistoryRow = {
            "hostname_max": hostname,
            "db_max": last.db,
            "user_max": last.user,
            "ip_max": last.client,
            "checksum": checksum,
            "sample": last.sample,
            "ts_min": to_storage_time(first.ts, tz),
            "ts_max": to_storage_time(last.ts, tz),
            "ts_cnt": len(group),
        }
        row.update(metric_columns("Query_time", [e.query_time for e in group]))
        for column, attribute in (
            ("Rows_sent", "rows_sent"),
            ("Rows_examined", "rows_examined"),
            ("Rows_affected", "rows_affected"),
        ):
            values = [getattr(e, attribute) for e in group if getattr(e, attribute) is not None]
            row.update(metric_columns(column, values))
        for column, attribute in (("Full_scan", "full_scan"), ("Filesort", "filesort")):
            flags = [getattr(e, attribute) for e in group if getattr(e, attribute) is not None]
            if flags:
                row[f"{column}_cnt"] = len(flags)
                row[f"{column}_sum"] = sum(flags)
        result.history.append(row)

        review = reviews.get(checksum)
        first_seen, last_seen = row["ts_min"], row["ts_max"]
        if review is None:
            reviews[checksum] = ReviewRow(
                checksum, last.fingerprint, last.sample, first_seen, last_seen
            )
        else:
            review.first_seen = min(review.first_seen, first_seen)
            if last_seen >= review.last_seen:
                review.last_seen, review.sample = last_seen, last.sample
    result.reviews = list(reviews.values())
    return result


class Collector(ABC):
    """Reads one source. Subclasses register with :func:`register`."""

    dbms: ClassVar[str]

    def __init__(self, name: str, settings: Mapping[str, Any]) -> None:
        self.name = name
        self.settings = settings
        tz = settings.get("timezone")
        if tz is None:
            self.tz: tzinfo | None = None
        else:
            from zoneinfo import ZoneInfo

            self.tz = ZoneInfo(tz)

    def setting(self, key: str) -> Any:
        try:
            return self.settings[key]
        except KeyError:
            raise CollectorError(f"collector {self.name!r}: missing setting {key!r}") from None

    @abstractmethod
    def collect(self, state: Mapping[str, Any]) -> Result:
        """Read what is new since ``state`` and return rows plus the new state."""


def register(cls: type[Collector]) -> type[Collector]:
    _COLLECTORS[cls.dbms] = cls
    return cls


def collector_class(dbms: str) -> type[Collector]:
    if dbms not in _COLLECTORS:
        try:
            importlib.import_module(f"anemometer.collectors.{dbms}")
        except ModuleNotFoundError as exc:
            if exc.name == f"anemometer.collectors.{dbms}":
                raise CollectorError(f"no collector for {dbms!r}") from None
            raise CollectorError(f"driver for {dbms} is not installed ({exc.name})") from exc
    return _COLLECTORS[dbms]


class StorageWriter:
    """Writes collector results into one datasource's review tables."""

    def __init__(self, connection: Connection, fact_table: str, dimension_table: str) -> None:
        self.connection = connection
        self.fact_table = fact_table
        self.dimension_table = dimension_table

    def ensure_state_table(self) -> None:
        self.connection.execute(
            f"CREATE TABLE IF NOT EXISTS `{STATE_TABLE}` ("
            " name VARCHAR(64) NOT NULL PRIMARY KEY,"
            " state LONGTEXT NOT NULL,"
            " updated_at DATETIME NOT NULL"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        )

    def load_state(self, name: str) -> dict[str, Any]:
        row = self.connection.fetch_one(
            f"SELECT state FROM `{STATE_TABLE}` WHERE name = %s", [name]
        )
        return json.loads(row["state"]) if row else {}

    def save(self, name: str, result: Result) -> None:
        """Store rows and the new state atomically (re-running is harmless)."""
        with self.connection.transaction():
            for review in result.reviews:
                # Keep existing reviews; widen first/last seen; keep the newest sample.
                # (sample is assigned before last_seen, so it compares with the old value)
                self.connection.execute(
                    f"INSERT INTO `{self.fact_table}`"
                    " (checksum, fingerprint, sample, first_seen, last_seen)"
                    " VALUES (%s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE"
                    " fingerprint = VALUES(fingerprint),"
                    " sample = IF(VALUES(last_seen) >= IFNULL(last_seen, VALUES(last_seen)),"
                    "   VALUES(sample), sample),"
                    " first_seen = LEAST(IFNULL(first_seen, VALUES(first_seen)),"
                    "   VALUES(first_seen)),"
                    " last_seen = GREATEST(IFNULL(last_seen, VALUES(last_seen)),"
                    "   VALUES(last_seen))",
                    [
                        review.checksum,
                        review.fingerprint,
                        review.sample,
                        review.first_seen,
                        review.last_seen,
                    ],
                )
            for row in result.history:
                columns = list(row)
                names = ", ".join(f"`{c}`" for c in columns)
                placeholders = ", ".join(["%s"] * len(columns))
                updates = ", ".join(f"`{c}` = VALUES(`{c}`)" for c in columns)
                self.connection.execute(
                    f"INSERT INTO `{self.dimension_table}` ({names}) VALUES ({placeholders})"
                    f" ON DUPLICATE KEY UPDATE {updates}",
                    [row[c] for c in columns],
                )
            self.connection.execute(
                f"INSERT INTO `{STATE_TABLE}` (name, state, updated_at) VALUES (%s, %s, NOW())"
                " ON DUPLICATE KEY UPDATE state = VALUES(state), updated_at = NOW()",
                [name, json.dumps(result.state, default=str)],
            )

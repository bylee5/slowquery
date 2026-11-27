"""PostgreSQL collector: snapshots of ``pg_stat_statements`` (PostgreSQL 10+).

Settings (``COLLECTORS`` entry)::

    {
        "dbms": "postgresql",
        "datasource": "pg",             # storage DATASOURCES entry
        "hostname": "pg1.example.com",  # shown as the query's host
        "host": "pg1.example.com", "port": 5432,
        "user": "anemometer", "password": os.environ["PG_PASSWORD"],
        "db": "postgres",               # where the pg_stat_statements extension is created
        "databases": ["app"],           # optional; default: all databases
        "timezone": "Asia/Seoul",       # optional; default: local time
    }

``pg_stat_statements`` keeps running totals, so each run stores the change
since the previous run as one history row per query, spanning the time
between the two runs. The first run only records a baseline. A statistics
reset (or a statement evicted and re-added) is detected when a counter goes
down; the current totals are then used. Needs ``shared_preload_libraries =
'pg_stat_statements'``, ``CREATE EXTENSION pg_stat_statements`` and the
``pg_read_all_stats`` role for the collector's account.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from anemometer import postgres
from anemometer.collectors.base import Collector, Result, ReviewRow, register, to_storage_time

__all__ = ["PostgresCollector", "result_from_snapshots"]

STATEMENTS = """
SELECT s.queryid::text AS queryid, d.datname, r.rolname, s.userid::text AS userid,
       {toplevel} AS toplevel, s.query, s.calls, s.{total_time} AS total_time, s.rows
FROM pg_stat_statements s
JOIN pg_database d ON d.oid = s.dbid
LEFT JOIN pg_roles r ON r.oid = s.userid
WHERE s.queryid IS NOT NULL AND s.query NOT LIKE '%/* anemometer */%'
"""

Snapshot = dict[str, list[float]]  # key -> [calls, total_time (ms), rows]


def checksum(database: str, queryid: str) -> str:
    """32 hex digits for a statement in a database."""
    return hashlib.md5(f"{database}\n{queryid}".encode()).hexdigest().upper()


def _key(row: Mapping[str, Any]) -> str:
    return f"{row['datname']}\n{row['queryid']}\n{row['userid']}\n{row['toplevel']}"


def result_from_snapshots(
    rows: Iterable[Mapping[str, Any]],
    previous: Mapping[str, list[float]],
    since: datetime,
    until: datetime,
    hostname: str,
    tz: Any,
) -> tuple[Result, Snapshot]:
    """History rows for what changed between ``previous`` and the current ``rows``."""
    snapshot: Snapshot = {}
    totals: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        current = [float(row["calls"]), float(row["total_time"]), float(row["rows"])]
        key = _key(row)
        snapshot[key] = current
        before = previous.get(key, [0.0, 0.0, 0.0])
        if current[0] < before[0]:  # reset or evicted: count from zero
            before = [0.0, 0.0, 0.0]
        calls, total_time, returned = (now - then for now, then in zip(current, before))
        if calls <= 0:
            continue
        total = totals.setdefault(
            (row["datname"], row["queryid"]),
            {"calls": 0.0, "time": 0.0, "rows": 0.0, "query": row["query"], "user": None},
        )
        total["calls"] += calls
        total["time"] += total_time
        total["rows"] += returned
        total["user"] = total["user"] or row["rolname"]

    result = Result()
    ts_min, ts_max = to_storage_time(since, tz), to_storage_time(until, tz)
    for (database, queryid), total in totals.items():
        digest = checksum(database, queryid)
        result.history.append(
            {
                "hostname_max": hostname,
                "db_max": database,
                "user_max": total["user"],
                "checksum": digest,
                "sample": total["query"],
                "ts_min": ts_min,
                "ts_max": ts_max,
                "ts_cnt": int(total["calls"]),
                "Query_time_sum": total["time"] / 1000,
                "Rows_sent_sum": total["rows"],
            }
        )
        result.reviews.append(ReviewRow(digest, total["query"], total["query"], ts_min, ts_max))
    return result, snapshot


@register
class PostgresCollector(Collector):
    dbms = "postgresql"

    def collect(self, state: Mapping[str, Any]) -> Result:
        hostname = self.setting("hostname")
        databases = set(self.settings.get("databases") or [])
        with postgres.connect(self.settings) as connection:
            version = connection.info.server_version
            sql = STATEMENTS.format(
                total_time="total_exec_time" if version >= 130000 else "total_time",
                toplevel="s.toplevel" if version >= 140000 else "true",
            )
            rows = [
                row
                for row in postgres.fetch_all(connection, sql)
                if not databases or row["datname"] in databases
            ]
            now = postgres.fetch_all(connection, "SELECT now() AS now")[0]["now"]

        if "snapshot_at" not in state:  # first run: baseline only
            _, snapshot = result_from_snapshots(rows, {}, now, now, hostname, self.tz)
            return Result(state={"snapshot_at": now.isoformat(), "snapshot": snapshot})

        since = datetime.fromisoformat(state["snapshot_at"])
        result, snapshot = result_from_snapshots(
            rows, state.get("snapshot", {}), since, now, hostname, self.tz
        )
        result.state = {"snapshot_at": now.isoformat(), "snapshot": snapshot}
        return result

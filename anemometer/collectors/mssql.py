"""MSSQL collector: reads Query Store runtime statistics (SQL Server 2016+).

Settings (``COLLECTORS`` entry)::

    {
        "dbms": "mssql",
        "datasource": "mssql",          # storage DATASOURCES entry
        "hostname": "sql1.example.com", # shown as the query's host
        "host": "sql1.example.com", "port": 1433,
        "user": "anemometer", "password": os.environ["MSSQL_PASSWORD"],
        "databases": ["app"],           # optional; default: user databases with Query Store on
        "timezone": "Asia/Seoul",       # optional; default: local time
    }

Query Store already keeps statistics per time interval
(``INTERVAL_LENGTH_MINUTES``), so each interval becomes one history row per
query. The interval in progress is read again on the next run and its row
updated. The account needs ``VIEW DATABASE STATE`` on the databases.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

from anemometer import mssql
from anemometer.collectors.base import (
    Collector,
    Result,
    ReviewRow,
    register,
    to_storage_time,
)

__all__ = ["MSSQLCollector", "result_from_runtime_stats"]

RUNTIME_STATS = """
SELECT CONVERT(varchar(16), q.query_hash, 2) AS query_hash,
       qt.query_sql_text,
       CONVERT(datetime2, SWITCHOFFSET(i.start_time, 0)) AS start_time,
       CONVERT(datetime2, SWITCHOFFSET(i.end_time, 0)) AS end_time,
       CASE WHEN i.end_time <= SYSDATETIMEOFFSET() THEN 1 ELSE 0 END AS closed,
       rs.count_executions,
       rs.avg_duration, rs.min_duration, rs.max_duration,
       rs.avg_rowcount, rs.min_rowcount, rs.max_rowcount,
       rs.avg_logical_io_reads, rs.min_logical_io_reads, rs.max_logical_io_reads,
       CONVERT(datetime2, SWITCHOFFSET(rs.last_execution_time, 0)) AS last_execution_time
FROM {db}.sys.query_store_runtime_stats rs
JOIN {db}.sys.query_store_runtime_stats_interval i
  ON i.runtime_stats_interval_id = rs.runtime_stats_interval_id
JOIN {db}.sys.query_store_plan p ON p.plan_id = rs.plan_id
JOIN {db}.sys.query_store_query q ON q.query_id = p.query_id
JOIN {db}.sys.query_store_query_text qt ON qt.query_text_id = q.query_text_id
WHERE i.end_time > TODATETIMEOFFSET(%s, 0)
  AND q.is_internal_query = 0
  AND qt.query_sql_text NOT LIKE '%%/* anemometer */%%'
"""

DATABASES = (
    "SELECT name FROM sys.databases WHERE is_query_store_on = 1 AND database_id > 4 ORDER BY name"
)
EPOCH = datetime(1900, 1, 1)


def checksum(database: str, query_hash: str) -> str:
    """32 hex digits: the same statement in two databases is two queries."""
    return hashlib.md5(f"{database}\n{query_hash}".encode()).hexdigest().upper()


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=timezone.utc)


def result_from_runtime_stats(
    rows: Iterable[Mapping[str, Any]], database: str, hostname: str, tz: Any
) -> Result:
    """Combine Query Store rows (one per plan and execution type) per query and interval.

    Durations are in microseconds; logical reads (8 KB pages) are stored as
    ``Rows_examined``.
    """
    groups: dict[tuple[str, datetime, datetime], list[Mapping[str, Any]]] = {}
    for row in rows:
        key = (row["query_hash"], row["start_time"], row["end_time"])
        groups.setdefault(key, []).append(row)

    result = Result()
    reviews: dict[str, ReviewRow] = {}
    for (query_hash, start, end), group in groups.items():
        count = sum(r["count_executions"] for r in group)
        # without the "(@p1 int, ...)" declaration Query Store keeps in front
        text = mssql.strip_parameters(group[0]["query_sql_text"])
        digest = checksum(database, query_hash)
        ts_min, ts_max = to_storage_time(_utc(start), tz), to_storage_time(_utc(end), tz)
        result.history.append(
            {
                "hostname_max": hostname,
                "db_max": database,
                "checksum": digest,
                "sample": text,
                "ts_min": ts_min,
                "ts_max": ts_max,
                "ts_cnt": count,
                "Query_time_sum": sum(r["avg_duration"] * r["count_executions"] for r in group)
                / 1e6,
                "Query_time_min": min(r["min_duration"] for r in group) / 1e6,
                "Query_time_max": max(r["max_duration"] for r in group) / 1e6,
                "Rows_sent_sum": sum(r["avg_rowcount"] * r["count_executions"] for r in group),
                "Rows_sent_min": min(r["min_rowcount"] for r in group),
                "Rows_sent_max": max(r["max_rowcount"] for r in group),
                "Rows_examined_sum": sum(
                    r["avg_logical_io_reads"] * r["count_executions"] for r in group
                ),
                "Rows_examined_min": min(r["min_logical_io_reads"] for r in group),
                "Rows_examined_max": max(r["max_logical_io_reads"] for r in group),
            }
        )
        last = to_storage_time(_utc(max(r["last_execution_time"] for r in group)), tz)
        review = reviews.get(digest)
        if review is None:
            reviews[digest] = ReviewRow(digest, text, text, ts_min, last)
        else:
            review.first_seen = min(review.first_seen, ts_min)
            review.last_seen = max(review.last_seen, last)
    result.reviews = list(reviews.values())
    return result


@register
class MSSQLCollector(Collector):
    dbms = "mssql"

    def collect(self, state: Mapping[str, Any]) -> Result:
        hostname = self.setting("hostname")
        closed: dict[str, str] = dict(state.get("closed_until", {}))
        result = Result()
        connection = mssql.connect(self.settings)
        try:
            databases = self.settings.get("databases") or [
                row["name"] for row in mssql.fetch_all(connection, DATABASES)
            ]
            for database in databases:
                since = datetime.fromisoformat(closed[database]) if database in closed else EPOCH
                rows = mssql.fetch_all(
                    connection,
                    RUNTIME_STATS.format(db=mssql.quote_name(database)),
                    [since.isoformat(sep=" ")],
                )
                part = result_from_runtime_stats(rows, database, hostname, self.tz)
                result.history += part.history
                result.reviews += part.reviews
                ends = [row["end_time"] for row in rows if row["closed"]]
                if ends:
                    closed[database] = max(ends).isoformat()
        finally:
            connection.close()
        result.state = {"closed_until": closed}
        return result

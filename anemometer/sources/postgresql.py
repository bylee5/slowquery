"""PostgreSQL: EXPLAIN (never ANALYZE), table definitions and statistics.

Connection details returned by the ``PLUGINS["explain"]`` callback::

    {"dbms": "postgresql", "host": "pg1", "port": 5432, "user": "...", "password": "..."}

``db`` defaults to the history row's ``db_max``. Statements collected from
``pg_stat_statements`` contain ``$1``-style placeholders instead of values;
PostgreSQL 16+ can plan them with ``EXPLAIN (GENERIC_PLAN)``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import psycopg

from anemometer import postgres
from anemometer.explain import ExplainError, SourceExplainer, register
from anemometer.sql.table_parser import parse_tables

__all__ = ["PostgresExplainer"]

REQUIRED_FIELDS = ("host", "user", "password")
_PLACEHOLDER = re.compile(r"\$\d+")

COLUMNS = """
SELECT column_name, data_type, character_maximum_length, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = %s AND table_name = %s
ORDER BY ordinal_position
"""
INDEXES = (
    "SELECT indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = %s ORDER BY indexname"
)
STATUS = """
SELECT schemaname || '.' || relname AS "Name", n_live_tup, n_dead_tup, seq_scan, idx_scan,
       last_vacuum, last_autovacuum, last_analyze, last_autoanalyze,
       pg_size_pretty(pg_relation_size(relid)) AS table_size,
       pg_size_pretty(pg_total_relation_size(relid)) AS total_size
FROM pg_stat_user_tables
WHERE schemaname = %s AND relname = %s
"""


def _split_name(name: str) -> tuple[str, str]:
    parts = [part.strip('"') for part in name.split(".")]
    return ("public", parts[-1]) if len(parts) == 1 else (parts[-2], parts[-1])


@register
class PostgresExplainer(SourceExplainer):
    dbms = "postgresql"

    def __init__(self, connection: psycopg.Connection, query: str) -> None:
        self._connection = connection
        self.query = query

    @classmethod
    def connect(
        cls, info: Mapping[str, Any], sample: Mapping[str, Any], *, timeout: float
    ) -> PostgresExplainer:
        for field in REQUIRED_FIELDS:
            if info.get(field) is None:
                raise ExplainError(f"Missing field {field}")
        database = info.get("db") or sample.get("db_max")
        try:
            connection = postgres.connect(info, database=database, timeout=timeout)
        except psycopg.Error as exc:
            raise ExplainError(f"Connection error: {exc}") from exc
        return cls(connection, sample.get("sample") or "")

    def close(self) -> None:
        self._connection.close()

    def tables(self) -> list[tuple[str, str]]:
        """(schema, table) pairs referenced by the statement (best effort)."""
        return list(dict.fromkeys(_split_name(name) for name in parse_tables(self.query)))

    def explain(self) -> str:
        options = ""
        if _PLACEHOLDER.search(self.query):
            if self._connection.info.server_version < 160000:
                return (
                    "Execution plans for statements with $1-style parameters need"
                    " PostgreSQL 16 or later (EXPLAIN (GENERIC_PLAN)).\n"
                )
            options = "(GENERIC_PLAN) "
        try:
            # EXPLAIN without ANALYZE plans only; roll back regardless.
            with self._connection.transaction(force_rollback=True):
                rows = postgres.fetch_all(self._connection, f"EXPLAIN {options}{self.query}")
        except psycopg.Error as exc:
            return f"{exc}".rstrip() + "\n"
        return "\n".join(row["QUERY PLAN"] for row in rows) + "\n"

    def definitions(self) -> str:
        blocks = []
        for schema, table in self.tables():
            try:
                columns = postgres.fetch_all(self._connection, COLUMNS, [schema, table])
                indexes = postgres.fetch_all(self._connection, INDEXES, [schema, table])
            except psycopg.Error:
                continue
            if not columns:
                continue
            lines = [f"TABLE {schema}.{table}"]
            for column in columns:
                data_type = column["data_type"]
                if column["character_maximum_length"]:
                    data_type += f"({column['character_maximum_length']})"
                line = f"  {column['column_name']} {data_type}"
                if column["is_nullable"] == "NO":
                    line += " NOT NULL"
                if column["column_default"] is not None:
                    line += f" DEFAULT {column['column_default']}"
                lines.append(line)
            lines += [f"{index['indexdef']};" for index in indexes]
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def status(self) -> str:
        blocks = []
        for schema, table in self.tables():
            try:
                rows = postgres.fetch_all(self._connection, STATUS, [schema, table])
            except psycopg.Error:
                continue
            if rows:
                blocks.append(
                    "".join(
                        f"{key:>20} : {'' if value is None else value}\n"
                        for key, value in rows[0].items()
                    )
                )
        return "\n\n".join(blocks)

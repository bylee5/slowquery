"""SQL Server: plans from Query Store, table definitions and sizes from the catalog.

Connection details returned by the ``PLUGINS["explain"]`` callback::

    {"dbms": "mssql", "host": "sql1", "port": 1433, "user": "...", "password": "..."}

``db`` defaults to the history row's ``db_max``. The account needs
``VIEW DATABASE STATE``. The plan shown is the most recent one Query Store
recorded for the statement; nothing is executed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pymssql

from anemometer import mssql
from anemometer.explain import ExplainError, SourceExplainer, register
from anemometer.sql.table_parser import parse_tables

__all__ = ["MSSQLExplainer"]

REQUIRED_FIELDS = ("host", "user", "password")

# Samples are stored without the "(@p1 int, ...)" declaration Query Store keeps
# in front of parameterized statements: find candidates by the end of the text
# and compare them exactly in Python.
PLAN = """
SELECT TOP 20 qt.query_sql_text, p.query_plan
FROM sys.query_store_plan p
JOIN sys.query_store_query q ON q.query_id = p.query_id
JOIN sys.query_store_query_text qt ON qt.query_text_id = q.query_text_id
WHERE qt.query_sql_text = %s
   OR (qt.query_sql_text LIKE '(@%%' AND RIGHT(qt.query_sql_text, LEN(%s + 'x') - 1) = %s)
ORDER BY p.last_execution_time DESC
"""
COLUMNS = """
SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, NUMERIC_SCALE,
       IS_NULLABLE
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
ORDER BY ORDINAL_POSITION
"""
INDEXES = """
SELECT i.name, i.type_desc, i.is_unique, i.is_primary_key,
       STRING_AGG(c.name, ', ') WITHIN GROUP (ORDER BY ic.key_ordinal) AS columns
FROM sys.indexes i
JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE i.object_id = OBJECT_ID(%s) AND ic.is_included_column = 0
GROUP BY i.name, i.type_desc, i.is_unique, i.is_primary_key
ORDER BY i.is_primary_key DESC, i.name
"""
SIZES = """
SELECT SUM(CASE WHEN index_id IN (0, 1) THEN row_count ELSE 0 END) AS row_count,
       SUM(reserved_page_count) * 8 AS reserved_kb,
       SUM(used_page_count) * 8 AS used_kb,
       SUM(CASE WHEN index_id IN (0, 1) THEN in_row_data_page_count ELSE 0 END) * 8 AS data_kb
FROM sys.dm_db_partition_stats
WHERE object_id = OBJECT_ID(%s)
"""


def _split_name(name: str) -> tuple[str, str]:
    parts = [part.strip("[]") for part in name.split(".")]
    return ("dbo", parts[-1]) if len(parts) == 1 else (parts[-2], parts[-1])


def _column_type(row: Mapping[str, Any]) -> str:
    data_type = row["DATA_TYPE"]
    length = row["CHARACTER_MAXIMUM_LENGTH"]
    if length is not None:
        return f"{data_type}({'max' if length == -1 else length})"
    if data_type in ("decimal", "numeric"):
        return f"{data_type}({row['NUMERIC_PRECISION']},{row['NUMERIC_SCALE']})"
    return data_type


@register
class MSSQLExplainer(SourceExplainer):
    dbms = "mssql"

    def __init__(self, connection: pymssql.Connection, query: str) -> None:
        self._connection = connection
        self.query = query

    @classmethod
    def connect(
        cls, info: Mapping[str, Any], sample: Mapping[str, Any], *, timeout: float
    ) -> MSSQLExplainer:
        for field in REQUIRED_FIELDS:
            if info.get(field) is None:
                raise ExplainError(f"Missing field {field}")
        database = info.get("db") or sample.get("db_max")
        try:
            connection = mssql.connect(info, database=database, timeout=timeout)
        except pymssql.Error as exc:
            raise ExplainError(f"Connection error: {exc}") from exc
        return cls(connection, sample.get("sample") or "")

    def close(self) -> None:
        self._connection.close()

    def tables(self) -> list[tuple[str, str]]:
        """(schema, table) pairs referenced by the statement (best effort)."""
        names = dict.fromkeys(
            _split_name(name) for name in parse_tables(mssql.strip_parameters(self.query))
        )
        return list(names)

    def explain(self) -> str:
        try:
            rows = mssql.fetch_all(self._connection, PLAN, [self.query] * 3)
        except pymssql.Error as exc:
            return f"{exc}\n"
        statement = mssql.strip_parameters(self.query)
        plans = [
            row["query_plan"]
            for row in rows
            if row["query_plan"] and mssql.strip_parameters(row["query_sql_text"]) == statement
        ]
        if not plans:
            return "no plan in Query Store for this statement\n"
        return mssql.render_showplan(plans[0])

    def definitions(self) -> str:
        blocks = []
        for schema, table in self.tables():
            name = f"{schema}.{table}"
            try:
                columns = mssql.fetch_all(self._connection, COLUMNS, [schema, table])
                indexes = mssql.fetch_all(self._connection, INDEXES, [name])
            except pymssql.Error:
                continue
            if not columns:
                continue
            lines = [f"TABLE {name}"]
            lines += [
                f"  {c['COLUMN_NAME']} {_column_type(c)}"
                + ("" if c["IS_NULLABLE"] == "YES" else " NOT NULL")
                for c in columns
            ]
            for index in indexes:
                kind = (
                    "PRIMARY KEY "
                    if index["is_primary_key"]
                    else ("UNIQUE " if index["is_unique"] else "")
                )
                lines.append(
                    f"  {kind}{index['type_desc']} INDEX {index['name']} ({index['columns']})"
                )
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def status(self) -> str:
        blocks = []
        for schema, table in self.tables():
            name = f"{schema}.{table}"
            try:
                rows = mssql.fetch_all(self._connection, SIZES, [name])
            except pymssql.Error:
                continue
            if not rows or rows[0]["row_count"] is None:
                continue
            values = {"Name": name, **rows[0]}
            blocks.append("".join(f"{key:>20} : {value}\n" for key, value in values.items()))
        return "\n\n".join(blocks)

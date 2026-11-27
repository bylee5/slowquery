"""What the application needs to know about each datasource ``source_type``.

A datasource's ``source_type`` says how its review tables were filled:

* ``slow_query_log`` -- MySQL slow log digested by pt-query-digest;
* ``mongodb``, ``mssql``, ``postgresql`` -- filled by ``anemometer-collect``
  in the same table layout as pt-query-digest;
* ``performance_schema`` / ``performance_schema_history`` -- MySQL 5.6
  performance_schema tables (a different layout).

Datasources without a ``source_type`` behave like ``slow_query_log`` ("default").
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

__all__ = ["SourceType", "digest_source_types", "source_type_info"]


@dataclass(frozen=True)
class SourceType:
    name: str
    # review + history tables in pt-query-digest's layout (checksum, ts_min, ...)
    digest_layout: bool = True
    # how query text is highlighted (google-code-prettify language)
    code_language: str = "sql"
    definitions_title: str = "Create Table Statements"
    status_title: str = "Table Status"
    # column name prefix -> what it means for this DBMS, for table headings
    column_labels: Mapping[str, str] = field(default_factory=dict)

    def column_label(self, column: str) -> str:
        """Heading for a result column, e.g. Rows_examined_sum -> Docs_examined_sum."""
        for prefix, label in self.column_labels.items():
            if column.startswith(prefix):
                return label + column[len(prefix) :]
        return column


_SOURCE_TYPES = {
    info.name: info
    for info in (
        SourceType("default"),
        SourceType("slow_query_log"),
        SourceType("performance_schema", digest_layout=False),
        SourceType("performance_schema_history", digest_layout=False),
        SourceType(
            "mongodb",
            code_language="js",
            definitions_title="Indexes",
            status_title="Collection Status",
            column_labels={
                "Rows_sent": "Docs_returned",
                "Rows_examined": "Docs_examined",
                "Rows_affected": "Docs_affected",
                "Full_scan": "Collection_scan",
                "Filesort": "Blocking_sort",
            },
        ),
        SourceType("mssql", column_labels={"Rows_examined": "Logical_reads"}),
        SourceType("postgresql"),
    )
}


def source_type_info(name: str | None) -> SourceType:
    """Details for a source type; unknown types are treated like pt-query-digest data."""
    return _SOURCE_TYPES.get(name or "default") or SourceType(name or "default")


def digest_source_types() -> list[str]:
    """Source types stored in pt-query-digest's table layout."""
    return [name for name, info in _SOURCE_TYPES.items() if info.digest_layout]

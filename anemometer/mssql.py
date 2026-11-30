"""SQL Server helpers (pymssql) shared by the collector and the explain adapter."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pymssql

__all__ = ["MARKER", "connect", "fetch_all", "quote_name", "render_showplan", "strip_parameters"]

# Prepended to Anemometer's own statements so the collector can skip them.
MARKER = "/* anemometer */"

_SHOWPLAN = "{http://schemas.microsoft.com/sqlserver/2004/07/showplan}"


def connect(
    info: Mapping[str, Any], *, database: str | None = None, timeout: float | None = None
) -> pymssql.Connection:
    """Open a connection from ``host``, ``port``, ``user``, ``password`` (and ``db``)."""
    return pymssql.connect(
        server=info["host"],
        port=str(info.get("port") or 1433),
        user=info["user"],
        password=info["password"],
        database=database or info.get("db") or "master",
        login_timeout=max(1, int(timeout or 60)),
        autocommit=True,
        charset="UTF-8",
    )


def fetch_all(
    connection: pymssql.Connection, sql: str, params: Sequence[Any] | None = None
) -> list[dict[str, Any]]:
    with connection.cursor(as_dict=True) as cursor:
        cursor.execute(f"{MARKER} {sql}", tuple(params) if params else None)
        return list(cursor.fetchall()) if cursor.description else []


def quote_name(name: str) -> str:
    """``[name]`` with ``]`` escaped, for database/table names in SQL text."""
    return "[" + name.replace("]", "]]") + "]"


def strip_parameters(text: str) -> str:
    """The statement without the "(@p1 int, ...)" declaration Query Store keeps in front."""
    if text.startswith("(@"):
        depth = 0
        for position, char in enumerate(text):
            depth += {"(": 1, ")": -1}.get(char, 0)
            if depth == 0:
                return text[position + 1 :]
    return text


def _child_operators(element: ET.Element) -> Iterator[ET.Element]:
    for child in element:
        if child.tag == f"{_SHOWPLAN}RelOp":
            yield child
        else:
            yield from _child_operators(child)


def _own_elements(element: ET.Element, tag: str) -> Iterator[ET.Element]:
    """Descendants with ``tag`` that belong to this operator, not to nested ones."""
    for child in element:
        if child.tag == f"{_SHOWPLAN}RelOp":
            continue
        if child.tag == tag:
            yield child
        yield from _own_elements(child, tag)


def _describe(operator: ET.Element) -> str:
    text = operator.get("PhysicalOp", "?")
    if operator.get("LogicalOp") not in (None, operator.get("PhysicalOp")):
        text += f" ({operator.get('LogicalOp')})"
    for obj in _own_elements(operator, f"{_SHOWPLAN}Object"):
        parts = [obj.get(key) for key in ("Schema", "Table", "Index") if obj.get(key)]
        text += " " + ".".join(parts)
        break
    rows = operator.get("EstimateRows")
    cost = operator.get("EstimatedTotalSubtreeCost")
    return f"{text}  rows={rows} cost={cost}"


def render_showplan(xml: str) -> str:
    """Turn a showplan XML document into an indented operator tree."""
    root = ET.fromstring(xml)
    lines: list[str] = []
    for statement in root.iter(f"{_SHOWPLAN}StmtSimple"):
        lines.append(statement.get("StatementText", "").strip())
        for group in statement.iter(f"{_SHOWPLAN}MissingIndexGroup"):
            for index in group.iter(f"{_SHOWPLAN}MissingIndex"):
                columns = [
                    f"{column_group.get('Usage')}: "
                    + ", ".join(c.get("Name", "") for c in column_group)
                    for column_group in index
                ]
                lines.append(
                    f"Missing index (impact {group.get('Impact')}): "
                    f"{index.get('Schema')}.{index.get('Table')} {'; '.join(columns)}"
                )

        def walk(operator: ET.Element, depth: int) -> None:
            lines.append("  " * depth + _describe(operator))
            for child in _child_operators(operator):
                walk(child, depth + 1)

        for operator in _child_operators(statement):
            walk(operator, 1)
    return "\n".join(lines) + "\n"

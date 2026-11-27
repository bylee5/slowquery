"""PostgreSQL helpers (psycopg 3) shared by the collector and the explain adapter."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import psycopg
from psycopg.rows import dict_row

__all__ = ["MARKER", "connect", "fetch_all"]

# Prepended to Anemometer's own statements so the collector can skip them.
MARKER = "/* anemometer */"


def connect(
    info: Mapping[str, Any], *, database: str | None = None, timeout: float | None = None
) -> psycopg.Connection:
    """Open a connection from ``host``, ``port``, ``user``, ``password`` (and ``db``)."""
    return psycopg.connect(
        host=info["host"],
        port=int(info.get("port") or 5432),
        user=info["user"],
        password=info["password"],
        dbname=database or info.get("db") or "postgres",
        connect_timeout=max(2, int(timeout or 10)),
        autocommit=True,
        row_factory=dict_row,
    )


def fetch_all(
    connection: psycopg.Connection, sql: str, params: Sequence[Any] | None = None
) -> list[dict[str, Any]]:
    with connection.cursor() as cursor:
        cursor.execute(f"{MARKER} {sql}", params)
        return list(cursor.fetchall()) if cursor.description else []

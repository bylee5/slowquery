from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

GOLDEN_DIR = Path(__file__).parent / "golden"

_JS_UNESCAPES = {r"\u003c": "<", r"\u003e": ">", r"\u0026": "&", r"\u0027": "'", r"\/": "/"}


def unescape_page(page: str) -> str:
    """Undo HTML and <script> JSON escaping, to compare with the unescaped PHP output."""
    import html

    page = html.unescape(page)
    for escaped, char in _JS_UNESCAPES.items():
        page = page.replace(escaped, char)
    return page


# Known difference: the project was renamed from Anemometer to SlowQuery, so
# the product name in the recorded PHP pages is changed before comparing.
_RENAMED = [
    ("Anemometer: Slow Query Log", "SlowQuery"),  # <title>
    ("SQL Anemometer", "SlowQuery"),  # "not configured" page heading
    (
        "https://github.com/box/Anemometer/blob/master/README.md",
        "https://github.com/bylee5/slowquery/blob/main/README.md",
    ),
    ("https://github.com/box/Anemometer", "https://github.com/bylee5/slowquery"),
    ("img/anemometer.png", "img/slowquery.png"),
    ("Anemometer", "SlowQuery"),
]
# ... and the "not configured" page lost its commented-out slogan about wind speed.
_SLOGAN = re.compile(r"<!--\s*<p>Anemometer is a tool.*?-->", re.DOTALL)


def renamed_php_page(page: str) -> str:
    """A recorded PHP page with the product name the Python version uses."""
    page = _SLOGAN.sub("", page)
    for old, new in _RENAMED:
        page = page.replace(old, new)
    return page


INSTALL_SQL = Path(__file__).parents[1] / "install.sql"


def load_schema(connection, path=INSTALL_SQL):
    """Run the CREATE TABLE statements of install.sql (it creates its own database)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    sql = "\n".join(line for line in lines if not line.lstrip().startswith("--"))
    for statement in sql.split(";"):
        statement = statement.strip()
        if statement.upper().startswith("CREATE TABLE"):
            connection.execute(statement)


@pytest.fixture(scope="session")
def mysql_server() -> dict[str, Any]:
    """Connection settings of the test MySQL server (see tools/test_mysql.sh).

    Tests using this fixture are skipped unless SLOWQUERY_TEST_MYSQL is set
    to ``user:password@host:port``.
    """
    url = os.environ.get("SLOWQUERY_TEST_MYSQL")
    if not url:
        pytest.skip("SLOWQUERY_TEST_MYSQL is not set (start one with tools/test_mysql.sh)")
    match = re.fullmatch(r"([^:@]+):([^@]*)@([^:]+):(\d+)", url)
    if not match:
        raise ValueError(f"bad SLOWQUERY_TEST_MYSQL value: {url!r}")
    user, password, host, port = match.groups()
    return {"host": host, "port": int(port), "user": user, "password": password}


@pytest.fixture
def mysql_db(mysql_server) -> Iterator[dict[str, Any]]:
    """A fresh, empty database on the test server; dropped afterwards."""
    from slowquery.db import connect

    name = f"slowquery_test_{uuid.uuid4().hex[:12]}"
    with connect(**mysql_server, db="") as admin:
        admin.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4")
    try:
        yield {**mysql_server, "db": name}
    finally:
        with connect(**mysql_server, db="") as admin:
            admin.execute(f"DROP DATABASE IF EXISTS `{name}`")


def load_golden(name: str) -> list[dict[str, Any]]:
    """Load cases recorded from the original PHP implementation.

    The generators were removed with the PHP code; see git history before the cleanup.
    """
    with open(GOLDEN_DIR / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)


def golden_params(name: str) -> list[Any]:
    """Golden cases as pytest params, with a readable id for each."""
    import pytest

    return [
        pytest.param(case["input"], case["expected"], id=f"{i:02d}-{str(case['input'])[:40]!r}")
        for i, case in enumerate(load_golden(name))
    ]


@pytest.fixture(scope="session")
def mongodb_uri() -> str:
    """URI of the test MongoDB server (see tools/test_mongodb.sh).

    Tests using this fixture are skipped unless SLOWQUERY_TEST_MONGODB is set.
    """
    pytest.importorskip("pymongo")
    uri = os.environ.get("SLOWQUERY_TEST_MONGODB")
    if not uri:
        pytest.skip("SLOWQUERY_TEST_MONGODB is not set (start one with tools/test_mongodb.sh)")
    return uri


@pytest.fixture(scope="session")
def mssql_server() -> dict[str, Any]:
    """Connection settings of the test SQL Server (see tools/test_mssql.sh).

    Tests using this fixture are skipped unless SLOWQUERY_TEST_MSSQL is set
    to ``user:password@host:port``.
    """
    pytest.importorskip("pymssql")
    url = os.environ.get("SLOWQUERY_TEST_MSSQL")
    if not url:
        pytest.skip("SLOWQUERY_TEST_MSSQL is not set (start one with tools/test_mssql.sh)")
    match = re.fullmatch(r"([^:@]+):([^@]*)@([^:]+):(\d+)", url)
    if not match:
        raise ValueError(f"bad SLOWQUERY_TEST_MSSQL value: {url!r}")
    user, password, host, port = match.groups()
    return {"host": host, "port": int(port), "user": user, "password": password}


@pytest.fixture(scope="session")
def postgres_server() -> dict[str, Any]:
    """Connection settings of the test PostgreSQL server (see tools/test_postgres.sh).

    Tests using this fixture are skipped unless SLOWQUERY_TEST_POSTGRES is set
    to ``user:password@host:port``.
    """
    pytest.importorskip("psycopg")
    url = os.environ.get("SLOWQUERY_TEST_POSTGRES")
    if not url:
        pytest.skip("SLOWQUERY_TEST_POSTGRES is not set (start one with tools/test_postgres.sh)")
    match = re.fullmatch(r"([^:@]+):([^@]*)@([^:]+):(\d+)", url)
    if not match:
        raise ValueError(f"bad SLOWQUERY_TEST_POSTGRES value: {url!r}")
    user, password, host, port = match.groups()
    return {"host": host, "port": int(port), "user": user, "password": password}

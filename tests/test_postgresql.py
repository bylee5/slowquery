from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("psycopg")

from anemometer import postgres  # noqa: E402
from anemometer.collectors.cli import run_collector  # noqa: E402
from anemometer.collectors.postgresql import checksum, result_from_snapshots  # noqa: E402
from anemometer.config import Datasource, Plugins, load_config  # noqa: E402
from anemometer.db import connect  # noqa: E402
from anemometer.sources.postgresql import _split_name  # noqa: E402
from anemometer.web import create_app  # noqa: E402
from tests.conftest import load_schema  # noqa: E402

SEOUL = ZoneInfo("Asia/Seoul")
SINCE = datetime(2024, 3, 31, 1, 0, tzinfo=timezone.utc)
UNTIL = datetime(2024, 3, 31, 1, 5, tzinfo=timezone.utc)
QUERY = "SELECT * FROM orders WHERE status = $1"


def _row(queryid="42", calls=10, total_time=500.0, rows=30, user="10", db="app", toplevel=True):
    return {
        "queryid": queryid,
        "datname": db,
        "rolname": f"role{user}",
        "userid": user,
        "toplevel": toplevel,
        "query": QUERY,
        "calls": calls,
        "total_time": total_time,
        "rows": rows,
    }


def _key(row):
    return f"{row['datname']}\n{row['queryid']}\n{row['userid']}\n{row['toplevel']}"


def test_deltas_between_snapshots():
    before = _row(calls=10, total_time=500.0, rows=30)
    previous = {_key(before): [10.0, 500.0, 30.0]}
    rows = [
        _row(calls=14, total_time=900.0, rows=42),  # +4 calls, +400 ms
        _row(calls=3, total_time=60.0, rows=3, user="11"),  # another user, new
        _row(queryid="7", calls=5, total_time=5.0, rows=5),  # unchanged, see below
    ]
    previous[_key(rows[2])] = [5.0, 5.0, 5.0]  # statement 7 hasn't run since then
    result, snapshot = result_from_snapshots(rows, previous, SINCE, UNTIL, "pg1", SEOUL)

    assert len(result.history) == 1  # statement 7 didn't run again
    row = result.history[0]
    assert row["checksum"] == checksum("app", "42")
    assert (row["ts_min"], row["ts_max"]) == (
        datetime(2024, 3, 31, 10, 0),
        datetime(2024, 3, 31, 10, 5),
    )
    assert row["ts_cnt"] == 7  # 4 + 3 from both users
    assert row["Query_time_sum"] == pytest.approx(0.46)
    assert row["Rows_sent_sum"] == 15
    assert (row["hostname_max"], row["db_max"], row["user_max"], row["sample"]) == (
        "pg1",
        "app",
        "role10",
        QUERY,
    )
    assert snapshot[_key(rows[0])] == [14.0, 900.0, 42.0]
    (review,) = result.reviews
    assert (review.fingerprint, review.first_seen) == (QUERY, datetime(2024, 3, 31, 10, 0))


def test_reset_counts_from_zero():
    previous = {_key(_row()): [100.0, 9000.0, 300.0]}
    result, _ = result_from_snapshots([_row(calls=2, total_time=20.0, rows=2)], previous,
                                      SINCE, UNTIL, "pg1", None)  # fmt: skip
    assert result.history[0]["ts_cnt"] == 2
    assert result.history[0]["Query_time_sum"] == pytest.approx(0.02)


def test_checksum_and_names():
    assert checksum("app", "42") != checksum("other", "42")
    assert len(checksum("app", "-9223372036854775808")) == 32
    assert _split_name('"Sales"."Orders"') == ("Sales", "Orders")
    assert _split_name("orders") == ("public", "orders")


# -- against real servers ------------------------------------------------------

TABLES = {"global_query_review": "fact", "global_query_review_history": "dimension"}


@pytest.fixture
def app_db(postgres_server):
    name = f"anemometer_{uuid.uuid4().hex[:8]}"
    with postgres.connect(postgres_server) as admin:
        admin.execute(f"CREATE DATABASE {name}")
    with postgres.connect(postgres_server, database=name) as app:
        app.execute(
            "CREATE TABLE orders (id int PRIMARY KEY, status varchar(20) NOT NULL,"
            " user_id int NOT NULL, amount numeric(10,2))"
        )
        app.execute("CREATE INDEX ix_orders_user ON orders (user_id)")
        app.execute(
            "INSERT INTO orders SELECT i, CASE WHEN i % 3 = 0 THEN 'done' ELSE 'pending' END,"
            " i % 7, i FROM generate_series(1, 300) AS i"
        )
        app.execute("ANALYZE orders")
    yield name
    with postgres.connect(postgres_server) as admin:
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


def _workload(postgres_server, name):
    with postgres.connect(postgres_server, database=name) as app:
        for status in ("pending", "done", "pending"):
            app.execute("SELECT * FROM orders WHERE status = %s ORDER BY amount DESC", [status])
        app.execute("SELECT count(*) FROM orders WHERE user_id = %s", [3])


def test_collect_and_show(mysql_db, postgres_server, app_db):
    with connect(**mysql_db) as connection:
        load_schema(connection)
    sample = load_config(Path(__file__).parents[1] / "conf" / "config.sample.py")
    storage = {k: mysql_db[k] for k in ("host", "port", "user", "password", "db")}
    config = dataclasses.replace(
        sample,
        datasources={
            "pg": Datasource(name="pg", tables=TABLES, source_type="postgresql", **storage)
        },
        collectors={
            "pg1": {
                "dbms": "postgresql",
                "datasource": "pg",
                "hostname": "pg1",
                "databases": [app_db],
                "timezone": "UTC",
                **postgres_server,
            }
        },
        plugins=Plugins(
            explain=lambda row: {"dbms": "postgresql", **postgres_server},
            show_explain=True,
            show_create=True,
            show_status=True,
        ),
    )

    _workload(postgres_server, app_db)
    assert run_collector(config, "pg1") == (0, 0)  # first run: baseline only
    _workload(postgres_server, app_db)
    queries, rows = run_collector(config, "pg1")
    assert queries >= 2
    assert run_collector(config, "pg1") == (0, 0)  # nothing ran in between

    with connect(**mysql_db) as connection:
        selects = connection.fetch_all(
            "SELECT h.checksum, h.ts_cnt, h.db_max FROM global_query_review_history h"
            " JOIN global_query_review r USING (checksum)"
            " WHERE r.fingerprint LIKE 'SELECT * FROM orders WHERE status = $1%%'"
        )
        own = connection.fetch_all(
            "SELECT checksum FROM global_query_review WHERE fingerprint LIKE '%%anemometer%%'"
        )
    assert [(s["ts_cnt"], s["db_max"]) for s in selects] == [("3", app_db)]
    assert own == []

    client = create_app(config, secret_key="t", timezone="UTC").test_client()
    html = client.get(
        f"/?action=show_query&datasource=pg&checksum={selects[0]['checksum']}"
    ).get_data(as_text=True)
    assert "Error in Query Explain Plugin" not in html
    assert "Seq Scan on orders" in html
    assert "TABLE public.orders" in html
    assert "CREATE INDEX ix_orders_user ON public.orders USING btree (user_id);" in html
    assert "Name : public.orders" in html and "n_live_tup : " in html  # an estimate

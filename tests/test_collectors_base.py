from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from anemometer.collectors import base
from anemometer.collectors.base import (
    Collector,
    CollectorError,
    Event,
    Result,
    ReviewRow,
    StorageWriter,
    collector_class,
    metric_columns,
    summarize_events,
    to_storage_time,
)
from anemometer.collectors.cli import main, run_collector
from anemometer.config import Datasource, load_config
from anemometer.db import connect
from tests.conftest import load_schema

SEOUL = ZoneInfo("Asia/Seoul")
T0 = datetime(2024, 3, 31, 1, 0, tzinfo=timezone.utc)  # 10:00 in Seoul
TABLES = {"global_query_review": "fact", "global_query_review_history": "dimension"}


def _event(checksum="AA", host="h1", seconds=0, **values):
    return Event(
        checksum=checksum,
        fingerprint=f"fp-{checksum}",
        sample=f"sample-{checksum}-{seconds}",
        ts=T0 + timedelta(seconds=seconds),
        hostname=host,
        **values,
    )


def test_to_storage_time():
    assert to_storage_time(T0, SEOUL) == datetime(2024, 3, 31, 10, 0)
    assert to_storage_time(T0.replace(tzinfo=None), SEOUL) == datetime(2024, 3, 31, 10, 0)


def test_metric_columns():
    columns = metric_columns("Query_time", [1.0, 2.0, 3.0, 10.0])
    assert columns["Query_time_sum"] == 16.0
    assert (columns["Query_time_min"], columns["Query_time_max"]) == (1.0, 10.0)
    assert columns["Query_time_pct_95"] == 10.0
    assert columns["Query_time_median"] == 2.5
    assert metric_columns("x", []) == {}


def test_summarize_events():
    events = [
        _event("AA", "h1", 0, query_time=1.0, rows_sent=1, rows_examined=10, full_scan=True),
        _event(
            "AA", "h1", 60, query_time=3.0, rows_sent=3, rows_examined=30, full_scan=False,
            db="app", user="web", client="10.0.0.1",
        ),
        _event("AA", "h2", 30, query_time=2.0),
        _event("BB", "h1", 5, query_time=0.5, filesort=True),
    ]  # fmt: skip
    result = summarize_events(events, SEOUL)

    rows = {(r["checksum"], r["hostname_max"]): r for r in result.history}
    assert set(rows) == {("AA", "h1"), ("AA", "h2"), ("BB", "h1")}
    aa = rows[("AA", "h1")]
    assert aa["ts_min"] == datetime(2024, 3, 31, 10, 0)
    assert aa["ts_max"] == datetime(2024, 3, 31, 10, 1)
    assert (aa["ts_cnt"], aa["Query_time_sum"], aa["Rows_examined_sum"]) == (2, 4.0, 40)
    assert (aa["Full_scan_cnt"], aa["Full_scan_sum"]) == (2, 1)
    assert (aa["db_max"], aa["user_max"], aa["ip_max"]) == ("app", "web", "10.0.0.1")
    assert aa["sample"] == "sample-AA-60"
    assert "Rows_sent_sum" not in rows[("AA", "h2")]
    assert rows[("BB", "h1")]["Filesort_sum"] == 1

    reviews = {r.checksum: r for r in result.reviews}
    assert reviews["AA"].first_seen == datetime(2024, 3, 31, 10, 0)
    assert reviews["AA"].last_seen == datetime(2024, 3, 31, 10, 1)
    assert reviews["AA"].sample == "sample-AA-60"


def test_unknown_collector():
    with pytest.raises(CollectorError, match="no collector for 'nope'"):
        collector_class("nope")


# -- storage (MySQL) -----------------------------------------------------------


@base.register
class FakeCollector(Collector):
    """Serves the events given in its settings, starting after state["seen"]."""

    dbms = "fake"

    def collect(self, state):
        seen = state.get("seen", 0)
        events = self.settings["events"][seen:]
        result = summarize_events(events, self.tz)
        result.state = {"seen": seen + len(events)}
        return result


@pytest.fixture
def storage(mysql_db):
    with connect(**mysql_db) as connection:
        load_schema(connection)
        writer = StorageWriter(connection, "global_query_review", "global_query_review_history")
        writer.ensure_state_table()
        yield writer


def _history(connection):
    return connection.fetch_all(
        "SELECT hostname_max, checksum, ts_min, ts_cnt, Query_time_sum"
        " FROM global_query_review_history ORDER BY checksum, hostname_max"
    )


def test_writer_is_idempotent(storage):
    result = summarize_events([_event("AA", query_time=1.5), _event("BB")], SEOUL)
    result.state = {"seen": 2}
    storage.save("c1", result)
    storage.save("c1", result)  # a repeated run doesn't duplicate rows
    assert _history(storage.connection) == [
        {
            "hostname_max": "h1",
            "checksum": "AA",
            "ts_min": "2024-03-31 10:00:00",
            "ts_cnt": "1",
            "Query_time_sum": "1.5",
        },
        {
            "hostname_max": "h1",
            "checksum": "BB",
            "ts_min": "2024-03-31 10:00:00",
            "ts_cnt": "1",
            "Query_time_sum": "0",
        },
    ]
    assert storage.load_state("c1") == {"seen": 2}
    assert storage.load_state("other") == {}


def test_writer_merges_review_rows(storage):
    early = ReviewRow("AA", "fp", "early", datetime(2024, 3, 1), datetime(2024, 3, 2))
    late = ReviewRow("AA", "fp", "late", datetime(2024, 3, 5), datetime(2024, 3, 6))
    storage.save("c", Result(reviews=[late]))
    storage.save("c", Result(reviews=[early]))
    storage.connection.execute(
        "UPDATE global_query_review SET reviewed_status = 'good' WHERE checksum = 'AA'"
    )
    storage.save("c", Result(reviews=[late]))
    row = storage.connection.fetch_one("SELECT * FROM global_query_review")
    assert row["first_seen"] == "2024-03-01 00:00:00"
    assert row["last_seen"] == "2024-03-06 00:00:00"
    assert row["sample"] == "late"
    assert row["reviewed_status"] == "good"  # reviews are kept


def test_writer_rolls_back_on_error(storage):
    bad = Result(
        history=[{"hostname_max": "h", "checksum": "AA", "no_such_column": 1}],
        state={"seen": 9},
    )
    with pytest.raises(Exception, match="no_such_column"):
        storage.save("c", bad)
    assert storage.load_state("c") == {}


def test_run_collector_and_cli(mysql_db, tmp_path):
    config = load_config(Path(__file__).parents[1] / "conf" / "config.sample.py")
    db = {k: mysql_db[k] for k in ("host", "port", "user", "password", "db")}
    events = [_event("AA", seconds=s, query_time=1.0) for s in (0, 10)] + [_event("BB")]
    config = dataclasses.replace(
        config,
        datasources={"store": Datasource(name="store", tables=TABLES, **db)},
        collectors={
            "fake1": {"dbms": "fake", "datasource": "store", "events": events, "timezone": "UTC"},
            "broken": {"dbms": "fake", "datasource": "missing"},
        },
    )
    with connect(**mysql_db) as connection:
        load_schema(connection)

    assert run_collector(config, "fake1") == (2, 2)
    assert run_collector(config, "fake1") == (0, 0)  # nothing new
    with pytest.raises(CollectorError, match="unknown datasource 'missing'"):
        run_collector(config, "broken")
    with connect(**mysql_db) as connection:
        rows = connection.fetch_all("SELECT checksum, ts_cnt FROM global_query_review_history")
    assert sorted((r["checksum"], r["ts_cnt"]) for r in rows) == [("AA", "2"), ("BB", "1")]


def test_cli_without_collectors(tmp_path):
    config_file = tmp_path / "config.py"
    config_file.write_text(
        "DATASOURCES = {}\nREPORTS = {}\nREPORT_DEFAULTS = {}\n"
        "HISTORY_DEFAULTS = {}\nGRAPH_DEFAULTS = {}\n",
        encoding="utf-8",
    )
    assert main(["--config", str(config_file)]) == 2  # nothing configured
    assert main(["--config", str(tmp_path / "missing.py")]) == 2

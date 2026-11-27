from __future__ import annotations

import dataclasses
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("pymongo")

from bson import json_util  # noqa: E402

from anemometer import mongo  # noqa: E402
from anemometer.collectors.cli import run_collector  # noqa: E402
from anemometer.collectors.mongodb import event_from_profile  # noqa: E402
from anemometer.config import Datasource, Plugins, load_config  # noqa: E402
from anemometer.db import connect  # noqa: E402
from anemometer.web import create_app  # noqa: E402
from tests.conftest import load_schema  # noqa: E402

TS = datetime(2024, 3, 31, 1, 0, tzinfo=timezone.utc)
LSID = {"id": "noise"}

# Profiler entries as recorded from MongoDB 7.0 (trimmed).
FIND = {
    "op": "query",
    "ns": "shop.orders",
    "command": {
        "find": "orders",
        "filter": {"status": "pending", "amount": {"$gt": 10}},
        "sort": {"amount": -1},
        "limit": 5,
        "lsid": LSID,
        "$db": "shop",
    },
    "keysExamined": 0,
    "docsExamined": 300,
    "nreturned": 5,
    "millis": 12,
    "planSummary": "COLLSCAN",
    "hasSortStage": True,
    "ts": TS,
    "client": "10.0.0.5",
    "user": "",
}
GETMORE = {
    "op": "getmore",
    "ns": "shop.orders",
    "command": {"getMore": 842664, "collection": "orders", "batchSize": 2, "$db": "shop"},
    "originatingCommand": {
        "find": "orders",
        "filter": {"user_id": {"$in": [1, 2, 3]}},
        "limit": 5,
        "batchSize": 2,
        "lsid": LSID,
        "$db": "shop",
    },
    "docsExamined": 6,
    "nreturned": 2,
    "millis": 0,
    "planSummary": "IXSCAN { user_id: 1 }",
    "ts": TS,
}
UPDATE = {
    "op": "update",
    "ns": "shop.orders",
    "command": {"q": {"status": "done"}, "u": {"$set": {"flag": True}}, "multi": True},
    "docsExamined": 300,
    "nMatched": 100,
    "nModified": 100,
    "millis": 66,
    "planSummary": "COLLSCAN",
    "ts": TS,
}
REMOVE = {
    "op": "remove",
    "ns": "shop.orders",
    "command": {"q": {"_id": 299}, "limit": 1},
    "ndeleted": 1,
    "millis": 0,
    "planSummary": "IDHACK",
    "ts": TS,
}
AGGREGATE = {
    "op": "command",
    "ns": "shop.orders",
    "command": {
        "aggregate": "orders",
        "pipeline": [
            {"$match": {"status": "pending"}},
            {"$group": {"_id": "$user_id", "n": {"$sum": 1}}},
        ],
        "cursor": {},
        "$db": "shop",
    },
    "docsExamined": 299,
    "nreturned": 7,
    "millis": 3,
    "planSummary": "COLLSCAN",
    "ts": TS,
}


# -- shapes and fingerprints ---------------------------------------------------


def test_query_shape():
    command = mongo.runnable_command(FIND)
    assert command == {
        "find": "orders",
        "filter": {"status": "pending", "amount": {"$gt": 10}},
        "sort": {"amount": -1},
        "limit": 5,
    }
    assert mongo.query_shape(command) == {
        "find": "orders",
        "filter": {"status": "?", "amount": {"$gt": "?"}},
        "sort": {"amount": -1},
        "limit": "?",
    }
    assert mongo.query_shape(mongo.runnable_command(AGGREGATE))["pipeline"] == [
        {"$match": {"status": "?"}},
        {"$group": {"_id": "$user_id", "n": {"$sum": "?"}}},
    ]
    assert mongo.query_shape({"find": "t", "filter": {"a": {"$in": [1, 2, 3, 4]}}}) == {
        "find": "t",
        "filter": {"a": {"$in": ["?"]}},
    }


def test_runnable_commands_for_writes_and_cursors():
    assert mongo.runnable_command(UPDATE) == {
        "update": "orders",
        "updates": [{"q": {"status": "done"}, "u": {"$set": {"flag": True}}, "multi": True}],
    }
    assert mongo.runnable_command(REMOVE) == {
        "delete": "orders",
        "deletes": [{"q": {"_id": 299}, "limit": 1}],
    }
    assert mongo.runnable_command(GETMORE) == {
        "find": "orders",
        "filter": {"user_id": {"$in": [1, 2, 3]}},
        "limit": 5,
    }


def test_fingerprint_and_checksum():
    command = mongo.runnable_command(FIND)
    assert mongo.fingerprint("shop.orders", command) == (
        'shop.orders.find({"filter": {"status": "?", "amount": {"$gt": "?"}},'
        ' "sort": {"amount": -1}, "limit": "?"})'
    )
    other_values = {**command, "filter": {"status": "done", "amount": {"$gt": 99}}, "limit": 1}
    assert mongo.checksum("shop.orders", other_values) == mongo.checksum("shop.orders", command)
    assert len(mongo.checksum("shop.orders", command)) == 32
    assert mongo.checksum("shop.archive", command) != mongo.checksum("shop.orders", command)
    other_shape = {**command, "filter": {"status": "pending"}}
    assert mongo.checksum("shop.orders", other_shape) != mongo.checksum("shop.orders", command)


def test_event_from_profile():
    event = event_from_profile(FIND, "mongo1")
    assert (event.hostname, event.db, event.client, event.user) == (
        "mongo1",
        "shop",
        "10.0.0.5",
        None,
    )
    assert (event.query_time, event.rows_sent, event.rows_examined) == (0.012, 5, 300)
    assert (event.full_scan, event.filesort) == (True, True)
    assert json_util.loads(event.sample) == mongo.runnable_command(FIND)

    write = event_from_profile(UPDATE, "mongo1")
    assert (write.rows_affected, write.rows_sent, write.full_scan) == (100, None, True)
    assert event_from_profile(REMOVE, "m").rows_affected == 1
    assert event_from_profile(GETMORE, "m").checksum == mongo.checksum(
        "shop.orders", mongo.runnable_command(GETMORE)
    )


@pytest.mark.parametrize(
    "entry",
    [
        {**FIND, "ns": "shop.system.profile"},
        {**FIND, "ns": "shop"},
        {**AGGREGATE, "command": {"listIndexes": "orders", "$db": "shop"}},
    ],
)
def test_skipped_entries(entry):
    assert event_from_profile(entry, "m") is None


# -- against real servers ------------------------------------------------------

TABLES = {"global_query_review": "fact", "global_query_review_history": "dimension"}


@pytest.fixture
def workload(mongodb_uri):
    """A database with profiling on and a few queries run against it."""
    from pymongo import ASCENDING, MongoClient

    name = f"anemometer_{uuid.uuid4().hex[:8]}"
    client = MongoClient(mongodb_uri)
    db = client[name]
    db.orders.insert_many(
        [{"_id": i, "status": "pending" if i % 3 else "done", "user_id": i % 7, "amount": i}
         for i in range(300)]
    )  # fmt: skip
    db.orders.create_index([("user_id", ASCENDING)])
    db.command("profile", 2)
    for status in ("pending", "done", "pending"):
        list(db.orders.find({"status": status}).sort("amount", -1).limit(5))
    list(db.orders.find({"user_id": 3}))
    db.orders.update_many({"status": "done"}, {"$set": {"flag": True}})
    db.command("profile", 0)
    yield name
    client.drop_database(name)
    client.close()


def _config(mysql_db, mongodb_uri, database):
    sample = load_config(Path(__file__).parents[1] / "conf" / "config.sample.py")
    storage = {k: mysql_db[k] for k in ("host", "port", "user", "password", "db")}
    return dataclasses.replace(
        sample,
        datasources={
            "mongo": Datasource(name="mongo", tables=TABLES, source_type="mongodb", **storage)
        },
        collectors={
            "mongo1": {
                "dbms": "mongodb",
                "datasource": "mongo",
                "hostname": "mongo1",
                "uri": mongodb_uri,
                "databases": [database],
                "timezone": "UTC",
            }
        },
        plugins=Plugins(
            explain=lambda row: {"dbms": "mongodb", "uri": mongodb_uri},
            show_explain=True,
            show_create=True,
            show_status=True,
        ),
    )


def test_collect_and_show(mysql_db, mongodb_uri, workload):
    with connect(**mysql_db) as connection:
        load_schema(connection)
    config = _config(mysql_db, mongodb_uri, workload)

    queries, rows = run_collector(config, "mongo1")
    assert (queries, rows) == (3, 3)  # find by status, find by user, update
    assert run_collector(config, "mongo1") == (0, 0)  # nothing new on the second run

    with connect(**mysql_db) as connection:
        finds = connection.fetch_all(
            "SELECT h.checksum, h.ts_cnt, h.Rows_examined_sum, h.Full_scan_sum, h.db_max,"
            " r.fingerprint FROM global_query_review_history h"
            " JOIN global_query_review r USING (checksum)"
            ' WHERE r.fingerprint LIKE \'%.orders.find({"filter": {"status"%\''
        )
    assert len(finds) == 1  # three runs with different values, one query shape
    find = finds[0]
    assert (find["ts_cnt"], find["Full_scan_sum"], find["db_max"]) == ("3", "3", workload)
    assert find["Rows_examined_sum"] == "900"

    client = create_app(config, secret_key="t", timezone="UTC").test_client()
    report = client.get(
        "/?action=report&datasource=mongo&dimension-ts_min_start=2000-01-01"
        "&dimension-ts_min_end=2100-01-01"
    ).get_data(as_text=True)
    assert find["checksum"] in report
    assert "<th>Docs_examined_sum</th>" in report  # MongoDB meaning of Rows_examined

    page = client.get(f"/?action=show_query&datasource=mongo&checksum={find['checksum']}")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "prettyprint lang-js" in html
    assert "winningPlan" in html and "COLLSCAN" in html
    assert "Indexes" in html and "user_id_1" in html
    assert "Collection Status" in html and f"{workload}.orders" in html
    assert "Error in Query Explain Plugin" not in html


def test_explain_errors(mongodb_uri):
    from anemometer.explain import ExplainError, open_explainer

    sample = {"sample": json.dumps({"insert": "orders"}), "db_max": "x"}
    with open_explainer(lambda row: {"dbms": "mongodb", "uri": mongodb_uri}, sample) as explainer:
        assert explainer.explain() == "explain is not available for insert command\n"
    with pytest.raises(ExplainError, match="Missing field uri"):
        open_explainer(lambda row: {"dbms": "mongodb"}, sample)
    with pytest.raises(ExplainError, match="Connection error"):
        open_explainer(
            lambda row: {"dbms": "mongodb", "uri": "mongodb://127.0.0.1:1"}, sample, timeout=0.5
        )

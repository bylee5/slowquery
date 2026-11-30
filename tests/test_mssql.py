from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("pymssql")

from anemometer import mssql  # noqa: E402
from anemometer.collectors.cli import run_collector  # noqa: E402
from anemometer.collectors.mssql import checksum, result_from_runtime_stats  # noqa: E402
from anemometer.config import Datasource, Plugins, load_config  # noqa: E402
from anemometer.db import connect  # noqa: E402
from anemometer.sources.mssql import _split_name  # noqa: E402
from anemometer.web import create_app  # noqa: E402
from tests.conftest import load_schema  # noqa: E402

SEOUL = ZoneInfo("Asia/Seoul")
TEXT = "(@s nvarchar(20))SELECT * FROM dbo.orders WHERE status = @s ORDER BY amount DESC"


def _stats(query_hash="0A1B2C3D4E5F6071", start=1, count=10, avg=2000.0, **values):
    row = {
        "query_hash": query_hash,
        "query_sql_text": TEXT,
        "start_time": datetime(2024, 3, 31, start, 0),
        "end_time": datetime(2024, 3, 31, start + 1, 0),
        "closed": 1,
        "count_executions": count,
        "avg_duration": avg,
        "min_duration": 1000,
        "max_duration": 5000,
        "avg_rowcount": 3.0,
        "min_rowcount": 1,
        "max_rowcount": 5,
        "avg_logical_io_reads": 40.0,
        "min_logical_io_reads": 10,
        "max_logical_io_reads": 80,
        "last_execution_time": datetime(2024, 3, 31, start, 30),
    }
    row.update(values)
    return row


def test_result_from_runtime_stats():
    rows = [
        _stats(start=1, count=10, avg=2000.0),
        _stats(start=1, count=5, avg=8000.0, max_duration=20000),  # another plan
        _stats(start=2, count=1, avg=1000.0),
    ]
    result = result_from_runtime_stats(rows, "app", "sql1", SEOUL)

    assert len(result.history) == 2
    first = min(result.history, key=lambda r: r["ts_min"])
    assert first["checksum"] == checksum("app", "0A1B2C3D4E5F6071")
    assert (first["ts_min"], first["ts_max"]) == (
        datetime(2024, 3, 31, 10, 0),
        datetime(2024, 3, 31, 11, 0),
    )
    assert first["ts_cnt"] == 15
    assert first["Query_time_sum"] == pytest.approx((10 * 2000 + 5 * 8000) / 1e6)
    assert first["Query_time_max"] == pytest.approx(0.02)
    assert first["Rows_sent_sum"] == pytest.approx(45)
    assert first["Rows_examined_sum"] == pytest.approx(600)
    statement = mssql.strip_parameters(TEXT)  # without "(@s nvarchar(20))"
    assert (first["hostname_max"], first["db_max"], first["sample"]) == ("sql1", "app", statement)

    (review,) = result.reviews
    assert review.fingerprint == review.sample == statement
    assert review.first_seen == datetime(2024, 3, 31, 10, 0)
    assert review.last_seen == datetime(2024, 3, 31, 11, 30)


def test_checksum_depends_on_database():
    assert checksum("app", "AB") != checksum("other", "AB")
    assert len(checksum("app", "AB")) == 32


def test_statement_and_names():
    assert (
        mssql.strip_parameters(TEXT)
        == "SELECT * FROM dbo.orders WHERE status = @s ORDER BY amount DESC"
    )
    assert (
        mssql.strip_parameters("(@a int,@b nvarchar(10))UPDATE t SET x = (1)")
        == "UPDATE t SET x = (1)"
    )
    assert mssql.strip_parameters("SELECT 1") == "SELECT 1"
    assert _split_name("[dbo].[orders]") == ("dbo", "orders")
    assert _split_name("orders") == ("dbo", "orders")


SHOWPLAN = """<?xml version="1.0" encoding="utf-16"?>
<ShowPlanXML xmlns="http://schemas.microsoft.com/sqlserver/2004/07/showplan" Version="1.6">
 <BatchSequence><Batch><Statements>
  <StmtSimple StatementText="SELECT * FROM dbo.orders WHERE status = @s ORDER BY amount DESC">
   <QueryPlan>
    <MissingIndexes>
     <MissingIndexGroup Impact="91.5">
      <MissingIndex Database="[app]" Schema="[dbo]" Table="[orders]">
       <ColumnGroup Usage="EQUALITY"><Column Name="[status]" ColumnId="2"/></ColumnGroup>
      </MissingIndex>
     </MissingIndexGroup>
    </MissingIndexes>
    <RelOp NodeId="0" PhysicalOp="Sort" LogicalOp="Sort" EstimateRows="10"
           EstimatedTotalSubtreeCost="0.0156">
     <Sort Distinct="0">
      <RelOp NodeId="1" PhysicalOp="Clustered Index Scan" LogicalOp="Clustered Index Scan"
             EstimateRows="10" EstimatedTotalSubtreeCost="0.0042">
       <IndexScan>
        <Object Database="[app]" Schema="[dbo]" Table="[orders]" Index="[PK_orders]"/>
       </IndexScan>
      </RelOp>
     </Sort>
    </RelOp>
   </QueryPlan>
  </StmtSimple>
 </Statements></Batch></BatchSequence>
</ShowPlanXML>"""


def test_render_showplan():
    assert mssql.render_showplan(SHOWPLAN.replace('encoding="utf-16"', 'encoding="utf-8"')) == (
        "SELECT * FROM dbo.orders WHERE status = @s ORDER BY amount DESC\n"
        "Missing index (impact 91.5): [dbo].[orders] EQUALITY: [status]\n"
        "  Sort  rows=10 cost=0.0156\n"
        "    Clustered Index Scan [dbo].[orders].[PK_orders]  rows=10 cost=0.0042\n"
    )


def test_render_showplan_accepts_utf16_declaration():
    assert mssql.render_showplan(SHOWPLAN).startswith("SELECT * FROM dbo.orders")


# -- against real servers ------------------------------------------------------

TABLES = {"global_query_review": "fact", "global_query_review_history": "dimension"}


@pytest.fixture
def workload(mssql_server):
    """A database with Query Store on (1 minute intervals) and a few queries run."""
    name = f"anemometer_{uuid.uuid4().hex[:8]}"
    admin = mssql.connect(mssql_server)
    with admin.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE {name}")
        cursor.execute(
            f"ALTER DATABASE {name} SET QUERY_STORE = ON (OPERATION_MODE = READ_WRITE,"
            " INTERVAL_LENGTH_MINUTES = 1, QUERY_CAPTURE_MODE = ALL)"
        )
    app = mssql.connect(mssql_server, database=name)
    with app.cursor() as cursor:
        cursor.execute(
            "CREATE TABLE dbo.orders (id int NOT NULL CONSTRAINT PK_orders PRIMARY KEY,"
            " status nvarchar(20) NOT NULL, user_id int NOT NULL, amount decimal(10,2))"
        )
        cursor.execute("CREATE INDEX ix_user ON dbo.orders (user_id)")
        for i in range(200):
            cursor.execute(
                "INSERT INTO dbo.orders VALUES (%s, %s, %s, %s)",
                (i, "pending" if i % 3 else "done", i % 7, i),
            )
        for status in ("pending", "done", "pending"):
            cursor.execute(
                "EXEC sp_executesql N'SELECT * FROM dbo.orders WHERE status = @s"
                " ORDER BY amount DESC', N'@s nvarchar(20)', @s = %s",
                (status,),
            )
            cursor.fetchall()
    app.close()
    yield name
    with admin.cursor() as cursor:
        cursor.execute(f"ALTER DATABASE {name} SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
        cursor.execute(f"DROP DATABASE {name}")
    admin.close()


def test_collect_and_show(mysql_db, mssql_server, workload):
    with connect(**mysql_db) as connection:
        load_schema(connection)
    sample = load_config(Path(__file__).parents[1] / "conf" / "config.sample.py")
    storage = {k: mysql_db[k] for k in ("host", "port", "user", "password", "db")}
    config = dataclasses.replace(
        sample,
        datasources={
            "mssql": Datasource(name="mssql", tables=TABLES, source_type="mssql", **storage)
        },
        collectors={
            "sql1": {
                "dbms": "mssql",
                "datasource": "mssql",
                "hostname": "sql1",
                "databases": [workload],
                "timezone": "UTC",
                **mssql_server,
            }
        },
        plugins=Plugins(
            explain=lambda row: {"dbms": "mssql", **mssql_server},
            show_explain=True,
            show_create=True,
            show_status=True,
        ),
    )

    queries, rows = run_collector(config, "sql1")
    assert queries >= 1
    queries_again, rows_again = run_collector(config, "sql1")
    with connect(**mysql_db) as connection:
        selects = connection.fetch_all(
            "SELECT h.checksum, SUM(h.ts_cnt) AS n FROM global_query_review_history h"
            " JOIN global_query_review r USING (checksum)"
            " WHERE r.fingerprint LIKE '%%SELECT * FROM dbo.orders WHERE status = @s%%'"
            " GROUP BY h.checksum"
        )
        own = connection.fetch_all(
            "SELECT checksum FROM global_query_review WHERE fingerprint LIKE '%%anemometer%%'"
        )
    assert len(selects) == 1
    assert selects[0]["n"] == "3"  # re-reading the open interval didn't double count
    assert own == []  # the collector's own queries are skipped

    client = create_app(config, secret_key="t", timezone="UTC").test_client()
    html = client.get(
        f"/?action=show_query&datasource=mssql&checksum={selects[0]['checksum']}"
    ).get_data(as_text=True)
    assert "Error in Query Explain Plugin" not in html
    assert "Clustered Index Scan" in html or "Table Scan" in html
    assert "TABLE dbo.orders" in html and "PRIMARY KEY CLUSTERED INDEX PK_orders (id)" in html
    assert "row_count : 200" in html

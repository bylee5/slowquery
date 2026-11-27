"""``anemometer-collect``: run the collectors configured in COLLECTORS.

Each entry of ``COLLECTORS`` in the configuration names the DBMS, the
datasource whose review tables receive the data, and source settings::

    COLLECTORS = {
        "mongo-prod": {
            "dbms": "mongodb",
            "datasource": "mongo",          # a DATASOURCES entry (the storage)
            "hostname": "mongo1.example.com",
            "uri": os.environ["MONGO_URI"],
            # optional: "timezone": "Asia/Seoul" (default: local time)
        },
    }

Run it periodically, e.g. from cron: ``anemometer-collect`` (all collectors)
or ``anemometer-collect mongo-prod``.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Sequence

from anemometer.collectors.base import CollectorError, StorageWriter, collector_class
from anemometer.config import AppConfig, load_config
from anemometer.db import connect

__all__ = ["main", "run_collector"]

log = logging.getLogger("anemometer.collect")


def run_collector(config: AppConfig, name: str) -> tuple[int, int]:
    """Run one collector; returns (queries, history rows) written."""
    settings = config.collectors.get(name)
    if settings is None:
        raise CollectorError(f"no collector named {name!r}")
    datasource = config.datasources.get(settings.get("datasource", ""))
    if datasource is None:
        raise CollectorError(
            f"collector {name!r}: unknown datasource {settings.get('datasource')!r}"
        )
    fact, dimension = datasource.table_for("fact"), datasource.table_for("dimension")
    if fact is None or dimension is None:
        raise CollectorError(f"datasource {datasource.name!r} needs a fact and a dimension table")

    collector = collector_class(settings.get("dbms", ""))(name, settings)
    with connect(
        datasource.host, datasource.user, datasource.password, datasource.db, port=datasource.port
    ) as connection:
        writer = StorageWriter(connection, fact, dimension)
        writer.ensure_state_table()
        result = collector.collect(writer.load_state(name))
        writer.save(name, result)
    return len(result.reviews), len(result.history)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect query statistics into Anemometer.")
    parser.add_argument("names", nargs="*", help="collectors to run (default: all)")
    parser.add_argument(
        "--config",
        default=os.environ.get("ANEMOMETER_CONFIG", "conf/config.py"),
        help="configuration file (default: $ANEMOMETER_CONFIG or conf/config.py)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    config = load_config(args.config)
    if config is None:
        log.error("configuration file %s not found", args.config)
        return 2
    names = args.names or list(config.collectors)
    if not names:
        log.error("no COLLECTORS configured in %s", args.config)
        return 2

    failed = 0
    for name in names:
        try:
            queries, rows = run_collector(config, name)
        except Exception:
            failed += 1
            log.exception("%s: failed", name)
        else:
            log.info("%s: %d queries, %d history rows", name, queries, rows)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

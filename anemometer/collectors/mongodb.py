"""MongoDB collector: reads the database profiler (``<db>.system.profile``).

Settings (``COLLECTORS`` entry)::

    {
        "dbms": "mongodb",
        "datasource": "mongo",              # storage DATASOURCES entry
        "hostname": "mongo1.example.com",   # shown as the query's host
        "uri": "mongodb://user:pass@mongo1.example.com:27017",
        "databases": ["app"],               # optional; default: all user databases
        "max_entries": 100000,              # optional; per database and run
        "timezone": "Asia/Seoul",           # optional; default: local time
    }

Profiling must be enabled on the databases, e.g. ``db.setProfilingLevel(1,
{slowms: 100})``. The profile collection is capped, so run the collector
often enough that entries aren't overwritten before they are read.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import datetime
from typing import Any

from pymongo import MongoClient

from anemometer import mongo
from anemometer.collectors.base import Collector, Event, Result, register, summarize_events

__all__ = ["MongoCollector", "event_from_profile"]

SYSTEM_DATABASES = frozenset({"admin", "config", "local"})
# Commands Anemometer itself (or drivers) run that aren't application queries.
IGNORED_COMMANDS = frozenset(
    {
        "buildInfo",
        "collStats",
        "dbStats",
        "explain",
        "hello",
        "isMaster",
        "listCollections",
        "listDatabases",
        "listIndexes",
        "ping",
        "profile",
        "serverStatus",
    }
)


def _sample_json(command: Mapping[str, Any]) -> str:
    from bson import json_util

    return json_util.dumps(command)


def event_from_profile(entry: Mapping[str, Any], hostname: str) -> Event | None:
    """Turn a profiler entry into an event (``None`` for entries to skip)."""
    namespace = str(entry.get("ns", ""))
    database, _, collection = namespace.partition(".")
    if not collection or collection.startswith("system."):
        return None
    command = mongo.runnable_command(entry)
    if not command or mongo.command_name(command) in IGNORED_COMMANDS:
        return None

    plan = entry.get("planSummary")
    affected = entry.get("nModified", entry.get("ndeleted", entry.get("ninserted")))
    return Event(
        checksum=mongo.checksum(namespace, command),
        fingerprint=mongo.fingerprint(namespace, command),
        sample=_sample_json(command),
        ts=entry["ts"],
        hostname=hostname,
        db=database,
        user=entry.get("user") or None,
        client=entry.get("client"),
        query_time=float(entry.get("millis", 0)) / 1000,
        rows_sent=entry.get("nreturned"),
        rows_examined=entry.get("docsExamined"),
        rows_affected=affected,
        full_scan=None if plan is None else str(plan).startswith("COLLSCAN"),
        filesort=None if plan is None else bool(entry.get("hasSortStage")),
    )


@register
class MongoCollector(Collector):
    dbms = "mongodb"

    def _databases(self, client: MongoClient) -> list[str]:
        configured = self.settings.get("databases")
        if configured:
            return list(configured)
        return [name for name in client.list_database_names() if name not in SYSTEM_DATABASES]

    def _entries(self, client: MongoClient, database: str, since: datetime | None) -> Iterator:
        query = {"ts": {"$gt": since}} if since else {}
        limit = int(self.settings.get("max_entries", 100000))
        return client[database]["system.profile"].find(query).sort("ts", 1).limit(limit)

    def collect(self, state: Mapping[str, Any]) -> Result:
        hostname = self.setting("hostname")
        last_seen: dict[str, str] = dict(state.get("last_ts", {}))
        events: list[Event] = []
        with MongoClient(self.setting("uri"), tz_aware=True) as client:
            for database in self._databases(client):
                since = last_seen.get(database)
                newest = None
                for entry in self._entries(
                    client, database, datetime.fromisoformat(since) if since else None
                ):
                    newest = entry["ts"]
                    event = event_from_profile(entry, hostname)
                    if event is not None:
                        events.append(event)
                if newest is not None:
                    last_seen[database] = newest.isoformat()
        result = summarize_events(events, self.tz)
        result.state = {"last_ts": last_seen}
        return result

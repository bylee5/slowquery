"""MongoDB: ``explain`` (queryPlanner only), indexes and collection statistics.

Connection details returned by the ``PLUGINS["explain"]`` callback::

    {"dbms": "mongodb", "uri": "mongodb://...", "db": "app"}

``db`` defaults to the history row's ``db_max``. The query is the row's
``sample``: the command as collected, in MongoDB extended JSON.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from bson import json_util
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from anemometer import mongo
from anemometer.explain import ExplainError, SourceExplainer, register

__all__ = ["MongoExplainer"]

# Commands the explain command accepts.
EXPLAINABLE = frozenset(
    {"aggregate", "count", "delete", "distinct", "find", "findAndModify", "findandmodify", "update"}
)
STATUS_FIELDS = (
    "count",
    "size",
    "avgObjSize",
    "storageSize",
    "freeStorageSize",
    "nindexes",
    "totalIndexSize",
)


def _pretty(value: Any) -> str:
    return json_util.dumps(value, indent=2, ensure_ascii=False)


@register
class MongoExplainer(SourceExplainer):
    dbms = "mongodb"

    def __init__(self, client: MongoClient, database: str, command: dict[str, Any]) -> None:
        self._client = client
        self._db = client[database]
        self.command = command

    @classmethod
    def connect(
        cls, info: Mapping[str, Any], sample: Mapping[str, Any], *, timeout: float
    ) -> MongoExplainer:
        uri = info.get("uri")
        if not uri:
            raise ExplainError("Missing field uri")
        database = info.get("db") or sample.get("db_max")
        if not database:
            raise ExplainError("Missing field db")
        try:
            command = json_util.loads(sample.get("sample") or "{}")
        except ValueError as exc:
            raise ExplainError(f"Sample is not a MongoDB command: {exc}") from exc
        client: MongoClient = MongoClient(
            uri, serverSelectionTimeoutMS=int(timeout * 1000), connectTimeoutMS=int(timeout * 1000)
        )
        try:
            client.admin.command("ping")
        except PyMongoError as exc:
            client.close()
            raise ExplainError(f"Connection error: {exc}") from exc
        return cls(client, database, command)

    def close(self) -> None:
        self._client.close()

    @property
    def collection(self) -> str | None:
        value = self.command.get(mongo.command_name(self.command))
        return value if isinstance(value, str) else None

    def explain(self) -> str:
        name = mongo.command_name(self.command)
        if name not in EXPLAINABLE:
            return f"explain is not available for {name or 'this'} command\n"
        try:
            result = self._db.command({"explain": self.command, "verbosity": "queryPlanner"})
        except PyMongoError as exc:
            return f"{exc}\n"
        return _pretty(result.get("queryPlanner", result)) + "\n"

    def definitions(self) -> str:
        if self.collection is None:
            return ""
        try:
            indexes = list(self._db[self.collection].list_indexes())
        except PyMongoError:
            return ""
        return "\n".join(json_util.dumps(index, ensure_ascii=False) for index in indexes)

    def status(self) -> str:
        if self.collection is None:
            return ""
        try:
            stats = next(
                self._db[self.collection].aggregate([{"$collStats": {"storageStats": {}}}]), {}
            ).get("storageStats", {})
        except PyMongoError:
            return ""
        lines = [f"{'ns':>20} : {self._db.name}.{self.collection}\n"]
        lines += [f"{key:>20} : {stats[key]}\n" for key in STATUS_FIELDS if key in stats]
        return "".join(lines)

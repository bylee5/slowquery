"""MongoDB command helpers shared by the collector and the explain adapter.

* :func:`runnable_command` turns a profiler entry into the command that was
  run (profiler entries for updates and deletes only hold the statement);
* :func:`query_shape` replaces the literal values in a command with ``"?"``,
  so that commands differing only in values get the same fingerprint.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

__all__ = [
    "checksum",
    "command_name",
    "fingerprint",
    "query_shape",
    "runnable_command",
]

# Command fields that don't change what a command does.
NOISE_FIELDS = frozenset(
    {
        "$audit",
        "$client",
        "$clusterTime",
        "$db",
        "$readPreference",
        "apiDeprecationErrors",
        "apiStrict",
        "apiVersion",
        "autocommit",
        "batchSize",
        "comment",
        "cursor",
        "databaseVersion",
        "lsid",
        "maxTimeMS",
        "mayBypassWriteBlocking",
        "ordered",
        "readConcern",
        "shardVersion",
        "signature",
        "singleBatch",
        "startTransaction",
        "txnNumber",
        "writeConcern",
    }
)
# Values under these keys describe the query's shape and are kept as they are.
KEEP_VALUE_FIELDS = frozenset({"sort", "projection", "hint", "$sort", "$project"})
PLACEHOLDER = "?"


def runnable_command(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The command a profiler entry describes, without noise fields.

    ``getmore`` entries map to the command that opened the cursor; ``update``
    and ``remove`` statements are wrapped into ``update``/``delete`` commands.
    """
    op = entry.get("op")
    collection = str(entry.get("ns", "")).partition(".")[2]
    command = dict(entry.get("command") or {})
    if op == "getmore" and entry.get("originatingCommand"):
        command = dict(entry["originatingCommand"])
    elif op == "update":
        command = {"update": collection, "updates": [command]}
    elif op == "remove":
        command = {"delete": collection, "deletes": [command]}
    return {key: value for key, value in command.items() if key not in NOISE_FIELDS}


def command_name(command: Mapping[str, Any]) -> str:
    return next(iter(command), "")


def _shape(value: Any, keep: bool) -> Any:
    if isinstance(value, Mapping):
        return {key: _shape(item, keep or key in KEEP_VALUE_FIELDS) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        if all(not isinstance(item, (Mapping, list, tuple)) for item in value):
            return value if keep else [PLACEHOLDER]  # IN lists of any length look the same
        return [_shape(item, keep) for item in value]
    if keep or (isinstance(value, str) and value.startswith("$")):  # field paths
        return value
    return PLACEHOLDER


def query_shape(command: Mapping[str, Any]) -> dict[str, Any]:
    """The command with literal values replaced by "?" (the command name's value is kept)."""
    name = command_name(command)
    return {
        key: (value if key == name else _shape(value, key in KEEP_VALUE_FIELDS))
        for key, value in command.items()
    }


def _json(value: Any, **kwargs: Any) -> str:
    from bson import json_util

    return json.dumps(json.loads(json_util.dumps(value)), ensure_ascii=False, **kwargs)


def fingerprint(namespace: str, command: Mapping[str, Any]) -> str:
    """A readable normalized form, e.g. ``app.orders.find({"filter": {"a": "?"}})``."""
    shape = query_shape(command)
    name = command_name(shape)
    arguments = {key: value for key, value in shape.items() if key != name}
    return f"{namespace}.{name}({_json(arguments)})"


def checksum(namespace: str, command: Mapping[str, Any]) -> str:
    """32 hex digits identifying the query shape on this namespace."""
    canonical = f"{namespace}\n{_json(query_shape(command), sort_keys=True)}"
    return hashlib.md5(canonical.encode("utf-8")).hexdigest().upper()

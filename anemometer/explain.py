"""Execution plans and table information from the server a query ran on.

The review tables only store the query text, so a site-specific callback
(``PLUGINS["explain"]`` in the configuration) maps a history row -- the sample
plus columns such as ``hostname_max`` -- to connection details for that
server. The ``"dbms"`` key of those details picks the implementation
(``mysql`` if absent); implementations live in :mod:`anemometer.sources` and
are imported on first use, so their drivers are only needed when used.

An explainer is bound to one query and keeps its own connection. Nothing is
ever executed on the source server: only plans and metadata are read.
"""

from __future__ import annotations

import importlib
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Callable, ClassVar, Optional

__all__ = ["CONNECT_TIMEOUT", "ExplainError", "SourceExplainer", "open_explainer", "register"]

CONNECT_TIMEOUT = 1  # seconds

ConnectionCallback = Callable[[Mapping[str, Any]], Optional[Mapping[str, Any]]]

_EXPLAINERS: dict[str, type[SourceExplainer]] = {}


class ExplainError(Exception):
    """No usable connection to the query's server."""


class SourceExplainer(ABC):
    """Plan and metadata lookups for one query on its source server."""

    dbms: ClassVar[str]

    @classmethod
    @abstractmethod
    def connect(
        cls, info: Mapping[str, Any], sample: Mapping[str, Any], *, timeout: float
    ) -> SourceExplainer:
        """Connect using ``info`` (from the callback) for the history row ``sample``.

        :raises ExplainError: if details are missing or the connection fails.
        """

    @abstractmethod
    def explain(self) -> str:
        """The execution plan as text, or an error message."""

    @abstractmethod
    def definitions(self) -> str:
        """Definitions of the tables (or collections) the query uses."""

    @abstractmethod
    def status(self) -> str:
        """Size and statistics of the tables (or collections) the query uses."""

    @abstractmethod
    def close(self) -> None: ...

    def __enter__(self) -> SourceExplainer:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def register(cls: type[SourceExplainer]) -> type[SourceExplainer]:
    """Class decorator: make an implementation available under its ``dbms`` name."""
    _EXPLAINERS[cls.dbms] = cls
    return cls


def explainer_class(dbms: str) -> type[SourceExplainer]:
    if dbms not in _EXPLAINERS:
        try:
            importlib.import_module(f"anemometer.sources.{dbms}")
        except ModuleNotFoundError as exc:
            if exc.name == f"anemometer.sources.{dbms}":
                raise ExplainError(f"Unsupported dbms {dbms}") from None
            raise ExplainError(f"Driver for {dbms} is not installed ({exc.name})") from exc
    return _EXPLAINERS[dbms]


def open_explainer(
    get_connection: ConnectionCallback,
    sample: Mapping[str, Any],
    *,
    timeout: float = CONNECT_TIMEOUT,
) -> SourceExplainer:
    """Connect to the server a history row came from (see the module docstring)."""
    info = get_connection(sample) or {}
    return explainer_class(info.get("dbms") or "mysql").connect(info, sample, timeout=timeout)

"""The seam between the pipeline and Artio: read-only SQL, plus the run record both clients share."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Protocol, runtime_checkable

from fpm.domain import _Model


class RunInfo(_Model):
    run_id: str
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    dlt_load_id: str | None = None
    logs_url: str | None = None


@runtime_checkable
class WarehouseClient(Protocol):
    def query(self, sql: str) -> list[dict]: ...


class PyosoClient:
    """Live warehouse reads. Never constructed by the unit tests."""

    def __init__(self, api_key: str | None = None) -> None:
        from pyoso import Client

        self._sql = Client(api_key=api_key or os.environ["OSO_API_KEY"])

    def query(self, sql: str) -> list[dict]:
        return self._sql.to_pandas(sql).to_dict("records")


class FakeWarehouseClient:
    """Canned rows for offline tests; records what it was asked."""

    def __init__(self, query_rows: list[dict] | None = None) -> None:
        self._rows = query_rows or []
        self.queries: list[str] = []

    def query(self, sql: str) -> list[dict]:
        self.queries.append(sql)
        return list(self._rows)

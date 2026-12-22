"""Read a metric's PUBLISHED daily reading, so a reviewer adjudicates the number everyone else sees.

Artio measures every metric hourly and keeps one reading a day in `pgf_sla_observations_daily`,
after voids, backfills and the age guard. This adapter reads that row and fetches nothing: a review
that took its own measurement would judge a number that appears nowhere in the public record.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fpm.domain import Claim, EvidenceRef, MeasurementWindow, Reading
from fpm.hashing import oso_evidence
from fpm.manifest import FunctionSpec
from fpm.oso.client import WarehouseClient

DAILY = "filecoin.pgf_monitor.pgf_sla_observations_daily"


def _sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class PublishedReadingAdapter:
    version = "1.0.0"

    def __init__(self, client: WarehouseClient, name: str) -> None:
        self._client = client
        self.name = name

    def fetch(self, fn: FunctionSpec, team: str, window: MeasurementWindow) -> Reading:
        day = window.end.date().isoformat()
        rows = self._client.query(
            "SELECT observed_at, observed_value, method, note "
            f"FROM {DAILY} WHERE observed_at = {_sql_text(day)} AND team = {_sql_text(team)} "
            f"AND function_id = {_sql_text(fn.function_id)} "
            f"AND metric = {_sql_text(fn.sla.metric)} ORDER BY method"
        )
        # pandas hands a SQL NULL back as NaN, which is neither None nor valid canonical JSON.
        rows = [{k: None if v != v else v for k, v in row.items()} for row in rows]
        # A recovered day can hold a value-less row beside the backfilled one; the value wins, as
        # it does in the public mart. Two real values: the scheduled reading before a backfill.
        rows.sort(
            key=lambda r: (
                r["observed_value"] is None,
                str(r["method"]).startswith("backfill:"),
            )
        )
        chosen = rows[0] if rows else None
        value = chosen["observed_value"] if chosen else None
        metadata: dict = {"observed_at": day}
        if chosen is None:
            metadata["fetch_error"] = f"no published reading for {day}"
        else:
            metadata["method"] = chosen["method"]
            if chosen["note"]:
                metadata["note"] = chosen["note"]
        fingerprint = {"table": DAILY, "observed_at": day, "team": team, "metric": fn.sla.metric}
        canon, request, bundle = oso_evidence(rows, fingerprint, {})
        return Reading(
            team=team,
            function_id=fn.function_id,
            metric=fn.sla.metric,
            measurement_window=window,
            claim=Claim(
                value=None if value is None else float(value),
                origin="independent",
                source_ref=fn.source.base_url or "oso-warehouse",
                fetched_at=datetime.now(timezone.utc),
                evidence=EvidenceRef(
                    canonical_payload_hash=canon,
                    request_fingerprint=request,
                    evidence_bundle_hash=bundle,
                ),
                fetched_by=f"{self.name}@{self.version}",
            ),
            source_metadata=metadata,
            adapter=self.name,
            adapter_version=self.version,
        )

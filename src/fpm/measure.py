"""Fetch one function's reading and evaluate its SLA. No inference, no adjudication."""

from __future__ import annotations

from datetime import datetime, timezone

from fpm.adapters.base import Adapter
from fpm.adapters.registry import UnsupportedAdapterError
from fpm.domain import Claim, MeasurementWindow, Reading, SlaResult, window_for
from fpm.evaluate import evaluate_sla
from fpm.manifest import FunctionSpec


def error_reading(
    fn: FunctionSpec, team: str, window: MeasurementWindow, exc: Exception
) -> Reading:
    """A value-less reading standing in for a function whose fetch raised, so the batch continues.

    evaluate_sla turns the absent value into `indeterminate`; the error is preserved in
    source_metadata for the human adjudicator. Mirrors how a failed ingestion run is handled.
    """
    return Reading(
        team=team,
        function_id=fn.function_id,
        metric=fn.sla.metric,
        measurement_window=window,
        claim=Claim(
            value=None,
            origin="independent",
            source_ref=fn.source.base_url,
            fetched_at=datetime.now(timezone.utc),
            evidence=None,
            fetched_by="pipeline",
        ),
        source_metadata={"fetch_error": str(exc)},
        adapter=fn.source.adapter,
        adapter_version="error",
    )


def measure(
    fn: FunctionSpec,
    team: str,
    adapters: dict[str, Adapter],
    as_of: datetime,
) -> tuple[Adapter, Reading, SlaResult]:
    """Fetch one function and evaluate its SLA. Never raises for a source-side failure."""
    adapter = adapters[fn.source.adapter]
    if adapter.name != fn.source.adapter:  # defensive: registry contract
        raise UnsupportedAdapterError(fn.source.adapter)
    window = window_for(fn.sla.cadence, as_of)
    try:
        reading = adapter.fetch(fn, team, window)
    except Exception as exc:
        # Isolate a single function's fetch failure (egress block, network, API error) so it does
        # not abort the whole run. The value-less reading yields an indeterminate outcome with the
        # error recorded, and the remaining functions still run.
        reading = error_reading(fn, team, window, exc)
    return adapter, reading, evaluate_sla(reading, fn, team)

"""OsoAdapter: fetch a Reading by driving an OSO ingestion. Async run, bounded poll, then read back.

The Adapter interface stays synchronous (fetch blocks on the run poll). A non-terminal run within
poll_attempts, or a FAILED/CANCELED run, yields a value-less Reading so the evaluator returns
indeterminate; the next fetch of that function polls the same run again
(see `_pending`). No sleep is used: the FakeOsoClient is deterministic and the live client's own
network latency paces the loop.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from fpm.domain import Claim, EvidenceRef, MeasurementWindow, OsoRunRef, Reading
from fpm.hashing import oso_evidence
from fpm.manifest import FunctionSpec
from fpm.oso.client import OsoIngestionClient, RunInfo
from fpm.provision import (
    assert_egress_allowed,
    build_ingestion_config,
    config_fingerprint,
    config_shape_fingerprint,
    dataset_name,
)
from fpm.reduce import derive_observed
from fpm.transform.validate import bind_transform_sql, validate_transform_sql

_TERMINAL = {"SUCCESS", "FAILED", "CANCELED"}

# How far before the run was triggered its rows may have been loaded. A run that fails at dlt's
# load step leaves its package pending, and the NEXT run on that dataset loads that package and
# drops its own fetch: it reports SUCCESS over rows fetched a night earlier, and the reading lands
# a day late under the wrong date. An hour admits clock skew and a same-night retry, which loads
# the package its own first attempt left minutes before; a pending package from any earlier run
# is hours older.
_MAX_LOAD_LAG = timedelta(hours=1)


def _loaded_at(rows: list[dict]) -> datetime | None:
    """When dlt loaded these rows, from the newest `_dlt_load_id`; None if none carries one.

    Ingestion tables are `write_disposition: replace`, so the newest load is the only one. A load
    id is the epoch second dlt began extracting, which is when the source was actually asked.
    """
    load_ids = []
    for row in rows:
        try:
            load_ids.append(float(row["_dlt_load_id"]))
        except (KeyError, TypeError, ValueError):
            continue
    return datetime.fromtimestamp(max(load_ids), timezone.utc) if load_ids else None


def _stale_load(loaded_at: datetime | None, triggered_at: datetime) -> str | None:
    """Why the rows predate this run, or None when they are this run's (or carry no load id)."""
    if loaded_at is None or loaded_at >= triggered_at - _MAX_LOAD_LAG:
        return None
    return (
        f"rows were loaded at {loaded_at:%Y-%m-%d %H:%M} UTC, before this run was triggered at "
        f"{triggered_at:%Y-%m-%d %H:%M} UTC: a package left pending by an earlier failed run"
    )


class OsoAdapter:
    name = "oso"
    version = "0.1.0"

    def __init__(
        self,
        client: OsoIngestionClient,
        org_id: str,
        allowlist: set[str],
        poll_attempts: int = 30,
        poll_sleep: float = 0.0,
        dataset_namer: Callable[[str, str], str] = dataset_name,
    ) -> None:
        self._client = client
        self._org_id = org_id
        self._allowlist = allowlist
        self._poll_attempts = poll_attempts
        self._poll_sleep = poll_sleep
        # The durable name by default. The PR dry-run overrides it so a throwaway measurement
        # provisions its own dataset and can never reuse — or delete — a production one.
        self._dataset_namer = dataset_namer
        # Runs still going at the poll ceiling, by (team, function_id), so the retry pass polls
        # the same run instead of triggering a second one that would race it.
        self._pending: dict[tuple[str, str], tuple[str, str, datetime]] = {}

    def _ensure_dataset(self, fn: FunctionSpec, team: str, window: MeasurementWindow) -> str:
        name = self._dataset_namer(team, fn.function_id)
        desired = build_ingestion_config(fn, window, team)
        dataset_id = self._client.find_dataset(self._org_id, name)
        if dataset_id is not None:
            # A changed source declaration must propagate. OSO has no config-update mutation, so
            # if the attached config no longer matches, delete the stale dataset and recreate it.
            # (A config change is itself a goalpost event; fresh lineage is appropriate.)
            current = self._client.get_config(dataset_id)
            if current is None or config_shape_fingerprint(current) != config_shape_fingerprint(
                desired
            ):
                self._client.delete_dataset(dataset_id)
                dataset_id = None
        if dataset_id is None:
            # No credential is needed here: the auth block names a secret in OSO's environment,
            # and OSO refuses the attach ("Secret not found") if that name is missing.
            assert_egress_allowed(fn, self._allowlist)
            dataset_id = self._client.create_dataset(self._org_id, name, name)
            self._client.attach_rest_config(dataset_id, desired)
        return dataset_id

    def _poll(self, dataset_id: str, run_id: str) -> RunInfo | None:
        run: RunInfo | None = None
        for attempt in range(self._poll_attempts):
            # Polling spans minutes of live API calls; a transient error (5xx, network blip)
            # must not abort the run. Absorb it and keep polling until terminal or timeout.
            try:
                runs = {r.run_id: r for r in self._client.get_runs(dataset_id)}
                run = runs.get(run_id)
                if run and run.status in _TERMINAL:
                    return run
            except Exception:
                pass  # transient; retry on the next attempt
            if self._poll_sleep and attempt < self._poll_attempts - 1:
                time.sleep(self._poll_sleep)
        return run if run and run.run_id == run_id else None

    def _reading(
        self,
        fn: FunctionSpec,
        team: str,
        window: MeasurementWindow,
        value: float | None,
        run: RunInfo | None,
        rows: list[dict],
        fingerprint: dict,
        fetched_at: datetime,
        transform_error: str | None = None,
        stale_load: str | None = None,
        resumable: bool = False,
    ) -> Reading:
        run_ref = OsoRunRef(
            run_id=run.run_id if run else "none",
            status=run.status if run else "TIMEOUT",
            started_at=run.started_at if run else None,
            finished_at=run.finished_at if run else None,
            dlt_load_id=run.dlt_load_id if run else None,
            logs_url=run.logs_url if run else None,
        )
        canon, rf, bundle = oso_evidence(rows, fingerprint, run_ref.model_dump(mode="json"))
        claim = Claim(
            value=value,
            origin="independent",
            source_ref=fn.source.base_url,
            fetched_at=fetched_at,
            evidence=EvidenceRef(
                raw_payload_hash=None,
                canonical_payload_hash=canon,
                request_fingerprint=rf,
                evidence_bundle_hash=bundle,
                oso_run_ref=run_ref,
            ),
            fetched_by=f"{self.name}@{self.version}",
        )
        source_metadata = {"kind": fn.source.kind, "run_status": run_ref.status}
        if transform_error is not None:
            source_metadata["transform_error"] = transform_error
        if stale_load is not None:
            source_metadata["stale_load"] = stale_load
        if resumable:
            source_metadata["resumable"] = run_ref.run_id
        return Reading(
            team=team,
            function_id=fn.function_id,
            metric=fn.sla.metric,
            measurement_window=window,
            claim=claim,
            source_metadata=source_metadata,
            adapter=self.name,
            adapter_version=self.version,
            raw_rows=rows,
        )

    def _transform_value(
        self, fn: FunctionSpec, full: str, window: MeasurementWindow, now: datetime
    ) -> tuple[float | None, str | None]:
        """Run the bound transform SQL read-only. Return (value, None) on success, or
        (None, reason) if the transform is unusable, so the caller can surface why."""
        try:
            tree = validate_transform_sql(fn.transform.sql)
            bound = bind_transform_sql(tree, full, window.start, window.end, now)
            result = self._client.query(bound)
        except Exception as exc:
            # A validation failure (TransformSqlError) or a query error both map to a value-less
            # reading -> indeterminate, matching the poll-resilience ethos (a bad function never
            # aborts the batch). TransformSqlError is an Exception subclass, so this catches it.
            return None, f"transform failed: {exc}"
        if len(result) != 1:
            return None, f"transform returned {len(result)} rows, expected 1"
        cells = list(result[0].values())
        if len(cells) != 1 or cells[0] is None:
            return None, "transform result is not a single non-null cell"
        try:
            return float(cells[0]), None
        except (TypeError, ValueError):
            return None, "transform result is not numeric"

    def _read_rows(self, full: str | None) -> list[dict]:
        """Read the raw table, treating a not-yet-queryable table as empty (retryable)."""
        if not full:
            return []
        try:
            return self._client.query(f"SELECT * FROM {full}")
        except Exception:
            return []

    def fetch(self, fn: FunctionSpec, team: str, window: MeasurementWindow) -> Reading:
        fetched_at = datetime.now(timezone.utc)
        fingerprint = config_fingerprint(fn, window)
        pending = self._pending.get((team, fn.function_id))
        if pending is not None:
            dataset_id, run_id, triggered_at = pending
        else:
            dataset_id = self._ensure_dataset(fn, team, window)
            # Taken here, not with fetched_at: provisioning can take a while, and the stale-load
            # check should measure from the trigger itself.
            triggered_at = datetime.now(timezone.utc)
            run_id = self._client.trigger_run(dataset_id)
        run = self._poll(dataset_id, run_id)
        key = (team, fn.function_id)
        if run is None or run.status not in _TERMINAL:
            self._pending[key] = (dataset_id, run_id, triggered_at)
            return self._reading(
                fn, team, window, None, run, [], fingerprint, fetched_at, resumable=True
            )
        self._pending.pop(key, None)
        if run.status != "SUCCESS":
            return self._reading(fn, team, window, None, run, [], fingerprint, fetched_at)
        return self._read_success(
            fn, team, window, dataset_id, run, triggered_at, fingerprint, fetched_at
        )

    def _read_success(
        self,
        fn: FunctionSpec,
        team: str,
        window: MeasurementWindow,
        dataset_id: str,
        run: RunInfo,
        triggered_at: datetime,
        fingerprint: dict,
        fetched_at: datetime,
    ) -> Reading:
        full = self._client.table_full_name(dataset_id)
        rows = self._read_rows(full)
        # A freshly-materialized table can lag the run's SUCCESS by seconds-to-minutes
        # (Iceberg metadata propagation) — an immediate read then sees 0 rows and the
        # function goes indeterminate for no real reason. Retry bounded by poll_sleep.
        for _ in range(6):
            if rows or not self._poll_sleep:
                break
            time.sleep(self._poll_sleep)
            if not full:
                full = self._client.table_full_name(dataset_id)
            rows = self._read_rows(full)
        # The transform reads the same table, so these rows vouch for its input too.
        loaded_at = _loaded_at(rows)
        stale = _stale_load(loaded_at, triggered_at)
        if stale is not None:
            return self._reading(
                fn, team, window, None, run, rows, fingerprint, fetched_at, stale_load=stale
            )
        # Every `now` a manifest reads is the moment the source was asked, not the moment we got
        # round to reading the answer: an age (fil-b), a lag (goldsky, the head-lag epochs), and a
        # trailing window (oif-ipni's providers advertised in the last 24h) all describe the
        # snapshot, so they are evaluated against the snapshot's own clock. A later clock would
        # judge an old snapshot against a window it could not have seen. It matters on a retry,
        # which can load the package its failed first attempt fetched minutes earlier: on
        # 2026-10-11 that counted 8 minutes of our own delay as goldsky indexing lag (532s
        # against a true ~34s, under a 600s bar), and on a head-lag metric 8 minutes is 16
        # epochs. It also drops the poll time a normal run used to subtract, since fetched_at
        # precedes the fetch itself.
        measured_at = loaded_at or fetched_at
        if fn.transform is not None:
            if full:
                value, transform_error = self._transform_value(fn, full, window, measured_at)
            else:
                value, transform_error = None, "no raw table available"
        elif fn.source.extract:
            value = derive_observed(rows, fn.source.extract, measured_at)
            transform_error = None
        else:
            value = None
            transform_error = None
        return self._reading(
            fn, team, window, value, run, rows, fingerprint, fetched_at, transform_error
        )

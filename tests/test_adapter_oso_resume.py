"""A run still going at the poll ceiling is resumed, never re-triggered.

On 2026-12-15 three runs sat in OSO's queue and finished SUCCESS about two minutes after the poll
ceiling gave up. The readings were lost although the runs were fine, and a second run would have
raced the first. The retry pass now polls the same run id and reads its rows as fetch would.
"""

import time
from datetime import datetime, timezone

from fpm.adapters.oso import OsoAdapter
from fpm.domain import window_for
from fpm.manifest import load_manifest
from fpm.observe import retryable
from fpm.oso.client import FakeOsoClient

AS_OF = datetime(2026, 7, 1, tzinfo=timezone.utc)
ALLOW = {"api.drand.sh", "filfox.info", "api.llama.fi"}


class SlowRunClient(FakeOsoClient):
    """Reports RUNNING for the first `slow_polls` get_runs calls, then the run's real status."""

    def __init__(self, slow_polls: int, **kw):
        super().__init__(**kw)
        self.slow_polls = slow_polls
        self.triggers = 0
        self.polls = 0

    def trigger_run(self, dataset_id):
        self.triggers += 1
        return super().trigger_run(dataset_id)

    def get_runs(self, dataset_id):
        self.polls += 1
        runs = super().get_runs(dataset_id)
        if self.polls <= self.slow_polls:
            return [r.model_copy(update={"status": "RUNNING"}) for r in runs]
        return runs


def _setup(slow_polls, rows, status="SUCCESS"):
    fn = load_manifest("tests/fixtures/kernel_demo.yaml").functions[0]
    client = SlowRunClient(slow_polls, run_status=status, query_rows=rows)
    adapter = OsoAdapter(client, "org", ALLOW, poll_attempts=3)
    return fn, client, adapter, window_for(fn.sla.cadence, AS_OF)


def test_running_at_the_ceiling_is_resumed_without_a_second_trigger():
    fn, client, adapter, window = _setup(3, [{"expected": 5, "current": 5}])
    first = adapter.fetch(fn, "kernel-demo", window)
    assert first.claim.value is None
    assert first.source_metadata["run_status"] == "RUNNING"
    assert retryable(first)
    second = adapter.fetch(fn, "kernel-demo", window)
    assert second.claim.value == 0.0
    assert second.claim.evidence.oso_run_ref.status == "SUCCESS"
    assert second.claim.evidence.oso_run_ref.run_id == first.claim.evidence.oso_run_ref.run_id
    assert "resumable" not in second.source_metadata
    assert client.triggers == 1


def test_a_run_still_going_after_the_resume_stays_value_less():
    fn, client, adapter, window = _setup(99, [{"expected": 5, "current": 5}])
    adapter.fetch(fn, "kernel-demo", window)
    second = adapter.fetch(fn, "kernel-demo", window)
    assert second.claim.value is None
    assert second.source_metadata["run_status"] == "RUNNING"
    assert second.source_metadata["resumable"]
    assert client.triggers == 1


def test_a_resumed_run_that_fails_is_retried_with_a_fresh_trigger():
    fn, client, adapter, window = _setup(3, [], status="FAILED")
    adapter.fetch(fn, "kernel-demo", window)
    failed = adapter.fetch(fn, "kernel-demo", window)
    assert failed.source_metadata["run_status"] == "FAILED"
    assert "resumable" not in failed.source_metadata
    adapter.fetch(fn, "kernel-demo", window)
    assert client.triggers == 2


def test_a_resumed_run_keeps_the_stale_load_check_from_its_original_trigger():
    stale = [{"expected": 5, "current": 5, "_dlt_load_id": f"{time.time() - 86400:.6f}"}]
    fn, client, adapter, window = _setup(3, stale)
    adapter.fetch(fn, "kernel-demo", window)
    second = adapter.fetch(fn, "kernel-demo", window)
    assert second.claim.value is None
    assert "pending" in second.source_metadata["stale_load"]


def test_observe_all_retry_pass_resumes_the_run_and_lands_its_value():
    from fpm.observe import observe_all

    client = SlowRunClient(30, run_status="SUCCESS", query_rows=[{"date": 1, "tvl": 2_000_000}])
    out, failed = observe_all(
        ["tests/fixtures/chainsafe_oso.yaml"],
        "tests/fixtures",
        AS_OF,
        oso_client=client,
        org_id="org",
        allowlist=ALLOW,
        retries=2,
    )
    assert failed == []
    assert client.triggers == len(out)  # one trigger per function, none for the resume
    assert out[0].observed_value is not None

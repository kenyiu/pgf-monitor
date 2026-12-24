from datetime import datetime, timezone
from pathlib import Path

from fpm.domain import ApprovalDecision
from fpm.pipeline import run_review
from fpm.store import JsonlRecordStore
from fpm.synthesize import FakeReviewSynthesizer

AS_OF = datetime(2026, 7, 1, tzinfo=timezone.utc)

_MANIFEST = (
    "team: t\nmaintainers: [a]\nfunctions:\n"
    "  - function_id: broken\n    kernel_id: chain-sync-state\n"
    "    funded_project_oso_slug: drand\n    tier: essential\n"
    "    category: 'Blockchain Core & Physical Storage'\n"
    "    sub_category: 'Ledger & Consensus'\n"
    "    sla: {statement: s, metric: m, threshold: {op: '>=', value: 0.5}, cadence: daily}\n"
    "    source: {adapter: oso, kind: http-json, base_url: 'https://broken.example',"
    " query: /q, extract: {column: v, reduce: single}}\n"
    "  - function_id: good\n    kernel_id: chain-sync-state\n"
    "    funded_project_oso_slug: drand\n    tier: essential\n"
    "    category: 'Blockchain Core & Physical Storage'\n"
    "    sub_category: 'Ledger & Consensus'\n"
    "    sla: {statement: s, metric: m, threshold: {op: '>=', value: 0.5}, cadence: daily}\n"
    "    source: {adapter: oso, kind: http-json, base_url: 'https://ok.example',"
    " query: /q, extract: {column: v, reduce: single}}\n"
)


class _HalfBroken:
    """The warehouse read fails for the first function only."""

    def query(self, sql):
        if "'broken'" in sql:
            raise RuntimeError("trino error")
        return [{"observed_at": "2026-07-01", "observed_value": 1.0, "method": "m", "note": None}]


def test_one_function_error_does_not_abort_the_batch(tmp_path):
    manifest = tmp_path / "m.yaml"
    manifest.write_text(_MANIFEST)
    store = JsonlRecordStore(tmp_path / "out")
    bundles = run_review(
        manifest_path=manifest,
        fixtures_dir=Path("fixtures/responses"),
        synthesizer=FakeReviewSynthesizer(),
        store=store,
        decide=lambda r: ApprovalDecision(action="approve", approver="t"),
        as_of=AS_OF,
        oso_client=_HalfBroken(),
    )
    by = {b.recommendation.function_id: b for b in bundles}
    # both functions produced a verdict: the failure was isolated, not fatal
    assert set(by) == {"broken", "good"}
    assert by["good"].recommendation.sla_outcome == "pass"
    assert by["broken"].recommendation.sla_outcome == "indeterminate"
    assert "error" in str(by["broken"].dossier.reading.source_metadata).lower()

"""The PR gate over an `oso-sql` function.

The property under test is the one that makes the kind safe to have at all: the table allowlist is
supplied by the CALLER from the base ref, so a PR cannot both allowlist a table and read it. The
gate must therefore refuse a table it was not given.
"""

from __future__ import annotations

from fpm.manifest import FunctionSpec, Manifest, SlaSpec, SourceSpec
from scripts.validate_pr import validate_manifest

ALLOWED = {"filecoin.fdp_raw.rails"}
PRIVATE = "filecoin.funding_model_static.applicant_identity"


def _manifest(sql: str) -> Manifest:
    return Manifest(
        team="filoz",
        maintainers=["@someone"],
        functions=[
            FunctionSpec(
                function_id="curio-filecoin-pay-fwss-volume",
                kernel_id="dealmaking-pdp-retrieval",
                tier="essential",
                category="Blockchain Core & Physical Storage",
                sub_category="Block Production (mining)",
                sla=SlaSpec(
                    statement="Filecoin Pay volume across FWSS operators, measured daily",
                    metric="filecoin_pay_volume_fwss_usd",
                    unscored_reason="no-signed-bar",
                    cadence="daily",
                ),
                source=SourceSpec(adapter="oso-sql", kind="oso-sql", sql=sql),
            )
        ],
    )


GOOD = _manifest("SELECT COUNT(*) FROM filecoin.fdp_raw.rails")
PRIVATE_READ = _manifest(f"SELECT COUNT(*) FROM {PRIVATE}")


def test_gate_accepts_an_allowlisted_table():
    ok, md = validate_manifest(None, GOOD, set(), ALLOWED)
    assert ok, md


def test_gate_needs_no_egress_host_for_oso_sql():
    """An empty HOST allowlist must not fail an oso-sql entry — nothing is fetched."""
    ok, _ = validate_manifest(None, GOOD, set(), ALLOWED)
    assert ok


def test_gate_rejects_a_private_table():
    ok, md = validate_manifest(None, PRIVATE_READ, set(), ALLOWED)
    assert not ok
    assert "warehouse SQL rejected" in md and "applicant_identity" in md


def test_gate_fails_closed_when_given_no_table_allowlist():
    """A base ref predating _sql_allowlist.txt yields an empty set, which must refuse, not allow."""
    ok, md = validate_manifest(None, GOOD, set(), None)
    assert not ok
    assert "not on the warehouse allowlist" in md

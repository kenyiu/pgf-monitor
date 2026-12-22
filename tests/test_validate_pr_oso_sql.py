"""The PR gate and the live dry-run over an `oso-sql` function.

The property under test is the one that makes the kind safe to have at all: the table allowlist is
supplied by the CALLER from the base ref, so a PR cannot both allowlist a table and read it. Both
gates must therefore refuse a table they were not given — and refuse it BEFORE any query runs.
"""

from __future__ import annotations

import pytest
import yaml

from fpm.manifest import FunctionSpec, Manifest, SlaSpec, SourceSpec
from fpm.oso.client import FakeWarehouseClient
from scripts.dry_run_pr import dry_run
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


def _dry(manifest: Manifest, client, tables: set[str]):
    fn = manifest.functions[0]
    text = yaml.safe_dump(
        {
            "team": manifest.team,
            "functions": [
                {
                    "function_id": fn.function_id,
                    "sla": {"metric": fn.sla.metric, "cadence": "daily"},
                    "source": {"adapter": "oso-sql", "kind": "oso-sql", "sql": fn.source.sql},
                }
            ],
        },
        width=1000,
    )
    return dry_run(manifest, text, {fn.function_id}, client, set(), tables)


@pytest.mark.usefixtures("artio")
def test_dry_run_reads_the_warehouse():
    ok, md = _dry(GOOD, FakeWarehouseClient([{"_col0": 18801.89}]), ALLOWED)
    assert ok, md
    assert "observed 18801.89" in md


@pytest.mark.usefixtures("artio")
def test_dry_run_fails_closed_without_a_table_allowlist():
    client = FakeWarehouseClient([{"_col0": 1.0}])
    ok, md = _dry(GOOD, client, set())
    assert not ok and "not on the warehouse allowlist" in md
    assert client.queries == []


@pytest.mark.usefixtures("artio")
def test_dry_run_refuses_a_private_table_before_querying():
    client = FakeWarehouseClient([{"_col0": 1.0}])
    ok, md = _dry(PRIVATE_READ, client, ALLOWED)
    assert not ok and "applicant_identity" in md
    assert client.queries == []

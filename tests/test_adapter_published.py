from datetime import datetime, timezone

import pytest

from fpm.adapters.published import PublishedReadingAdapter
from fpm.domain import window_for
from fpm.manifest import load_manifest
from fpm.oso.client import FakeWarehouseClient

FN = load_manifest("tests/fixtures/chainsafe_oso.yaml").functions[0]


def _row(value, method="oso-hourly", note=None):
    return {"observed_at": "2026-12-20", "observed_value": value, "method": method, "note": note}


def _fetch(rows, as_of=datetime(2026, 12, 20, tzinfo=timezone.utc)):
    client = FakeWarehouseClient(rows)
    reading = PublishedReadingAdapter(client, "oso").fetch(FN, "t'x", window_for("daily", as_of))
    return reading, client.queries[0]


@pytest.mark.parametrize("hour", [0, 23])
def test_reviews_the_day_it_was_asked_for(hour):
    _, sql = _fetch([], datetime(2026, 12, 20, hour, tzinfo=timezone.utc))
    assert "observed_at = '2026-12-20'" in sql
    assert "team = 't''x'" in sql


def test_a_missing_day_is_an_explained_gap():
    reading, _ = _fetch([])
    assert reading.claim.value is None
    assert "no published reading for 2026-12-20" in reading.source_metadata["fetch_error"]


def test_null_from_pandas_is_not_a_number():
    reading, _ = _fetch([_row(float("nan"), note="void: wrong")])
    assert reading.claim.value is None
    assert reading.source_metadata["note"] == "void: wrong"


def test_a_backfill_fills_a_gap_but_never_displaces_a_real_reading():
    gap, _ = _fetch([_row(None), _row(4.0, "backfill:api.github.com")])
    assert gap.claim.value == 4.0
    both, _ = _fetch([_row(4.0, "backfill:api.github.com"), _row(5.0)])
    assert both.claim.value == 5.0

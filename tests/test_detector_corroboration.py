from datetime import datetime, timezone

from fpm.adapters.published import PublishedReadingAdapter
from fpm.detectors.corroboration import CorroborationDetector, build_detectors
from fpm.domain import window_for
from fpm.manifest import load_manifest
from fpm.oso.client import FakeWarehouseClient

AS_OF = datetime(2026, 7, 1, tzinfo=timezone.utc)


def _reading(value):
    fn = load_manifest("tests/fixtures/chainsafe_oso.yaml").functions[0]
    row = {"observed_at": "2026-07-01", "observed_value": value, "method": "m", "note": None}
    adapter = PublishedReadingAdapter(FakeWarehouseClient([row]), "oso")
    return adapter.fetch(fn, "chainsafe", window_for(fn.sla.cadence, AS_OF)), fn


def test_no_signal_when_corroborates():
    reading, fn = _reading(1_000_000)
    det = CorroborationDetector(FakeWarehouseClient(query_rows=[{"v": 1_020_000}]), "SELECT 1", "v")
    assert det.run(reading, fn).signal == "no_signal"


def test_signal_when_diverges():
    reading, fn = _reading(1_000_000)
    det = CorroborationDetector(FakeWarehouseClient(query_rows=[{"v": 5_000_000}]), "SELECT 1", "v")
    assert det.run(reading, fn).signal == "signal_detected"


def test_insufficient_when_no_corroborating_row():
    reading, fn = _reading(1_000_000)
    det = CorroborationDetector(FakeWarehouseClient(query_rows=[]), "SELECT 1", "v")
    assert det.run(reading, fn).signal == "insufficient_data"


def test_build_detectors_adds_corroboration_only_with_client():
    assert len(build_detectors()._detectors) == 1
    assert len(build_detectors(FakeWarehouseClient())._detectors) == 2


def test_registry_isolates_raising_detector():
    # A detector that raises (missing corroboration table, network error) must not
    # abort the review — it degrades to insufficient_data with the error in the note.
    class _Boom:
        contract = CorroborationDetector.contract

        def run(self, reading, fn):
            raise RuntimeError("TABLE_NOT_FOUND: oso.filecoin_tvl_independent")

    from fpm.detectors.base import DetectorRegistry

    reading, fn = _reading(1_000_000)
    results = DetectorRegistry([_Boom()]).results(reading, fn)
    assert len(results) == 1
    assert results[0].signal == "insufficient_data"
    assert "TABLE_NOT_FOUND" in results[0].note

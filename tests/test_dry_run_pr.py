"""The PR dry run executes the template released in Artio; these run a stand-in for it offline."""

import json

import pytest
import requests

from fpm.manifest import (
    FunctionSpec,
    Manifest,
    SlaSpec,
    SourceSpec,
    TransformSpec,
    load_manifest,
)
from fpm.oso.client import FakeWarehouseClient
from scripts import dry_run_pr
from scripts.dry_run_pr import changed_function_ids, dry_run

pytestmark = pytest.mark.usefixtures("artio")
FIXTURE = "tests/fixtures/chainsafe_oso.yaml"
ALLOW = {"api.llama.fi", "api.drand.sh", "filfox.info"}

TRANSFORM_YAML = """
team: tteam
functions:
  - function_id: p95
    sla: {metric: p95_latency_ms, cadence: daily, threshold: {op: "<=", value: 500}}
    source: {adapter: oso, kind: http-json, base_url: "https://api.llama.fi", query: /metrics}
    transform:
      sql: "SELECT max(latency_ms) FROM raw"
"""


@pytest.fixture
def http(monkeypatch):
    """Answer every request with `http.body`; record the calls."""

    class Http:
        body: object = []
        status = 200
        calls: list = []

    state = Http()
    state.calls = []

    def request(method, url, **kw):
        state.calls.append((method, url, kw))
        response = requests.Response()
        response.status_code = state.status
        response._content = json.dumps(state.body).encode()
        return response

    async def no_sleep(_):
        return None

    monkeypatch.setattr(dry_run_pr.requests, "request", request)
    monkeypatch.setattr(dry_run_pr.asyncio, "sleep", no_sleep)
    return state


def _run(head, client, text=None, allow=ALLOW, path=FIXTURE):
    changed = {f.function_id for f in head.functions}
    return dry_run(head, text or open(path).read(), changed, client, allow, set())


def _transform_manifest():
    """A manifest whose only function computes its value in SQL, not with an extract."""
    return Manifest(
        team="tteam",
        maintainers=["@someone"],
        functions=[
            FunctionSpec(
                function_id="p95",
                tier="essential",
                sla=SlaSpec(
                    statement="p95 under 500ms",
                    metric="p95_latency_ms",
                    threshold_op="<=",
                    threshold_value=500.0,
                    cadence="daily",
                ),
                source=SourceSpec(
                    adapter="oso",
                    kind="http-json",
                    base_url="https://api.llama.fi",
                    query="/metrics",
                    extract=None,
                ),
                transform=TransformSpec(sql="SELECT max(latency_ms) FROM raw"),
            )
        ],
    )


def test_extract_metric_is_measured_by_the_released_template(http):
    http.body = [{"date": 1782864000, "tvl": 5_000_000.0}]
    ok, md = _run(load_manifest(FIXTURE), FakeWarehouseClient())
    assert ok, md
    assert "observed 5000000.0" in md
    assert http.calls[0][1].startswith("https://api.llama.fi/")


def test_transform_metric_queries_the_warehouse_client(http):
    http.body = [{"latency_ms": 480}, {"latency_ms": 90}]
    client = FakeWarehouseClient([{"m": 480.0}])
    ok, md = _run(_transform_manifest(), client, TRANSFORM_YAML)
    assert ok, md
    assert "observed 480.0" in md
    assert client.queries == ["SELECT max(latency_ms) FROM raw"]


def test_off_allowlist_host_is_refused_before_any_request(http):
    head = load_manifest(FIXTURE)
    head.functions[0].source.base_url = "https://evil.example"
    ok, md = _run(head, FakeWarehouseClient())
    assert not ok and "allowlist" in md
    assert http.calls == []


def test_a_transform_reading_a_private_table_never_reaches_the_warehouse(http):
    """The sandbox limits a model to its declared tables; this runner's key has no such limit."""
    head = _transform_manifest()
    head.functions[0].transform.sql = "SELECT max(a) FROM filecoin.funding_model_static.x"
    client = FakeWarehouseClient([{"m": 1.0}])
    ok, _ = _run(head, client, TRANSFORM_YAML)
    assert not ok
    assert client.queries == []


@pytest.mark.parametrize("status", [302, 404, 502])
def test_a_non_200_answer_fails_the_gate(http, status):
    http.status = status
    ok, md = _run(load_manifest(FIXTURE), FakeWarehouseClient())
    assert not ok and f"HTTP {status}" in md
    assert all(kw["allow_redirects"] is False for _, _, kw in http.calls)


def test_a_missing_source_secret_is_named(http, monkeypatch):
    monkeypatch.delenv("BERYX_API_TOKEN", raising=False)
    head = _transform_manifest()
    head.functions[0].source.auth_secret_ref = "BERYX_API_TOKEN"
    text = TRANSFORM_YAML.replace(
        "query: /metrics", "query: /metrics, auth: {type: bearer, secret_ref: BERYX_API_TOKEN}"
    )
    ok, md = _run(head, FakeWarehouseClient(), text)
    assert not ok and "BERYX_API_TOKEN is not available" in md
    assert http.calls == []


def test_only_the_changed_function_is_fetched(http):
    http.body = [{"date": 1782864000, "tvl": 1.0}]
    text = open(FIXTURE).read() + (
        "  - function_id: untouched\n"
        "    source: {base_url: 'https://api.drand.sh', query: /x}\n"
    )
    head = load_manifest(FIXTURE)
    ok, md = _run(head, FakeWarehouseClient(), text)
    assert ok, md
    assert [c[1] for c in http.calls if "drand" in c[1]] == []
    assert len(http.calls) == 1


def test_a_secret_is_given_only_to_the_function_that_declares_it(http, monkeypatch):
    monkeypatch.setenv("BERYX_API_TOKEN", "fake-token")
    http.body = [{"date": 1782864000, "tvl": 1.0}]
    ok, md = _run(load_manifest(FIXTURE), FakeWarehouseClient())
    assert ok, md


def test_a_function_the_template_does_not_read_fails_the_gate(http):
    ok, md = _run(load_manifest(FIXTURE), FakeWarehouseClient(), "functions: []")
    assert not ok and "expected one reading" in md
    assert http.calls == []


def test_no_released_template_stops_the_run(artio):
    artio.code = ""
    with pytest.raises(RuntimeError, match="no released"):
        _run(load_manifest(FIXTURE), FakeWarehouseClient())


def test_nothing_changed_fetches_no_template(artio):
    ok, md = dry_run(load_manifest(FIXTURE), "", set(), FakeWarehouseClient(), ALLOW, set())
    assert ok and artio.fetched == 0


def test_changed_ids_detects_modified_and_added():
    base = load_manifest("tests/fixtures/chainsafe_oso.yaml")
    head = base.model_copy(deep=True)
    head.functions[0].sla.threshold_value = 2.0
    assert base.functions[0].function_id in changed_function_ids(base, head)

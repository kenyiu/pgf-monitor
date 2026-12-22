"""The deploy guards that keep the platform and other people's pending releases safe."""

import pytest

from scripts import deploy_udms as d

CODE = 'oso.Column(name="a", type="double")'


def _live(code=CODE):
    return {
        "id": "m1",
        "latestRevision": {"revisionNumber": 3},
        "latestRelease": {"revision": {"code": code}},
    }


def _model(code=CODE):
    return d.Model("probelab", "miner_power_by_agent", code)


def test_unchanged_code_is_left_alone():
    assert d.plan([_model()], {"miner_power_by_agent": _live()}) == []


def test_changed_code_is_planned():
    assert d.plan([_model()], {"miner_power_by_agent": _live("old")}) == [_model()]


def test_an_unreleased_revision_counts_as_changed():
    node = {"id": "m1", "latestRevision": {"revisionNumber": 1}, "latestRelease": None}
    assert d.plan([_model()], {"miner_power_by_agent": node}) == [_model()]


def test_only_the_probelab_model_is_deployed():
    assert [(m.dataset, m.name) for m in d.discover()] == [("probelab", "miner_power_by_agent")]


class _Api:
    """Answers the release mutations; `blockers` is what each check poll reports."""

    def __init__(self, blockers, pending=None):
        self.blockers, self.pending, self.sent = list(blockers), pending, []

    def mutate(self, name, input_type, value, fields):
        self.sent.append((name, value))
        return {
            "createDataModel": {
                "dataModel": {"id": "new", "latestRevision": {"revisionNumber": 1}}
            },
            "createDataModelRevision": {"dataModelRevision": {"id": "r"}},
            "stageDatasetRelease": {"candidate": {"id": "c"}},
        }.get(name, {})

    def candidate(self, dataset_id, where):
        if "status" in where:
            return self.pending
        return {"commitBlockers": self.blockers.pop(0)}

    def names(self):
        return [n for n, _ in self.sent]


@pytest.fixture
def api(monkeypatch):
    def install(blockers=(), pending=None):
        fake = _Api(blockers, pending)
        monkeypatch.setattr(d, "_mutate", fake.mutate)
        monkeypatch.setattr(d, "_candidate", fake.candidate)
        monkeypatch.setattr(d.time, "sleep", lambda _: None)
        return fake

    return install


def test_a_change_is_staged_checked_and_committed(api):
    fake = api([["CHECK_RUNNING"], []])
    live = {"miner_power_by_agent": _live()}
    d.release("org", "probelab", [_model(CODE + "  # new")], live)
    revision = dict(fake.sent)["createDataModelRevision"]
    assert revision["expectedRevisionNumber"] == 3
    assert revision["kind"] == "FULL"
    assert fake.names()[-2:] == ["stageDatasetRelease", "commitDatasetRelease"]


def test_a_failed_check_releases_nothing_and_leaves_nothing_open(api):
    fake = api([["CHECK_FAILED"]])
    with pytest.raises(SystemExit, match="nothing was released"):
        d.release("org", "probelab", [_model()], {})
    assert "commitDatasetRelease" not in fake.names()
    assert fake.names()[-1] == "closeDatasetReleaseCandidate"


def test_somebody_elses_pending_release_is_not_replaced(api):
    fake = api(pending={"id": "theirs", "createdBy": {"email": "k@example.com"}})
    with pytest.raises(SystemExit, match="already open"):
        d.release("org", "probelab", [_model()], {})
    assert fake.sent == []


def test_a_new_model_writes_on_top_of_its_empty_first_revision(api):
    fake = api([[]])
    d.release("org", "probelab", [_model(CODE)], {})
    revision = dict(fake.sent)["createDataModelRevision"]
    assert revision["dataModelId"] == "new"
    assert revision["expectedRevisionNumber"] == 1

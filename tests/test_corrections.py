import csv
import io

import pytest

from scripts import corrections as c

KEY = ["--team", "fil-b", "--function-id", "docs-open-issues", "--metric", "docs_open_issues"]
WHO = ["--reason", "r", "--author", "a"]


class _Client:
    def __init__(self):
        self.calls = []

    def upload_csv(self, model_id, text):
        self.calls.append((model_id, next(csv.DictReader(io.StringIO(text)))))
        return "u"

    def run_static_model(self, dataset_id, model_id, upload_id, write_disposition="REPLACE"):
        self.calls.append(write_disposition)


def _run(*args):
    client = _Client()
    return c.main([*args, *KEY, *WHO], client=client), client.calls


def test_nothing_is_written_without_yes():
    assert _run("void", "--date", "2026-12-20") == (0, [])


def test_void_appends_one_valueless_row():
    rc, (upload, disposition) = _run("void", "--date", "2026-12-20", "--yes")
    assert rc == 0 and disposition == "APPEND"
    assert upload[0] == c.READINGS_MODEL
    assert upload[1]["action"] == "void" and upload[1]["value"] == ""


def test_backfill_labels_where_the_value_came_from():
    _, (upload, _) = _run(
        "backfill", "--date", "2026-12-20", "--value", "0", "--source", "api.github.com", "--yes"
    )
    assert upload[1]["method"] == "backfill:api.github.com" and upload[1]["value"] == "0.0"


def test_set_changes_the_bar_from_a_date_onward():
    args = ["--from", "2026-12-01", "--op", "<=", "--value", "50", "--source", "signed-appendix"]
    _, (upload, _) = _run("set", *args, "--yes")
    assert upload[0] == c.THRESHOLDS_MODEL
    assert (upload[1]["from_date"], upload[1]["to_date"]) == ("2026-12-01", "")


def test_a_metric_the_registry_does_not_declare_is_refused():
    client = _Client()
    args = ["void", "--date", "2026-12-20", "--team", "x", "--function-id", "y", "--metric", "z"]
    assert c.main([*args, *WHO, "--yes"], client=client) == 1
    assert client.calls == []


def test_an_impossible_date_is_refused():
    with pytest.raises(SystemExit):
        c.main(["void", "--date", "2026-13-01", *KEY, *WHO])

"""Deploy the repo's Python UDMs to Artio, so what runs on the platform is what is in git.

  uv run python -m scripts.deploy_udms --oso-org UUID [--run] [--dry-run]

Sources: each `udms/<dataset>/<model>.py`. Only models whose code differs from the RELEASED
revision are touched, so a deploy with no change does nothing. `--dry-run` reads the platform and
prints what would change without writing.

A dataset has ONE pending release. If somebody else's is open, staging would silently replace its
contents, so the deploy stops instead.

The organization has versioning on, so releases go through stage -> check -> commit
(`createDataModelRelease` is rejected). `.github/workflows/deploy-udms.yml` runs this on merge to
main. Do not edit these models on the platform: the next deploy overwrites the edit.

The `filecoin.pgf_monitor` models are NOT deployed from here: they are maintained in Artio.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests

API = "https://api.oso.xyz/v1/graphql"
UDM_ROOT = Path("udms")

# Pinned by id: adopting a dataset by name could overwrite an unrelated one that shared it.
DATASETS = {"probelab": "fa60a4d7-c558-4e05-a4ad-bfdb84f61778"}


@dataclass(frozen=True)
class Model:
    dataset: str
    name: str
    code: str


_COLUMN = re.compile(r'oso\.Column\(\s*name="([^"]+)",\s*type="([^"]+)"')
_TERMINAL = {"SUCCESS", "FAILED", "CANCELED"}


def _gql(query: str, variables: dict) -> dict:
    r = requests.post(
        API,
        json={"query": query, "variables": variables},
        headers={
            "Authorization": f"Bearer {os.environ['OSO_API_KEY']}",
            # api.oso.xyz 403s python's default user agents
            "User-Agent": "curl/8.5.0",
        },
        timeout=60,
    )
    if r.status_code == 400:  # a schema change arrives as a bare 400; the body names the field
        raise RuntimeError(f"400 from {API}: {r.text[:1000]}")
    r.raise_for_status()
    body = r.json()
    if body.get("errors"):
        raise RuntimeError(f"GraphQL errors: {body['errors']}")
    return body["data"]


def _mutate(name: str, input_type: str, value: dict, fields: str) -> dict:
    payload = _gql(
        f"mutation($i:{input_type}!){{ {name}(input:$i){{ success message {fields} }} }}",
        {"i": value},
    )[name]
    # _gql only raises on HTTP or GraphQL errors; a mutation can still answer success=false.
    if not payload.get("success"):
        raise SystemExit(f"{name} failed: {payload.get('message')!r}")
    return payload


def schema_of(model: Model) -> list[dict]:
    cols = [{"name": n, "type": t} for n, t in _COLUMN.findall(model.code)]
    if not cols:
        raise SystemExit(f"{model.name}: no oso.Column(...) declarations found")
    return cols


def discover(root: Path = UDM_ROOT) -> list[Model]:
    out = [Model(p.parent.name, p.stem, p.read_text()) for p in sorted(root.glob("*/*.py"))]
    unknown = {m.dataset for m in out} - set(DATASETS)
    if unknown:
        raise SystemExit(f"udms/ folder(s) not pinned in DATASETS: {sorted(unknown)}")
    return out


def live_models(name: str) -> dict[str, dict]:
    """{model name: node} for a pinned dataset, after checking it is still the one we pinned."""
    dataset_id = DATASETS[name]
    d = _gql(
        "query($w:JSON){ datasets(first:1, where:$w){ edges{ node{ id name type } } } }",
        {"w": {"id": {"eq": dataset_id}}},
    )["datasets"]["edges"]
    if not d or d[0]["node"]["name"] != name or d[0]["node"]["type"] != "USER_MODEL":
        raise SystemExit(f"pinned dataset {name} {dataset_id} is missing or no longer matches")
    models: dict[str, dict] = {}
    after = None
    while True:
        page = _gql(
            "query($w:JSON,$a:String){ dataModels(first:100, after:$a, where:$w){ "
            "pageInfo{ hasNextPage endCursor } edges{ node{ id name "
            "latestRevision{ revisionNumber } "
            "latestRelease{ revision{ code } } } } } }",
            {"w": {"dataset_id": {"eq": dataset_id}}, "a": after},
        )["dataModels"]
        models.update({e["node"]["name"]: e["node"] for e in page["edges"]})
        if not page["pageInfo"]["hasNextPage"]:
            return models
        after = page["pageInfo"]["endCursor"]


def _released(node: dict | None) -> dict:
    return ((node or {}).get("latestRelease") or {}).get("revision") or {}


def plan(models: list[Model], live: dict[str, dict]) -> list[Model]:
    # Against what is RELEASED, not the latest revision: a revision whose release failed would
    # otherwise read as unchanged forever while the platform kept running the old code.
    return [m for m in models if _released(live.get(m.name)).get("code") != m.code]


def _candidate(dataset_id: str, where: dict) -> dict | None:
    d = _gql(
        "query($w:JSON,$c:JSON){ datasets(first:1, where:$w){ edges{ node{ "
        "releaseCandidates(first:1, where:$c){ edges{ node{ id status commitBlockers "
        "createdBy{ email } latestCheckFindings{ check message dataModel{ name } } "
        "} } } } } } }",
        {"w": {"id": {"eq": dataset_id}}, "c": where},
    )
    edges = d["datasets"]["edges"][0]["node"]["releaseCandidates"]["edges"]
    return edges[0]["node"] if edges else None


def refuse_foreign_candidate(dataset_id: str) -> None:
    pending = _candidate(dataset_id, {"status": {"eq": "open"}})
    if pending:
        who = (pending.get("createdBy") or {}).get("email", "unknown")
        raise SystemExit(
            f"a pending release {pending['id']} (by {who}) is already open on this dataset; "
            "commit or close it first, staging now would replace its contents"
        )


def release(
    org_id: str, dataset: str, changed: list[Model], live: dict[str, dict], polls: int = 90
) -> list[str]:
    """Create the revisions, stage them as one release, wait for its check, commit. Returns ids."""
    dataset_id = DATASETS[dataset]
    refuse_foreign_candidate(dataset_id)
    staged = []
    for m in changed:
        node = live.get(m.name)
        if node is None:
            created = _mutate(
                "createDataModel",
                "CreateDataModelInput",
                {"orgId": org_id, "datasetId": dataset_id, "name": m.name, "isEnabled": True},
                "dataModel{ id latestRevision{ revisionNumber } }",
            )["dataModel"]
            # A new model already holds an empty revision 1.
            node = created
            print(f"{m.name}: created model")
        revision = {
            "dataModelId": node["id"],
            "name": m.name,
            "language": "python",
            "code": m.code,
            "schema": schema_of(m),
            "kind": "FULL",
            "description": f"Deployed from filecoin-project/pgf-monitor {_sha()}",
            "cron": "",
            "expectedRevisionNumber": (node.get("latestRevision") or {}).get("revisionNumber", 0),
        }
        rev = _mutate(
            "createDataModelRevision",
            "CreateDataModelRevisionInput",
            revision,
            "dataModelRevision{ id }",
        )["dataModelRevision"]
        staged.append({"dataModelId": node["id"], "dataModelRevisionId": rev["id"]})

    candidate = _mutate(
        "stageDatasetRelease",
        "StageDatasetReleaseInput",
        {"datasetId": dataset_id, "revisions": staged, "description": f"pgf-monitor {_sha()}"},
        "candidate{ id }",
    )["candidate"]["id"]
    for _ in range(polls):
        time.sleep(10)
        state = _candidate(dataset_id, {"id": {"eq": candidate}}) or {}
        blockers = set(state.get("commitBlockers") or [])
        if not blockers:
            break
        if not blockers <= {"CHECK_NOT_RUN", "CHECK_RUNNING"}:
            for f in state.get("latestCheckFindings") or []:
                where = (f.get("dataModel") or {}).get("name", "release")
                print(f"FINDING {where} [{f['check']}]: {f['message']}")
            _close(candidate)
            raise SystemExit(f"release check refused: {sorted(blockers)}; nothing was released")
    else:
        _close(candidate)
        raise SystemExit("release check did not finish; nothing was released")
    _mutate("commitDatasetRelease", "CommitDatasetReleaseInput", {"candidateId": candidate}, "")
    print(f"{dataset}: released {', '.join(m.name for m in changed)}")
    return [e["dataModelId"] for e in staged]


def _close(candidate_id: str) -> None:
    """Never leave our own candidate open: it would block every later deploy."""
    _mutate(
        "closeDatasetReleaseCandidate",
        "CloseDatasetReleaseCandidateInput",
        {"candidateId": candidate_id},
        "",
    )


def _sha() -> str:
    return os.environ.get("GITHUB_SHA", "local")[:7]


def run_and_wait(dataset_id: str, model_ids: list[str], polls: int = 90) -> None:
    d = _mutate(
        "createUserModelRunRequest",
        "CreateUserModelRunRequestInput",
        {"datasetId": dataset_id, "selectedModels": model_ids},
        "runGroup{ runs(first:100){ edges{ node{ id } } } }",
    )
    # Run requests return a run GROUP since OSO's 2026-08 migration; the runs are inside it.
    edges = (((d.get("runGroup") or {}).get("runs") or {}).get("edges")) or []
    if not edges:
        raise SystemExit(f"run request returned no run: {d.get('message')!r}")
    ids = [e["node"]["id"] for e in edges]
    for _ in range(polls):
        time.sleep(10)
        runs = _gql(
            "query($w:JSON){ runs(first:100, where:$w){ edges{ node{ id status logsUrl } } } }",
            {"w": {"id": {"in": ids}}},
        )["runs"]["edges"]
        if len(runs) == len(ids) and all(r["node"]["status"] in _TERMINAL for r in runs):
            bad = [r["node"] for r in runs if r["node"]["status"] != "SUCCESS"]
            if bad:
                raise SystemExit("\n".join(f"run {b['status']}: {b.get('logsUrl')}" for b in bad))
            print(f"{len(ids)} run(s) succeeded")
            return
    raise SystemExit(f"runs not finished after {polls * 10}s: {ids}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="deploy_udms")
    ap.add_argument("--oso-org", required=True)
    ap.add_argument("--dataset", choices=sorted(DATASETS), help="default: all of them")
    ap.add_argument("--run", action="store_true", help="run what was released and wait for it")
    ap.add_argument("--dry-run", action="store_true", help="report the changes, write nothing")
    args = ap.parse_args(argv)
    if not os.environ.get("OSO_API_KEY"):
        print("OSO_API_KEY is not set", file=sys.stderr)
        return 1
    live = {name: live_models(name) for name in DATASETS}
    models = discover()
    for m in models:
        schema_of(m)  # fail before touching the platform
    for dataset in [args.dataset] if args.dataset else list(DATASETS):
        mine = [m for m in models if m.dataset == dataset]
        changed = plan(mine, live[dataset])
        print(f"{dataset}: {len(mine)} models, {len(changed)} changed")
        for m in changed:
            verb = "change" if _released(live[dataset].get(m.name)) else "create"
            print(f"  {verb} {m.name}")
        if args.dry_run or not changed:
            continue
        ids = release(args.oso_org, dataset, changed, live[dataset])
        if args.run:
            run_and_wait(DATASETS[dataset], ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

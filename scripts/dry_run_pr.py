"""Committee-labeled live dry-run over CHANGED functions only.

Runs the hourly measurement code RELEASED in Artio (`filecoin.pgf_monitor.pgf_monitor_readings`,
fetched at run time) over the PR's manifest, with a stand-in for the platform SDK that fetches over
HTTP and queries the warehouse read-only. So the gate proves the function live without model code
in git, and nothing is created on the platform.

Hosts and warehouse tables are checked against the BASE allowlists, so a label cannot smuggle in an
endpoint or a table the same PR added. The SQL is re-validated structurally here because the
sandbox's own backstop (a model can read only its declared tables) does not exist on this runner,
whose key can read private tables.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import types
from pathlib import Path

import pandas as pd
import requests

from fpm.governance.allowlist import host_allowed
from fpm.governance.diff import manifest_diff
from fpm.governance.fields import bucket_for
from fpm.manifest import FunctionSpec, Manifest
from fpm.oso.client import WarehouseClient
from fpm.transform.validate import validate_transform_sql, validate_warehouse_sql
from scripts.deploy_udms import _gql

TEMPLATE_NAME = "pgf_monitor_readings"
DATASET_ID = "08a2ed80-b58a-4b2b-8db4-c42f7538ccd0"


def changed_function_ids(base: Manifest | None, head: Manifest) -> set[str]:
    """Which functions this PR needs live proof for, derived from the semantic diff.

    A manifest-level change (a `team` rename) carries no function_id and would otherwise select
    nothing — but `team` names the model's table and keys every reading and threshold row, so it
    re-points every measurement the manifest makes. Those changes select ALL functions.
    """
    if base is None:
        return {f.function_id for f in head.functions}
    changes = manifest_diff(base, head)
    if any(not c.function_id and bucket_for(c.field_path) == "material" for c in changes):
        return {f.function_id for f in head.functions}
    return {c.function_id for c in changes if c.function_id}


class _Response:
    def __init__(self, response: requests.Response) -> None:
        self.status = response.status_code
        self._text = response.text

    def text(self) -> str:
        return self._text


class _Frame:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    async def as_pd(self) -> pd.DataFrame:
        return pd.DataFrame(self._rows)


class LocalContext:
    """The `oso.AsyncContext` calls the template makes, on this machine."""

    def __init__(self, client: WarehouseClient, needed_secret: str | None) -> None:
        self._client = client
        self._needed = needed_secret

    async def fetch(self, url, method="GET", headers=None, body=None, timeout=60) -> _Response:
        # Redirects are refused, not followed: the allowlist vouches for the declared host only.
        response = await asyncio.to_thread(
            requests.request,
            method,
            url,
            headers=headers,
            data=body,
            timeout=timeout,
            allow_redirects=False,
        )
        return _Response(response)

    async def query(self, sql: str) -> _Frame:
        return _Frame(await asyncio.to_thread(self._client.query, sql))

    async def secret(self, name: str) -> str:
        if name != self._needed:
            return ""
        value = os.environ.get(name, "")
        if not value:
            raise RuntimeError(f"secret {name} is not available to this runner")
        return value


def load_model(code: str, name: str) -> types.ModuleType:
    """Execute a model against stubs: `oso` exists only inside the platform sandbox, and
    pyarrow is used only to shape the returned table, so rows come back as plain dicts."""
    oso = types.ModuleType("oso")
    oso.model = lambda **_: lambda fn: fn
    oso.Capabilities = lambda **kw: kw
    oso.Column = lambda **kw: kw
    oso.Context = oso.AsyncContext = oso.DataFrame = object
    pa = types.ModuleType("pyarrow")
    pa.schema = lambda fields: fields
    for kind in ("string", "float64", "int64", "date32"):
        setattr(pa, kind, lambda: None)
    pa.timestamp = lambda unit: None
    pa.Table = types.SimpleNamespace(from_pylist=lambda rows, schema=None: rows)
    saved = {k: sys.modules.get(k) for k in ("oso", "pyarrow")}
    sys.modules.update(oso=oso, pyarrow=pa)
    try:
        module = types.ModuleType(name)
        exec(compile(code, name, "exec"), module.__dict__)  # noqa: S102 — released by the Artio maintainers
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value
    return module


def template_code() -> str:
    edges = _gql(
        "query($w:JSON){ dataModels(first:1, where:$w){ edges{ node{ "
        "latestRelease{ revision{ code } } } } } }",
        {"w": {"dataset_id": {"eq": DATASET_ID}, "name": {"eq": TEMPLATE_NAME}}},
    )["dataModels"]["edges"]
    release = edges[0]["node"]["latestRelease"] if edges else None
    if not release:
        raise RuntimeError(f"no released {TEMPLATE_NAME} model in Artio dataset {DATASET_ID}")
    return release["revision"]["code"]


def measure_once(
    fn: FunctionSpec,
    code: str,
    manifest_text: str,
    client: WarehouseClient,
    allowlist: set[str],
    sql_allowlist: set[str],
) -> dict:
    """One reading, as the released template would record it."""
    if fn.source.kind == "oso-sql":
        validate_warehouse_sql(fn.source.sql, sql_allowlist)
    elif not host_allowed(fn.source.base_url, allowlist):
        raise ValueError(f"egress not allowed: {fn.source.base_url} is not on the allowlist")
    if fn.transform is not None:
        validate_transform_sql(fn.transform.sql)
    module = load_model(code, TEMPLATE_NAME)
    files = {
        "head.yaml": manifest_text,
        "_allowlist.txt": "\n".join(sorted(allowlist)),
        "_sql_allowlist.txt": "\n".join(sorted(sql_allowlist)),
    }

    async def registry(context, token):
        return "pull-request", files

    parse = module.parse_yaml

    def only_this_function(text: str) -> dict:
        doc = parse(text)
        mine = [f for f in doc["functions"] if str(f.get("function_id")) == fn.function_id]
        return {**doc, "functions": mine}

    # The template measures every function it is given; only a guarded one may be fetched.
    if not hasattr(module, "_registry"):
        raise RuntimeError(f"{TEMPLATE_NAME} has no _registry to replace")
    module._registry = registry
    module.parse_yaml = only_this_function
    rows = asyncio.run(
        getattr(module, TEMPLATE_NAME)(LocalContext(client, fn.source.auth_secret_ref))
    )
    if len(rows) != 1 or rows[0]["function_id"] != fn.function_id:
        errors = [r.get("error") for r in rows]
        raise ValueError(f"expected one reading of {fn.function_id}, got {len(rows)}: {errors}")
    return rows[0]


def dry_run(
    head: Manifest,
    manifest_text: str,
    changed: set[str],
    client: WarehouseClient,
    allowlist: set[str],
    sql_allowlist: set[str],
) -> tuple[bool, str]:
    lines, ok, code = [], True, ""
    for fn in head.functions:
        if fn.function_id not in changed or fn.source.kind == "fixture":
            continue
        code = code or template_code()
        try:
            row = measure_once(fn, code, manifest_text, client, allowlist, sql_allowlist)
            passed = row["status"] == "ok"
            detail = f"observed {row['value']}" if passed else str(row["error"])
        except Exception as exc:  # noqa: BLE001 — one function must not abort the whole gate
            passed, detail = False, f"{type(exc).__name__}: {exc}"
        ok = ok and passed
        lines.append(f"{'PASS' if passed else 'FAIL'} {fn.function_id}: {detail}")
    md = "### Live dry-run\n\n" + (
        "\n".join(f"- {ln}" for ln in lines) or "- no changed live sources"
    )
    return ok, md


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dry_run_pr")
    ap.add_argument("head", help="path to the head (PR) manifest")
    ap.add_argument("--base", default="", help="path to the base manifest (empty for a new file)")
    ap.add_argument("--allowlist", default="registry/_allowlist.txt")
    ap.add_argument("--sql-allowlist", default="registry/_sql_allowlist.txt")
    ap.add_argument("--summary", default="", help="append the markdown summary to this file")
    args = ap.parse_args(argv)

    from fpm.governance.allowlist import load_allowlist, load_sql_allowlist
    from fpm.manifest import load_manifest
    from fpm.oso.client import PyosoClient

    # Absent means EMPTY, not permissive: on a base that predates the file, every warehouse table
    # is refused and an oso-sql metric reports that it cannot be proven — never a silent pass.
    sql_path = Path(args.sql_allowlist)
    sql_allowlist = load_sql_allowlist(sql_path) if sql_path.exists() else set()
    head = load_manifest(args.head)
    base = load_manifest(args.base) if args.base else None
    ok, md = dry_run(
        head,
        Path(args.head).read_text(),
        changed_function_ids(base, head),
        PyosoClient(),
        load_allowlist(args.allowlist),
        sql_allowlist,
    )
    if args.summary:
        with Path(args.summary).open("a") as f:
            f.write(md + "\n")
    print(md)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

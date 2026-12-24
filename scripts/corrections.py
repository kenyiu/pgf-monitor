"""Correct the published record on Artio. Appends one row; never edits or deletes a reading.

  uv run python -m scripts.corrections void      --date D --team T --function-id F --metric M --reason "..."
  uv run python -m scripts.corrections backfill  --date D ... --value V --source HOST --reason "..."
  uv run python -m scripts.corrections withdraw  --from D [--to D] --team T --function-id F --reason "..."
  uv run python -m scripts.corrections set       --from D [--to D] ... --op '>=' --value V --source signed-appendix --reason "..."

`void` nulls a reading that is WRONG; `backfill` supplies a day that is MISSING and is ignored where
a value already exists; `withdraw` and `set` change the bar over a date range. The daily models
apply them on their next hourly run and the public mart on its next daily rebuild. To undo one,
append another: the newest row wins for thresholds.

Prints the row and stops unless `--yes` is given. A backfill is only real if it reproduces the
value the hourly model would have read that day; see docs/metric-history.md.
"""

from __future__ import annotations

import argparse
import csv
import io
import os
from datetime import date, datetime, timezone
from pathlib import Path

from fpm.manifest import load_manifest

DATASET_ID = "001be281-56a1-4f60-b27f-2867d4e8ed5b"  # filecoin.pgf_monitor_records
READINGS_MODEL = "a37012ec-f3a5-485c-8b89-6037f6d5b748"  # corrections
THRESHOLDS_MODEL = "be9d1abf-5ea7-4d02-8166-01710d720f79"  # threshold_corrections
OPS = [">=", "<=", ">", "<", "=="]
SOURCES = ["provisional", "signed-appendix"]


def declared(registry: Path = Path("registry")) -> set[tuple[str, str, str]]:
    out = set()
    for path in registry.glob("*.yaml"):
        if not path.name.startswith("_"):
            m = load_manifest(path)
            out |= {(m.team, f.function_id, f.sla.metric) for f in m.functions}
    return out


def build_row(args: argparse.Namespace, now: datetime) -> tuple[str, dict]:
    """(static model id, the row to append)."""
    common = {
        "team": args.team,
        "function_id": args.function_id,
        "metric": args.metric,
        "action": args.action,
        "author": args.author,
        "reason": args.reason,
        "created_at": now.strftime("%Y-%m-%d %H:%M:%S+00:00"),
    }
    if args.action in ("void", "backfill"):
        backfill = args.action == "backfill"
        return READINGS_MODEL, common | {
            "observed_at": args.date.isoformat(),
            "value": args.value if backfill else None,
            "method": f"backfill:{args.source}" if backfill else "void",
        }
    setting = args.action == "set"
    return THRESHOLDS_MODEL, common | {
        "from_date": args.from_date.isoformat(),
        "to_date": args.to_date.isoformat() if args.to_date else None,
        "threshold_op": args.op if setting else None,
        "threshold_value": args.value if setting else None,
        "source": args.source if setting else None,
    }


def to_csv(row: dict) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(row), lineterminator="\n")
    writer.writeheader()
    writer.writerow({k: "" if v is None else v for k, v in row.items()})
    return buf.getvalue()


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="corrections")
    sub = ap.add_subparsers(dest="action", required=True)
    for action in ("void", "backfill", "withdraw", "set"):
        p = sub.add_parser(action)
        p.add_argument("--team", required=True)
        p.add_argument("--function-id", required=True)
        p.add_argument("--metric", required=True)
        p.add_argument("--reason", required=True)
        p.add_argument("--author", required=True, help="who decided this, e.g. a GitHub login")
        p.add_argument("--yes", action="store_true", help="append it (default: print only)")
        p.add_argument("--undeclared", action="store_true", help="allow a retired metric")
        if action in ("void", "backfill"):
            p.add_argument("--date", type=date.fromisoformat, required=True)
        else:
            p.add_argument("--from", dest="from_date", type=date.fromisoformat, required=True)
            p.add_argument("--to", dest="to_date", type=date.fromisoformat)
        if action in ("backfill", "set"):
            p.add_argument("--value", type=float, required=True)
        if action == "backfill":
            p.add_argument("--source", required=True, help="host the value was recovered from")
        if action == "set":
            p.add_argument("--op", choices=OPS, required=True)
            p.add_argument("--source", choices=SOURCES, required=True)
    return ap


def main(argv: list[str] | None = None, client=None) -> int:
    args = parser().parse_args(argv)
    key = (args.team, args.function_id, args.metric)
    if key not in declared() and not args.undeclared:
        print(f"{'/'.join(key)} is not in the registry; a typo here would correct nothing")
        return 1
    model_id, row = build_row(args, datetime.now(timezone.utc))
    print(to_csv(row), end="")
    if not args.yes:
        print("not appended; re-run with --yes")
        return 0
    if client is None:
        from fpm.oso.static_model import GraphqlStaticModelClient

        client = GraphqlStaticModelClient(os.environ["OSO_API_KEY"], org_id="")
    upload_id = client.upload_csv(model_id, to_csv(row))
    client.run_static_model(DATASET_ID, model_id, upload_id, write_disposition="APPEND")
    print("appended")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

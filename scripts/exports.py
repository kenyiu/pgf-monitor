"""Generate the two structural exports (see `fpm.exports` for what they are and why).

  uv run python -m scripts.exports write      # regenerate both CSVs from registry/

This is the only way these CSVs should ever change: they are derived from `registry/`, and
`tests/test_exports.py` fails when the committed copies disagree with it. Commit the result in the
same PR as the manifest change. Artio reads both files from main every hour, so there is nothing to
upload.
"""

from __future__ import annotations

import argparse

from fpm.exports import (
    FUNCTIONS_COLUMNS,
    FUNCTIONS_CSV,
    METRICS_COLUMNS,
    METRICS_CSV,
    function_rows,
    metric_rows,
    save_rows,
    unresolved_kernel_ids,
)


def write() -> int:
    functions, metrics = function_rows(), metric_rows()
    unresolved = unresolved_kernel_ids(metrics)
    if unresolved:
        # Refuse to publish a mapping that points at a kernel function which does not exist:
        # a consumer joining on kernel_id would silently lose the row.
        for team, function_id in unresolved:
            print(f"ERROR {team}/{function_id}: kernel_id names nothing in the inventory")
        return 1
    save_rows(functions, FUNCTIONS_COLUMNS, FUNCTIONS_CSV)
    save_rows(metrics, METRICS_COLUMNS, METRICS_CSV)
    print(f"{FUNCTIONS_CSV}: {len(functions)} rows")
    print(f"{METRICS_CSV}: {len(metrics)} rows")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="exports")
    ap.add_subparsers(dest="cmd", required=True).add_parser("write")
    ap.parse_args(argv)
    return write()


if __name__ == "__main__":
    raise SystemExit(main())

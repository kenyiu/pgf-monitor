"""Assemble the drafted manifest function (threshold omitted) and check its source host."""

from __future__ import annotations

from fpm.governance.allowlist import host_allowed
from fpm.report.infer import InferenceOutput

_TODO = "      # TODO(committee): set threshold {op, value} - required before this passes the validate gate"


def draft_function_yaml(inference: InferenceOutput, intent: str, function_id: str) -> str:
    e = inference.extract
    cadence_line = (
        f"      cadence: {inference.cadence}"
        if inference.cadence
        else "      # TODO cadence: daily|weekly|monthly"
    )
    statement = intent.strip().replace("\n", " ")[:200]
    extract_bits = [
        f"path: {e.path}",
        f"column: {e.column}",
        f"cast: {e.cast}",
        f"reduce: {e.reduce}",
        f"derive: {e.derive}",
    ]
    if e.timestamp_column:
        extract_bits.append(f"timestamp_column: {e.timestamp_column}")
    if e.column2:
        extract_bits.append(f"column2: {e.column2}")
    return (
        "\n".join(
            [
                f"  - function_id: {function_id}",
                "    tier: important  # TODO: confirm kernel tier",
                "    sla:",
                f'      statement: "{statement}"',
                f"      metric: {inference.metric}",
                _TODO,
                cadence_line,
                "    source:",
                "      adapter: oso",
                f"      kind: {inference.kind}",
                f'      base_url: "{inference.base_url}"',
                f'      endpoint: "{inference.endpoint}"',
                f'      query: "{inference.query}"',
                "      extract: { " + ", ".join(extract_bits) + " }",
            ]
        )
        + "\n"
    )


def validate_source(inference: InferenceOutput, allowlist: set[str]) -> list[str]:
    warnings: list[str] = []
    if not host_allowed(inference.base_url, allowlist):
        warnings.append(f"base_url host is not on the committee allowlist: {inference.base_url}")
    return warnings

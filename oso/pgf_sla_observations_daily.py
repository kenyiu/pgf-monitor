"""Daily kernel observations on OSO, shaped like filecoin.filpgf_sla_observations.

Rows, in order:
1. The imported history (pgf-monitor data/observations.csv at the cutover) as it stands, every
   method kept, as the published static model has it.
2. For each day after the history's last day: one reading per (day, team, function_id) from
   pgf_monitor_readings, the slot nearest 05:23 UTC with status ok (the nightly's time), else the
   nearest failed slot as a null value with its error as the note. Method `oso-hourly`.
3. Corrections: `void` nulls every row of that (day, team, function_id, metric) and notes why;
   `backfill` adds a row beside them unless the key already has a value, as
   scripts/observations.py does.
4. fpm.guards: an `age_*` reading that grew by more than the elapsed days + 1.0 against the last
   published value on an earlier day is nulled with fpm's reason text.
"""

from datetime import date
from typing import Any, Optional

import oso
import pyarrow as pa

AGE_GROWTH_TOLERANCE_DAYS = 1.0
NIGHTLY_MINUTE = 323
MODEL_METHOD = "oso-hourly"


def _day(value: Any) -> str:
    return str(value)[:10]


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if out != out else out


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    return None if text in ("", "nan", "None", "NaT") else text


def age_violation(prev_value: float, prev_day: str, value: float, day: str, unit_seconds: float) -> Optional[str]:
    """fpm.guards.age_growth_violation, same rule and reason text."""
    elapsed = (date.fromisoformat(day) - date.fromisoformat(prev_day)).days
    if elapsed < 0:
        return None
    growth = (value - prev_value) * (unit_seconds / 86400.0)
    if growth <= elapsed + AGE_GROWTH_TOLERANCE_DAYS:
        return None
    return (
        "impossible age growth: {:g} -> {:g} is +{:.2f} days across {} day(s) elapsed. An age clock can "
        "reset but cannot outrun wall time, so this reading is false rather than alarming; nulled instead "
        "of published"
    ).format(prev_value, value, growth, elapsed)


def pick_daily(readings: list[dict[str, Any]], after_day: str) -> list[dict[str, Any]]:
    """One row per (day, team, function_id): the ok slot nearest 05:23 UTC, else the nearest failed slot."""
    best: dict[tuple[str, str, str], tuple[tuple[int, int, str], dict[str, Any]]] = {}
    for r in readings:
        day = _day(r["observed_at"])
        if day <= after_day or not r.get("metric"):
            continue
        slot = str(r["poll_slot"])
        minute = int(slot[11:13]) * 60 + int(slot[14:16])
        ok = r.get("status") == "ok" and _num(r.get("value")) is not None
        rank = (0 if ok else 1, abs(minute - NIGHTLY_MINUTE), slot)
        key = (day, str(r["team"]), str(r["function_id"]))
        if key not in best or rank < best[key][0]:
            best[key] = (rank, r)
    out = []
    for (day, team, fid), (rank, r) in sorted(best.items()):
        ok = rank[0] == 0
        out.append({
            "observed_at": day, "team": team, "function_id": fid, "metric": str(r["metric"]),
            "observed_value": _num(r.get("value")) if ok else None, "method": MODEL_METHOD,
            "note": None if ok else ("fetch_error: " + str(_text(r.get("error")) or "no reading in any slot"))[:500],
            "_derive": _text(r.get("derive")),
        })
    return out


def build(history: list[dict[str, Any]], readings: list[dict[str, Any]], corrections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for h in history:
        rows.append({
            "observed_at": _day(h["observed_at"]), "team": str(h["team"]), "function_id": str(h["function_id"]),
            "metric": str(h["metric"]), "observed_value": _num(h.get("observed_value")),
            "method": str(h["method"]), "note": _text(h.get("note")), "_derive": None,
        })
    cutoff = max((r["observed_at"] for r in rows), default="0000-00-00")
    rows.extend(pick_daily(readings, cutoff))

    for c in sorted(corrections, key=lambda c: str(c.get("created_at"))):
        key = (_day(c["observed_at"]), str(c["team"]), str(c["function_id"]), str(c["metric"]))
        matches = [r for r in rows if (r["observed_at"], r["team"], r["function_id"], r["metric"]) == key]
        action = str(c.get("action")).strip().lower()
        if action == "void":
            for r in matches:
                r["observed_value"] = None
                r["note"] = ("void: " + str(_text(c.get("reason")) or ""))[:500]
        elif action == "backfill" and not any(r["observed_value"] is not None for r in matches):
            rows.append({
                "observed_at": key[0], "team": key[1], "function_id": key[2], "metric": key[3],
                "observed_value": _num(c.get("value")), "method": _text(c.get("method")) or "backfill:correction",
                "note": _text(c.get("reason")), "_derive": None,
            })

    published: dict[tuple[str, str, str], list[tuple[str, float]]] = {}
    for r in sorted(rows, key=lambda r: r["observed_at"]):
        series = (r["team"], r["function_id"], r["metric"])
        derive = r.get("_derive") or ""
        value = r["observed_value"]
        if r["method"] == MODEL_METHOD and value is not None and derive.startswith("age_"):
            earlier = [p for p in published.get(series, []) if p[0] < r["observed_at"]]
            if earlier:
                prev_day, prev_value = earlier[-1]
                reason = age_violation(prev_value, prev_day, value, r["observed_at"], 1.0 if derive == "age_seconds" else 86400.0)
                if reason:
                    r["observed_value"], r["note"] = None, reason
        if r["observed_value"] is not None:
            published.setdefault(series, []).append((r["observed_at"], float(r["observed_value"])))
    return rows


@oso.model(
    depends_on=[
        "filecoin.pgf_monitor.pgf_monitor_readings",
        "filecoin.pgf_monitor_records.observations_history",
        "filecoin.pgf_monitor_records.corrections",
    ],
    columns=[
        oso.Column(name="observed_at", type="varchar"),
        oso.Column(name="team", type="varchar"),
        oso.Column(name="function_id", type="varchar"),
        oso.Column(name="metric", type="varchar"),
        oso.Column(name="observed_value", type="double"),
        oso.Column(name="threshold_op", type="varchar"),
        oso.Column(name="threshold_value", type="double"),
        oso.Column(name="sla_outcome", type="varchar"),
        oso.Column(name="method", type="varchar"),
        oso.Column(name="note", type="varchar"),
    ],
)
async def pgf_sla_observations_daily(context: oso.AsyncContext) -> oso.DataFrame:
    async def fetch(sql: str) -> list[dict[str, Any]]:
        result = await context.query(sql)
        frame = await result.as_pd()
        out: list[dict[str, Any]] = []
        for row in frame.astype(object).to_dict("records"):
            out.append({str(k): (None if v is None or (isinstance(v, float) and v != v) else v) for k, v in row.items()})
        return out

    history = await fetch(
        "SELECT CAST(observed_at AS VARCHAR) AS observed_at, team, function_id, metric, "
        "CAST(observed_value AS DOUBLE) AS observed_value, method, CAST(note AS VARCHAR) AS note "
        "FROM filecoin.pgf_monitor_records.observations_history"
    )
    readings = await fetch(
        "SELECT CAST(observed_at AS VARCHAR) AS observed_at, CAST(poll_slot AS VARCHAR) AS poll_slot, team, "
        "function_id, metric, derive, value, status, error FROM filecoin.pgf_monitor.pgf_monitor_readings"
    )
    corrections = await fetch(
        "SELECT CAST(observed_at AS VARCHAR) AS observed_at, team, function_id, metric, "
        "CAST(value AS DOUBLE) AS value, action, method, reason, CAST(created_at AS VARCHAR) AS created_at "
        "FROM filecoin.pgf_monitor_records.corrections"
    )
    rows = build(history, readings, corrections)
    records = [{
        "observed_at": r["observed_at"], "team": r["team"], "function_id": r["function_id"], "metric": r["metric"],
        "observed_value": r["observed_value"], "threshold_op": None, "threshold_value": None, "sla_outcome": None,
        "method": r["method"], "note": r["note"],
    } for r in rows]
    schema = pa.schema([
        ("observed_at", pa.string()), ("team", pa.string()), ("function_id", pa.string()), ("metric", pa.string()),
        ("observed_value", pa.float64()), ("threshold_op", pa.string()), ("threshold_value", pa.float64()),
        ("sla_outcome", pa.string()), ("method", pa.string()), ("note", pa.string()),
    ])
    return pa.Table.from_pylist(records, schema=schema)

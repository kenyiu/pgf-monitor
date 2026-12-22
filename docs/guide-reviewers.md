# Reviewer guide — verify the metrics flow, run reviews, automate reports

For the ProPGF committee and anyone auditing the system. Like the project guide, you can
follow it yourself or hand it to a coding agent. Everything but the warehouse/live steps
runs offline.

## The pipeline in one line

manifest (repo) → hourly collection on Artio → one published reading a day → SLA evaluation → manipulation detectors →
bounded model recommendation → **human adjudication** → verdicts landed to the warehouse.

The repo is the trust anchor: every measurement period pins the manifest's git SHA, so
"what was promised" and "what was measured" are both auditable.

## 1. Sanity-check the registry (offline, seconds)

```bash
uv sync && uv run pytest -q                       # full deterministic suite
uv run python scripts/validate_draft.py --all     # every draft: schema + kernel + SQL
uv run python -m scripts.validate_pr registry/chainsafe.yaml   # gate check, any manifest
```

## 2. Run a review

Offline (fixture-backed team — the demo path, no network or credentials):

```bash
uv run fpm review chainsafe --manifest tests/fixtures/chainsafe.yaml --store /tmp/fpm_demo_store --dev-auto-approve
```

Live (today's published readings, real model recommendation, interactive adjudication). `--live-oso`
fetches nothing itself: you adjudicate the number the public page shows. `--as-of DATE` reviews an
earlier day:

```bash
export OSO_API_KEY=...   # org-scoped key
uv run fpm review chainsafe --live --live-oso --store .fpm_store
```

Each function prints `outcome → recommendation → adjudicated verdict`. You are the
adjudicator: the model's output is advisory (`a` approve / `revise` / `reject` /
`defer`). `--dev-auto-approve` exists for development only and says so loudly.

Outcome vocabulary: `pass` / `fail` / **`indeterminate`** (the source could not produce
a defensible number — never silently coerced to pass or fail) / **`unscored`** (a value
*was* measured, but no threshold is on file for that day — a manifest with no
`sla.threshold`, or a reading that predates the thresholds series). Don't conflate the
two: `indeterminate` is a fact-finding failure, `unscored` is the absence of an agreed
bar to judge a perfectly good reading against.

## 3. Land verdicts to the warehouse

```bash
uv run fpm land --store .fpm_store --oso-org <org-uuid>
```

Lands two static-model tables (defaults):
- `filpgf_sla_verdicts` — public: facts, provenance, the advisory narrative.
- `filpgf_sla_verdicts_private` — org-scoped superset: + adjudication note, approver.

Query them like any OSO table:

```sql
SELECT team, function_id, metric, observed_value, sla_outcome, adjudicated_status
FROM filecoin.filpgf_sla_verdicts.filpgf_sla_verdicts
ORDER BY team, function_id;
```

## 4. Reviewing a manifest PR

1. Read the **static-gate job summary**: validation problems, and the goalpost report —
   `MATERIAL`/`loosened` lines are the ones that need committee eyes. A threshold
   appearing or disappearing classifies as `MATERIAL` too (`tightened` for appearing,
   `loosened` for disappearing), same as any other goalpost move.
   A goalpost move never *fails* the job: material changes are reported and the gate still
   exits 0, because withdrawing or loosening a commitment is a governance decision for the
   committee, not a rule violation for CI to block. The gate goes red only on things no
   committee vote can make safe — schema errors, a kernel slot that doesn't match, transform SQL outside the single-SELECT guard, or a host that
   isn't on the allowlist.
2. If the entry looks right, apply the **`dry-run-ok` label**: the live dry-run
   fetches the measurement code released in Artio (`pgf_monitor_readings`), runs it once on the CI runner and posts the
   observed value. It creates nothing on Artio. If the entry declares an `auth.secret_ref`, the
   label also sends that token to the declared host, so check the host first.
   A FAILED run blocks merge — this is what catches "works on my machine" sources.
3. Host additions to `registry/_allowlist.txt` must land in an **earlier** PR than the
   manifest that uses them. Both `validate.yml` and `dry-run.yml` read the allowlist from the
   BASE branch, never the PR head, so a host added in the same PR is not yet trusted when its
   metric is checked: the static gate reports `base_url host not on allowlist` and the live
   dry-run cannot prove the metric at all. Approve the host PR first (approving it approves the
   egress), then the metric PR.
4. CODEOWNERS enforces that the team's own maintainers sign off on their file.

## 4b. The time series

Artio polls every adopted metric hourly, keeps one reading a day, joins it to the bar as it stood
that day, and rebuilds the public mart daily. The hourly and daily models live in the Artio dataset
`filecoin.pgf_monitor` and are edited there; this repo holds the registry.

| You merge | What happens |
|---|---|
| a new metric, host or secret | not measured until the Artio maintainers create or update its model |
| a changed threshold or query | nothing else to do; the models read `registry/` from main every hour |
| a new warehouse table in a query | the Artio maintainers update its model |
| a removed metric | polling writes nothing more for it; its table and history are kept |

The daily reading is the good one nearest 05:23 UTC, the time the old nightly ran, and it is **what
an SLA is judged on**.

**Correcting the record.** Append a correction; never edit a table or a CSV. The next hourly run
applies it and the mart follows on its next daily rebuild:

```bash
uv run python -m scripts.corrections void --date 2026-12-20 --team T --function-id F --metric M \
    --author your-github-login --reason "source served a stale page"     # add --yes to write
uv run python -m scripts.corrections backfill ... --value V --source api.github.com
uv run python -m scripts.corrections withdraw --from 2026-12-01 ...      # the bar, over a date range
uv run python -m scripts.corrections set --from 2026-12-01 --op '<=' --value 50 --source signed-appendix ...
```

Pass/fail is derived at render, so a corrected bar re-judges past readings instead of leaving them
scored against a number nobody agreed to. The tables are public: no agreement text in `--reason`.

## 5. The dashboard

```bash
scripts/demo_reviewer_flow.sh          # offline end-to-end demo of this whole guide
```

The public dashboard renders the kernel taxonomy with live SLA status per function and
per-function source history — hosted at
<https://www.artio.so/filecoin/propgf-kernel-health-live/view>, or run it locally:

```bash
uv sync --extra dashboards
export OSO_API_KEY=...
uv run marimo run dashboards/propgf-kernel-public.py
```

The separate internal view that also showed the Batch-3 funding slate was retired on 2026-09-14.
It had been published, which rendered private funding values into a page anyone could read.

## 4c. Adopting an `oso-sql` metric (committee only)

Most metrics fetch a public endpoint. `kind: oso-sql` instead runs ONE Trino SELECT over tables
already in the warehouse — reach for it when the number needs a join, which `transform` cannot
express because it binds exactly one `raw` table. The Filecoin Pay case is the worked example:
per-operator volume lives in `fdp_raw.daily_operator_metrics`, but the column that says which
operators belong to a service is in `fdp_raw.rails`.

```yaml
source:
  adapter: oso-sql
  kind: oso-sql          # no base_url / endpoint / query / params: nothing is fetched
  sql: |
    SELECT SUM(m.filecoin_pay_gross_payment_volume_run_rate_usd)
    FROM filecoin.fdp_raw.daily_operator_metrics AS m
    WHERE m.operator IN (
        SELECT DISTINCT operator FROM filecoin.fdp_raw.rails
        WHERE service = 'FWSS'
      )
```

**Why this is committee-only.** The dry run's `OSO_API_KEY` is org-scoped: it can read
`filpgf_private.*` and `funding_model_static.applicant_identity`. Unrestricted warehouse SQL in a
community PR could therefore lift applicant identity into a PUBLIC observation value — the same
objection that ruled out the Python-UDM escape hatch. So the guard mirrors the `raw` binding: one
SELECT, one scalar projection, and every table reference **fully qualified** and listed in
`registry/_sql_allowlist.txt`.

Two rules when allowlisting a table:

1. **It lands in an earlier PR than the metric.** `validate.yml` and `dry-run.yml` read the list
   from the BASE branch, never the PR head — exactly as with `_allowlist.txt` hosts.
2. **Prefer a table whose upstream is public.** Every http-json metric can be re-derived by an
   outside reader; a warehouse read breaks that unless the source data is public too. The two
   Filecoin Pay tables come from FDP's public parquet, so the numbers stay checkable.

Worth saying out loud when you adopt one: the reading is now **ours, not the team's**. It depends
on OSO's own ingestion cron rather than an endpoint the recipient controls, so a gap in our
pipeline looks like a gap in their metric and needs the same treatment as the 2026-08-22/23
outage. The `dry-run-ok` label proves it end to end before merging; to do the same from a checkout
(needs `OSO_API_KEY`):

```bash
uv run python -m scripts.dry_run_pr registry/<team>.yaml     # every function in the file; add --base to narrow
```

## Trust properties worth knowing

- **Evidence, not labels**: every reading carries an evidence bundle hash; citations
  bind to the hash, not to a URL that can change under you.
- **Manipulation detectors** run deterministically (indicators, not determinations) and
  ride with the recommendation.
- **Goalpost tracking**: SLA edits are diffed field-by-field and classified
  (material / new / trivial, tightened / loosened) — visible in every PR. A threshold
  appearing or disappearing is diffed the same way.
- **`indeterminate` is first-class**: a broken source is a fact to adjudicate, not a
  pass, not a fail. **`unscored`** is a different fact: the reading is fine, there is
  just no agreed bar to judge it against yet.
- **Two structural read guards, not a keyword blocklist**: an http-json `transform` may name only
  the `raw` table its own fetch landed, and an `oso-sql` metric may name only fully-qualified
  tables on `registry/_sql_allowlist.txt`. Both are enforced by parsing the SQL, so there is
  nothing to spell around.

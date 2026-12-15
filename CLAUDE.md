# filecoin-pgf-monitor — agent guide

Monitoring system for Filecoin ProPGF kernel funding. Teams commit (function, SLA,
source) manifests under `registry/`; the pipeline independently fetches, evaluates,
and lands verdicts. Full picture: `README.md`. Role-specific playbooks:
`docs/guide-projects.md` (teams) and `docs/guide-reviewers.md` (committee).

## Commands

```bash
uv sync                                   # install (Python 3.11+, uv only — never pip)
uv run pytest -q                          # full offline suite; MUST be green before any commit
uv run python scripts/validate_draft.py --all          # drafts: schema+kernel+SQL+allowlist
uv run python -m scripts.validate_pr registry/<team>.yaml   # the PR gate, locally
uv run python scripts/promote_draft.py registry/drafts/<team>.yaml --add-allowlist
uv run fpm review <team> [--store DIR] [--dev-auto-approve] [--live --live-oso --oso-org UUID]
uv run fpm observe [teams...] [--as-of DATE] [--dry-run] [--workers N] [--live-oso --oso-org UUID]  # manual run only, readings -> data/observations.csv (frozen archive, see below); N metrics at once (default 5), failed fetches retried twice at the end
uv run fpm report <team> --link URL [--intent "..."] [--out FILE]   # draft an entry from a URL
uv run fpm land --store DIR --oso-org UUID [--public-name N --private-name N]
uv run fpm contract <team> [--facts FILE] [--out FILE]   # render a grant contract from manifest + contracts/<team>.facts.yaml
uv run python scripts/observations.py void --date D --team T --function-id F --metric M --note "..."  # archive CSV only; live voids/backfills are rows in the OSO corrections table
uv run python -m scripts.exports write                  # regenerate data/kernel_{functions,metrics}.csv from registry/
uv run python -m scripts.exports upload --oso-org UUID  # regenerate, then republish both public static models
scripts/demo_project_flow.sh / scripts/demo_reviewer_flow.sh        # offline end-to-end demos
```

Skills (if your harness loads `.claude/skills/`), in program order:
`draft-kernel-application` (a KERNEL application for a team ALREADY doing a kernel function
unpaid — names the function from `_kernel.yaml`, proposes metrics where none exist, and carries
the two proposed form fields; kernel track only) · `draft-application` (any track, incl.
non-kernel Coordination/RFP)
(Karma form, pre-award) · `reconcile-metrics` (decide what a team is measured on; keep agreement
§3, registry, facts and dashboard in agreement) · `author-manifest` (a team encodes its agreed
set) · `review-and-land` (run the pipeline, adjudicate readings, land verdicts).
Outside the program order, for reading the Revenue Development pods' PUBLIC data (what sims and
the community use): `query-gtm-pipeline` (sales pipeline: `gtm_pipeline_by_stage`,
`pod_gtm_summary`) · `query-pod-reporting` (commitments, funding, business-review KPIs:
`pod_commitments`, `pod_funding`, `pod_review_metrics`, `pod_review_activity`).

## Hard rules

- **Never hand-edit another team's `registry/<team>.yaml`** outside a PR; CODEOWNERS
  and the static gate exist precisely to catch that.
- Every `functions[]` entry's (tier, category, sub_category) must match
  `registry/_kernel.yaml` character-for-character — `validate_draft` checks this. When that slot is
  shared by several kernel functions, also set `kernel_function` to the exact inventory name (the
  gate rejects a shared slot without it and lists the choices); it's optional when the slot is unique.
- Exactly one of `source.extract` / `transform` per http-json function. Transform SQL:
  single SELECT, single scalar, only the `raw` table (structural exfiltration guard).
- **`kind: oso-sql` reads the WAREHOUSE, not an endpoint** — one Trino SELECT over tables already
  in OSO, for metrics needing a join that `transform` cannot express (it binds one `raw` table).
  Declares `source.sql` and NOTHING fetch-shaped: no base_url/endpoint/query/params, no
  extract/transform (`manifest_from_raw` rejects each). Same guard shape, different table rule:
  single SELECT, single scalar, every table **fully qualified** and on
  `registry/_sql_allowlist.txt`. That list is the whole safety story — the provisioning
  `OSO_API_KEY` is org-scoped and CAN read `filpgf_private.*` and
  `funding_model_static.applicant_identity`, so an unguarded warehouse read could put applicant
  identity into a PUBLIC observation. Additions follow the host rule (earlier PR, base branch),
  and prefer tables whose upstream is public so an outsider can still re-derive the number.
  `scripts/live_oso_sql_smoke.py` proves both halves live. **Freshness is an ORDERING
  property**: an oso-sql metric is only as fresh as the ingestion feeding it, so the
  `fdp_raw` loaders run 23:40 UTC (after FDP's ~18:08 publish) and `observe` 05:23 UTC.
  `fdp_raw` replaced the `data_portal` ingest on 2026-10-28 when FDP PR #323 renamed its exports;
  `filecoin.data_portal.*` is FROZEN at 2026-10-25 and unscheduled, so never allowlist it.
  Until 2026-09-10 the ingest ran at 06:00 UTC -- 37 min AFTER observe -- and the reading was
  silently three days stale. Statements carry a staleness floor (`date > :now - INTERVAL '4'
  DAY`) so a broken order reads `indeterminate`, not a frozen number. History is rebuilt with
  `observations.py backfill --only warehouse`, which replays each metric's OWN statement per
  day (TARGETED_ONLY; it is not in the default rotation).
- New source hosts require a `registry/_allowlist.txt` addition, and it must land in an EARLIER PR
  than the manifest that uses it -- not the same one. `validate.yml` and `dry-run.yml` both read the
  allowlist from the BASE branch, never the PR head, so a host added in the same PR is not yet
  trusted when its metric is checked: the live dry-run reports `egress not allowed (host ... is not
  on the provisioning allowlist)` and the host cannot be proven at all. Land the host first, then
  the metric.
- Any field added to `Manifest`/`FunctionSpec` MUST be classified in
  `src/fpm/governance/fields.py::FIELD_BUCKETS` — `tests/test_governance_fields.py` fails
  otherwise. That one map is what the goalpost diff compares AND what selects functions for the
  live dry-run, so an unclassified field would silently escape both. `trivial` means a change
  provably cannot alter what is measured, how the number is read, or who is accountable; the
  default is `material`.
- Thresholds are human commitments: the report drafter deliberately omits them; drafts
  mark ours `PLACEHOLDER`. Don't invent tight thresholds without probe evidence.
- Secrets never enter the repo; live smokes read `OSO_API_KEY` from the environment.
- **The registry is PUBLIC.** Do not put quoted agreement text, DocuSign or other contract
  identifiers, or characterisations of a recipient's paperwork into `registry/`. A final award amount is
  **not a secret** -- ProPGF awards are public -- but no money figure belongs in this repo, for a
  different reason: for several grants the committee slate, the signed Exhibit B and the facts file
  each carry a DIFFERENT number, and one grant is part-denominated in FIL, so a copy here would be
  one more figure to disagree with. `registry/_grants.yaml` says this at the top; the reconciled
  figure lives in gitignored `contracts/`. What IS confidential is everything around the number:
  target ranges, a committee status like Re-scope or Unresolved, anything revealing where a
  negotiation stands. That distinction is what the retired internal dashboard got wrong (see
  `dashboards/README.md`). Where a
  bar is absent, say why with `sla.unscored_reason` (an enum) and keep the reasoning in
  `contracts/<team>.facts.yaml`, which is gitignored. `contracts/` being absent is the normal state
  for a collaborator, so nothing in tests or CI may require it.
- **An outside consumer reads `filecoin.filpgf_public.*`, NOT this repo's static models, and
  `docs/public-datasets.md` is that contract.** The mart is TWO tables, kept deliberately minimal —
  `kernel_timeseries_metrics_by_project` (every fact about a reading, including the bar that day) and
  `kernel_functions` (the inventory, incl. the 14 functions nothing measures, so coverage has an
  honest denominator) — both public-read, and it is built by UDMs in
  `insights-private/projects/filecoin/models/` and deployed with that repo's
  `scripts/deploy_models.py`; every model runs `@daily`, so a registry change reaches the mart
  within a day. This repo owns only the LANDING tables it feeds:
  `filpgf_kernel_functions` (the kernel inventory, including functions nothing measures) and
  `filpgf_kernel_metrics` (one row per SLA entry with its join keys: `kernel_id`, `grant_ref`,
  `oso_project_slug`, `team`, `state`, plus `karma_project_id` / `karma_project_slug` resolved from
  `grant_ref` via `_grants.yaml`), beside the two series below. Both are DERIVED from
  `registry/` by
  `fpm.exports` — regenerate with `scripts/exports.py write`, never hand-edit
  `data/kernel_functions.csv` or `data/kernel_metrics.csv`; `tests/test_exports.py` fails when the
  committed copies disagree with the registry. Keep agreement terms, contract identifiers and
  negotiation state out of them, and keep money out too -- not because an award is secret, but
  because these two tables are a metric inventory and a funding column would invite joins that
  judge a team's readings against what it was paid. `grant_ref` is the join key for anyone who
  wants that; Karma issues it publicly.
- **The OSO tables are the system of record for the time series (2026-12-15).** The model
  `filecoin.pgf_monitor.pgf_monitor_readings` (source copy in `oso/`, hourly, reads `registry/*.yaml`
  from main at run time) feeds the daily views `filecoin.pgf_monitor.pgf_sla_observations_daily` and
  `filecoin.pgf_monitor.pgf_sla_thresholds_daily`, which the mart reads. A backfill or a void is a row
  in the OSO corrections table `filecoin.pgf_monitor_records.corrections` (steps in `oso/README.md`), never a CSV edit. `data/observations.csv` and `data/thresholds.csv`
  stay in the repo as a FROZEN archive up to 2026-12-15: do not write them. `observe.yml` has no
  schedule and is a manual run only. The rules below describe how the archive and the old writers
  (`fpm.observations`, `fpm.thresholds`, `scripts/observations.py`) behaved; they explain the
  history, not the live path. Compliance is NOT stored: the dashboard joins observations and
  thresholds on (observed_at, team, function_id, metric) and derives
  pass/fail/unscored/indeterminate at render, so a corrected threshold fixes history instead of
  leaving it judged against a superseded bar.
  **Two grains, differing by one field:** `row_key` dedupes on (observed_at, team, function_id,
  metric, METHOD); the mart and both dashboards join on the same four WITHOUT method. So a
  `backfill:` row lands BESIDE a `nightly` one for the same day and draws a second point -- skip any
  day already recorded under any method. And a backfill is only real if it REPRODUCES THE VALUE THE
  NIGHTLY READS TODAY: `avg_days_between_releases` carried 377 recovered rows for a year that
  reached neither mart nor dashboard, because the strategy computed the gap since the previous
  release while the registry commits to a rolling average. Nothing failed; the page just showed
  30 days instead of 400. `docs/metric-history.md` records what is recoverable and what is not.
- **An age metric cannot outrun wall time, and `fpm.guards` enforces it at write time.** A
  `derive: age_*` reading that grew by more than the elapsed days (plus 1.0d — a reading carries
  a DATE but is taken at an INSTANT, so two readings one date apart can be two days apart in real
  time; 0.5 assumed both landed in the same cron slot and refused a correct off-slot reading)
  is nulled, noted and marked `indeterminate` rather than published — a fall is always fine, that
  is the clock resetting. Born from `pipeline_success_age_days`, which four times claimed FDP's
  pipeline was weeks stale while it ran nightly; the cause is upstream of this repo and was never
  root-caused. `tests/test_observations_age_invariant.py` re-checks the invariant over the whole
  committed series on every PR, because `scripts/observations.py backfill` writes via
  `fpm.observations` directly and never passes through the guard. That re-check keys its series
  on (team, function_id, metric, METHOD), so it compares backfill against backfill and nightly
  against nightly and NEVER compares a backfilled row with the nightly rows either side of it --
  check those two neighbours by hand when inserting an age row between existing days. When the guard fires it first
  writes the rows AND the `oso_run_ref` to `evidence/refused-readings/` (gitignored; uploaded as an
  `observe.yml` workflow artifact, 90d) — that run reference is the only way to ask OSO what its
  ingestion did that night, and the ingestion table is overwritten on the next run. Do NOT put
  captures under `data/`: that is the published record, this is diagnostic material.
- Nothing unattended may write a verdict, and this is now ENFORCED, not just stated:
  `fpm.land.assert_adjudicated` refuses any batch carrying `approver="dev-auto"` (what
  `fpm review --dev-auto-approve` stamps), whole and before publishing anything.
  `fpm observe` (manual `observe.yml` run; fetch + evaluate, no model);
  `scripts/run_full_review.sh` refreshes the observation/threshold series and lands NOTHING;
  adjudication stays `fpm review` with a human.
- Tests are offline-deterministic; anything live goes in `scripts/live_*_smoke.py`
  (quarantined, never imported by tests).

## Authoring gotchas (cost real debugging time — believe them)

- dlt auto-parses ISO strings to tz-aware timestamps → in transforms use the column
  directly and compare against `:now_tz` (NOT `from_iso8601_timestamp`, NOT `:now`).
- Unix-epoch integer columns pair with the naive binds (`:now` + `from_unixtime`).
- Nested JSON arrays land in unreachable child tables; nested objects flatten to
  `parent__field` columns. Never set `max_table_nesting: 0` with nested arrays.
- Trino integer division truncates — CAST to DOUBLE.
- dlt AUTO-DETECTS a paginator when the config omits one, and GitHub sends Link headers, so a
  `commits?per_page=30` fetch walks the whole history and 403s the unauthenticated 60 req/hour
  budget for every later GitHub metric. `build_ingestion_config` now always sends
  `endpoint.paginator`; never drop it. A `403 rate limit exceeded` on a metric that passes in
  isolation is this, and the real dlt error is in the run log's `extra.error`, NOT `event`
  (which only ever says "Data ingestion failed").
- An OSO run that fails at dlt's `step=load` leaves its package PENDING, and the next run on that
  dataset loads it and drops its own fetch -- reporting SUCCESS over a night-old number. The
  adapter refuses rows whose `_dlt_load_id` predates the trigger by over an hour (`stale_load`
  note, retried). Lags and ages are measured from that load time, not from when we read the rows,
  since a retry may load its first attempt's minutes-old package. To flush a dataset by hand,
  trigger runs until the raw table's load id is fresh.
- `source.auth.secret_ref` names a secret in the OSO org's **Default environment**, and the config
  sends `{"$type": "secret", "env": NAME}` -- never the value. Since 2026-12 OSO REFUSES an inline
  value on create ("Inline secret markers are not accepted when creating"); found 2026-12-14 when
  rotating the Beryx token. OSO resolves the name at run time and refuses an attach whose name is
  missing ("Secret not found: NAME"), so no host that provisions (laptop, nightly runner, PR
  gate) needs the plaintext. The environment holds `GH_API_TOKEN` and `BERYX_API_TOKEN`; a new
  `secret_ref` needs `addSecret` there first. The repo still holds only the name.
- **Rotating a token = `updateSecretValue` on that environment secret. Nothing else.** The
  exception is a dataset attached BEFORE 2026-12: it holds its token as a lifted value
  (`{"name": "client.auth.token", "$type": "secret"}`), which the environment secret does not
  reach, and its config shape looks identical, so it 401s silently. `fpm observe <team>
  --reprovision` rebuilds it onto the reference. On 2026-12-14 the seven GitHub-authed datasets
  outside zondax were still on the old marker. The Beryx token is a JWT that expires about every
  two months (current one 2027-02-12).
- A REST ingestion config could NOT reference an OSO environment secret until 2026-12 — tested
  and rejected in four syntaxes (`{$type:secret,name}`, `secretName`, `{{ secrets.X }}`,
  `{$secret}`); `{"$type":"secret","env":NAME}` is the one that now works (above). The **Python
  UDM** route (`context.secret("NAME")` with
  `secrets=[...] + environment_name=...`) also works, verified live: core_limit 5000. That path is the
  documented ESCAPE HATCH, deliberately not adopted — arbitrary Python discards the structural
  exfiltration guard (single SELECT, single scalar, one bound `raw` table) that makes accepting
  community-PR sources safe, and UDM code deploys over the API, outside CODEOWNERS and the
  static gate. If it is ever adopted, the UDM source must live in this repo and deploy from CI,
  or `registry/<team>.yaml` stops being the complete answer to how a metric is computed.
  **Adopted ONCE, on those terms (2026-09-23), for ProbeLab's miner-power chart**, which exists
  only as JSON embedded in an htmx HTML fragment (`api.probelab.io` wants an X-API-Key). The UDM
  (`udms/probelab/miner_power_by_agent.py`) only PARSES: it lands the chart's rows unchanged in
  the public table `filecoin.probelab.miner_power_by_agent`, and the metric itself is allowlisted
  `oso-sql` over that table, so the arithmetic still lives in `registry/`.
  `.github/workflows/deploy-udms.yml` deploys `udms/**` on merge to main via
  `scripts/deploy_udms.py`; never edit the model on the platform, the next deploy overwrites it.
  A second UDM needs the same shape (parse-only, public upstream, public table) or a new decision.
  The readings models (2026-12-15) are NOT here: they live in OSO, with a copy in `oso/`. Release
  them on the platform only, forwards-only, with new columns at the end. A plain release recomputes
  the model and drops every past reading, so `deploy_udms.py` must never deploy them.
- `fpm review` team name = `registry/<name>.yaml` filename stem.
- Trino timestamp literals: `'YYYY-MM-DD HH:MM:SS'` (space, no T, no offset).
- A manifest may omit `sla.threshold` entirely — that is "measured, not scored", and it is the
  honest state for a team whose agreement is missing or whose §3 states no number. Do NOT invent a
  number to fill the slot. A number marked "(to confirm)" in an EXECUTED §3 does count as agreed
  (decided 2026-09-28, OSO-5398): the recipient signed the document carrying it. Set `sla.threshold.source` to `signed-appendix` only
  when you have read it in the signed appendix; it defaults to `provisional` and the dashboard
  labels provisional bars as such.

## Layout

`src/fpm/` pipeline (manifest, provision, adapters, evaluate, observe, observations, thresholds,
detectors, synthesize, pipeline, store, land, report/, governance/, transform/, kernel, drafts) ·
`tests/` mirrors it · `registry/` the trust anchor · `udms/` the Python UDMs CI deploys (see above) · `fixtures/` offline responses ·
`dashboards/` (marimo, `uv sync --extra dashboards`): **ONE notebook**,
`propgf-kernel-public.py` — the local marimo view of the public dashboard, built
ONLY on the two `filecoin.filpgf_public.*` mart tables. The PUBLIC surface is the OSO static page
`propgf-kernel-health-live` (`https://www.artio.so/filecoin/pages/propgf-kernel-health-live`), rebuilt by its dataset schedule (09:55, 11:55, 13:55 UTC, after
the mart DAG reaches `filpgf_public` at 08:30). Its render model source lives in OSO (model
`propgf_kernel_health_live`, dataset `propgf_kernel_health_live_page`, a Python UDM linked by a
STATIC_PAGE action); a copy is `oso/propgf_kernel_health_live.py`. The marimo notebook is no longer
published and is kept for local use and `tests/test_outage_policy.py`. The notebook publish workflow
and freshness check were removed on 2026-12-16. The old addresses `/filecoin/propgf-kernel-health-live`
and `.../view` 307 to the page.
The web app moved from `www.oso.xyz` to `www.artio.so` on 2026-10-19 (the old host 301s);
`api.oso.xyz` and `mcp.oso.xyz` did NOT move, so leave those URLs alone.
The internal view
(`propgf-kernel-health.py`) and the design reference (`propgf-kernel-mockup_v2.py`) were RETIRED on
2026-09-14, both here and on the platform: the internal one had been published with
`funding_model_static.*` values rendered into an anonymously-readable page. Anything reading
private models must not be published · 
`docs/` guides (`public-datasets.md` is the consumer-facing contract; the grant-commitments
appendix + per-plan design docs are gitignored, local only).

# filecoin-pgf-monitor — agent guide

Monitoring system for Filecoin ProPGF kernel funding. Teams commit (function, SLA,
source) manifests under `registry/`. This repo is the GOVERNANCE layer: it decides what is measured
and against which bar. Collection, history, the public page and their
model code live on Artio. A human reviews and lands verdicts from here. Full picture: `README.md`. Role-specific playbooks:
`docs/guide-projects.md` (teams) and `docs/guide-reviewers.md` (committee).

## Commands

```bash
uv sync                                   # install (Python 3.11+, uv only — never pip)
uv run pytest -q                          # full offline suite; MUST be green before any commit
uv run python scripts/validate_draft.py --all          # drafts: schema+kernel+SQL+allowlist
uv run python -m scripts.validate_pr registry/<team>.yaml   # the PR gate, locally
uv run python scripts/promote_draft.py registry/drafts/<team>.yaml --add-allowlist
uv run fpm review <team> [--store DIR] [--dev-auto-approve] [--live --live-oso] [--as-of DATE]  # judges the PUBLISHED reading; fetches nothing
uv run python -m scripts.dry_run_pr registry/<team>.yaml [--base OLD]   # run the Artio template here, live, writing nothing
uv run fpm report <team> --link URL [--intent "..."] [--out FILE]   # draft an entry from a URL
uv run fpm land --store DIR --oso-org UUID [--public-name N --private-name N]
uv run fpm contract <team> [--facts FILE] [--out FILE]   # render a grant contract from manifest + contracts/<team>.facts.yaml
uv run python -m scripts.corrections {void,backfill,withdraw,set} ...    # prints the row; --yes appends it to Artio
uv run python -m scripts.exports write                  # regenerate data/kernel_{functions,metrics}.csv from registry/
uv run python -m scripts.deploy_udms --oso-org UUID --dry-run   # what a deploy would change; CI does the real one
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
  **Freshness is an ORDERING property**: an oso-sql metric is only as fresh as the ingestion
  feeding it, so the `fdp_raw` loaders run 23:40 UTC (after FDP's ~18:08 publish) and the published
  reading is the 05:23 UTC one.
  `fdp_raw` replaced the `data_portal` ingest on 2026-10-28 when FDP PR #323 renamed its exports;
  `filecoin.data_portal.*` is FROZEN at 2026-10-25 and unscheduled, so never allowlist it.
  Statements carry a staleness floor (`date > :now - INTERVAL '4'
  DAY`) so a broken order reads `indeterminate`, not a frozen number.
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
  within a day. This repo derives two structural CSVs that Artio reads from main every hour:
  `data/kernel_functions.csv` (the kernel inventory, including functions nothing measures) and
  `data/kernel_metrics.csv` (one row per SLA entry with its join keys: `kernel_id`, `grant_ref`,
  `oso_project_slug`, `team`, `state`, plus `karma_project_id` / `karma_project_slug` resolved from
  `grant_ref` via `_grants.yaml`). Both are DERIVED from
  `registry/` by
  `fpm.exports` — regenerate with `scripts/exports.py write`, never hand-edit
  `data/kernel_functions.csv` or `data/kernel_metrics.csv`; `tests/test_exports.py` fails when the
  committed copies disagree with the registry. Keep agreement terms, contract identifiers and
  negotiation state out of them, and keep money out too -- not because an award is secret, but
  because these two tables are a metric inventory and a funding column would invite joins that
  judge a team's readings against what it was paid. `grant_ref` is the join key for anyone who
  wants that; Karma issues it publicly.
- **The hourly and daily models live in the Artio dataset `filecoin.pgf_monitor` and are edited
  there.** This repo holds the registry, not their code. The hourly models run on cron `0 * * * *`,
  one `pgf_m__<team>__<function_id>` model per registry function, and read `registry/` from main every
  hour, so a changed query or threshold needs nothing else. A NEW function, a new host or a new secret
  needs its Artio model created or updated by the Artio maintainers before it is measured. Rules for
  them:
  - Hourly rows CANNOT be refetched. Release a change to an incremental model `forwardsOnly`, add new
    columns last, and never delete a `pgf_m__*` model or `pgf_monitor_readings` (it holds the rows
    before 2026-12-15 17:00 UTC), even for a retired metric.
  - A new per-function model must also be added to `pgf_monitor_readings_all`, which the daily series
    is built from. Keep every retired model in that union.
  - Model names: lower case, each character outside `a-z0-9` becomes `_`. A name over 63 characters is
    cut to 56 and gets `_` plus the first 6 hex characters of sha256(`<team>/<function_id>`). Renaming a
    `team` or `function_id` starts a new table and orphans the history.
  - `pgf_monitor_readings` is the template the per-function models are copies of, and the PR dry run
    executes its released code. Change it together with them.
- **The published reading is the good hourly one nearest 05:23 UTC, method `oso-hourly`, and that is
  what an SLA is scored on** (Carl, 2026-12-21, until the signed wording is checked against a whole-day
  basis). Compliance is NOT stored: it is derived at render from the reading and
  that day's bar, so a corrected threshold fixes history.
- **Correct the record by appending, with `scripts/corrections.py`.** `void` nulls a WRONG reading;
  `backfill` fills a MISSING day and is ignored where a value exists; `withdraw`/`set` change the bar
  over a date range. A backfill is only real if it REPRODUCES THE VALUE THE DAILY READING TAKES TODAY
  (`docs/metric-history.md`). `data/observations.csv` and `data/thresholds.csv` are a FROZEN archive to
  2026-12-15: never edit them, and never quote them as current.
- **An age metric cannot outrun wall time.** The daily model nulls a `derive: age_*` reading that grew by
  more than the elapsed days plus 1.0 (a fall is fine, that is the clock resetting). It still judges a
  backfilled row, so check both neighbors before writing one.
- Nothing unattended may write a verdict, and this is ENFORCED: `fpm.land.assert_adjudicated` refuses
  any batch carrying `approver="dev-auto"` (what `fpm review --dev-auto-approve` stamps), whole and
  before publishing anything.
- Tests are offline-deterministic; anything live goes in `scripts/live_*_smoke.py`
  (quarantined, never imported by tests).

## Authoring gotchas (cost real debugging time — believe them)

- In a transform, `raw` columns arrive already typed: an ISO timestamp is tz-aware, so compare it
  against `:now_tz` (NOT `from_iso8601_timestamp`, NOT `:now`).
- Unix-epoch integer columns pair with the naive binds (`:now` + `from_unixtime`).
- Nested objects flatten to `parent__field` columns; nested arrays are not reachable from `raw`.
- Trino integer division truncates — CAST to DOUBLE.
- `source.auth.secret_ref` names a secret in the OSO org's **Default environment**; the function's Artio model
  declares that name and reads it at run time. The environment holds `GH_API_TOKEN` and
  `BERYX_API_TOKEN`; a new `secret_ref` needs `addSecret` there first AND the Artio
  maintainers to declare it in the model and in `pgf_monitor_readings`, or both refuse it. The repo holds only the name.
- **Rotating a token = `updateSecretValue` on that environment secret**, plus the GitHub Actions secret
  of the same name, which the PR dry run uses. The Beryx token is a JWT that expires about every two
  months (current one 2027-02-12).
- **Python on the platform stays structurally guarded.** The hourly models only fetch the declared host,
  bind one `raw` table and run one SELECT; the arithmetic lives in `registry/`, so
  `registry/<team>.yaml` remains the complete answer to how a metric is computed. Arbitrary per-metric
  Python would discard that guard. The one exception PARSES only: `udms/probelab/miner_power_by_agent.py`
  lands ProbeLab's chart (JSON embedded in an htmx fragment) unchanged in a public table, and the
  metric is allowlisted `oso-sql` over it. A second needs the same shape (parse-only, public upstream,
  public table) or a new decision.
- **Applying `dry-run-ok` sends the declared secret to the declared host** from the CI runner. Several
  allowlisted hosts are run by funded teams, so check that a PR has not paired a token with the wrong one.
- `fpm review` team name = `registry/<name>.yaml` filename stem.
- Trino timestamp literals: `'YYYY-MM-DD HH:MM:SS'` (space, no T, no offset).
- A manifest may omit `sla.threshold` entirely — that is "measured, not scored", and it is the
  honest state for a team whose agreement is missing or whose §3 states no number. Do NOT invent a
  number to fill the slot. A number marked "(to confirm)" in an EXECUTED §3 does count as agreed
  (decided 2026-09-28, OSO-5398): the recipient signed the document carrying it. Set `sla.threshold.source` to `signed-appendix` only
  when you have read it in the signed appendix; it defaults to `provisional` and the dashboard
  labels provisional bars as such.

## Layout

`src/fpm/` review and governance (manifest, adapters, measure, evaluate, detectors, synthesize, pipeline,
store, land, report/, governance/, transform/, kernel, drafts, exports) ·
`tests/` mirrors it · `registry/` the trust anchor · `udms/` the ProbeLab model CI deploys · `fixtures/` offline responses ·
`dashboards/propgf-kernel-public.py`: the notebook the public page was built from. **Editing it changes
nothing live**: since 2026-12-15 the page is rendered on Artio by `propgf_kernel_health_live`, which is
edited in Artio. The public URL needs the `/view` suffix
(`https://www.artio.so/filecoin/propgf-kernel-health-live/view`); the bare path 307s to `/login`.
The web app moved from `www.oso.xyz` to `www.artio.so` on 2026-10-19 (the old host 301s);
`api.oso.xyz` and `mcp.oso.xyz` did NOT move, so leave those URLs alone.
Anything reading private models must not be published: a retired internal view once rendered
`funding_model_static.*` values into an anonymously-readable page.

`docs/` guides (`public-datasets.md` is the consumer-facing contract; the grant-commitments
appendix + per-plan design docs are gitignored, local only).

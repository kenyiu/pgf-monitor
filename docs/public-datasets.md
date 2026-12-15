# The public datasets

**Read the mart, not the landing tables.** Everything a consumer needs is in
`filecoin.filpgf_public.*` — the same UDM mart the rest of the Filecoin warehouse publishes
through, granted public read and queryable through the OSO API with any API key. Its SQL lives in
`insights-private/projects/filecoin/models/`; this repo publishes the raw tables it is built from.

The same schema also publishes the Revenue Development pods' data, which is not part of this
repo's kernel contract. `.claude/skills/query-gtm-pipeline/SKILL.md` covers the sales pipeline
(`gtm_pipeline_by_stage`, `pod_gtm_summary`), and `.claude/skills/query-pod-reporting/SKILL.md`
covers commitments, funding and business-review KPIs (`pod_commitments`, `pod_funding`,
`pod_review_metrics`, `pod_review_activity`).

**Two tables, on purpose.**

| table | one row per | size |
|---|---|---|
| `filecoin.filpgf_public.kernel_timeseries_metrics_by_project` | reading: day × team × function × metric | ~40 rows **per day**; 875 rows **cumulative** across all history as of 2026-08-25 |
| `filecoin.filpgf_public.kernel_functions` | kernel function in the inventory | 31, of which 17 have a reporter |

Those two numbers measure different things and must never be compared with each other. The
per-day count is the health signal — if it stops matching the number of live commitments, something
upstream has stalled. The cumulative total keeps rising even during a stall (early history is
sparse: 875 rows spread over 378 distinct `sample_date`s), so it can never detect one.

**Reference implementation.** [`propgf-kernel-health-live`](https://www.artio.so/filecoin/pages/propgf-kernel-health-live)
is a working consumer of exactly these two tables and nothing else. It is an OSO static page,
rebuilt at 09:55, 11:55 and 13:55 UTC by its render model (source in this repo at
`oso/propgf_kernel_health_live.py`). The marimo notebook `dashboards/propgf-kernel-public.py`
is the local equivalent and queries live, so any OSO API key reproduces every number on it. Read it as the worked example of this contract. Note that the
the internal committee view that read private models was retired on 2026-09-14;
it is not a consumer of this contract.

Every fact about a reading rides on the reading — what it is evidence for, who is paid for it, and
**the bar as it stood that day** — so thresholds and the metric registry need no tables of their
own. `kernel_functions` stays because the 14 kernel functions nothing measures yet have no readings
to ride on, and a coverage number computed without them always reads 100%.

Neither a threshold nor a verdict can be *derived* from a reading: a bar is a promise and a verdict
is a human judgment. The bar is joined in upstream, so it arrives on the row. Adjudicated verdicts
are not in the mart at all — they live in `filecoin.filpgf_sla_verdicts.filpgf_sla_verdicts`.

The mart's inputs live in the filecoin OSO org, dataset `pgf_monitor` (since 2026-12-15):
`pgf_sla_observations_daily`, `pgf_sla_thresholds_daily`, `pgf_kernel_functions` and
`pgf_kernel_metrics`, each `filecoin.pgf_monitor.<name>`. They are unjoined and keyed only on
`(team, function_id, metric)`. Query them only if you are rebuilding the mart. The old landing
names (`filecoin.filpgf_sla_observations.filpgf_sla_observations` and the other three) still answer:
each is now a model that reads the table above.

## The join

Everything hangs off `(team, function_id, metric)`. That triple is the identity of a monitored
commitment, and it is stable — `team` is the registry filename stem, `function_id` is chosen by the
team, and neither is renamed in place (renaming one orphans its history, so we don't). In the mart the join is
already done, bar included — you need the triple only to attach verdicts, or to line rows up
against the landing tables.

```sql
SELECT grant_ref, team, project_display_name, kernel_function, tier,
       metric_name, sample_date, amount
FROM filecoin.filpgf_public.kernel_timeseries_metrics_by_project
WHERE grant_ref = 'APP-P706QNLF-NLQPG5'
ORDER BY metric_name, sample_date
```

`sample_date` is a real DATE in the mart (`WHERE sample_date = DATE '2026-08-19'`). In the raw
landing tables `observed_at` is a **varchar** `YYYY-MM-DD` instead — compare it to `'2026-08-19'`,
and `CAST(observed_at AS DATE)` if you need date arithmetic.

### One documented exception to the triple

`data/observations.csv` carries **1,269 rows, across 24 triples, that `data/kernel_metrics.csv`
does not declare** — all dated on or before **2026-08-24**, when the registry was reconciled.
They are readings written under a metric name the function never carried: a per-interval
`days_between_releases` where the SLA states a trailing average, an explorer's
`daily_indexed_transactions` standing in as evidence the service ran that day, and a handful of
readings for commitments since renamed or retired.

**Nothing public is wrong because of them.** The mart's join is an inner join on the full triple
plus `state = 'adopted'`, so every one of these rows is dropped before it reaches
`kernel_timeseries_metrics_by_project`. A consumer joining on the documented contract sees exactly
what the contract promises.

They are left in place rather than deleted — git history is the audit trail here, and voiding a
measurement because its name was wrong would be the one edit this table does not allow. **None of
them is declared either.** Declaring a metric puts it in `kernel_metrics`, the public inventory of
commitments, and none of these is a commitment. The decision, class by class:

| Class | Triples | Rows | What they are | Disposition |
|---|---|---|---|---|
| Superseded statistic | 5 (`days_between_releases`, `days_between_stable_releases`) | 65 | per-interval gaps where the SLA states a trailing average | **superseded.** The declared `avg_days_between_*` series now carries a backfilled value on almost every one of these days; read that instead |
| Different statistic | 2 (`*_daily_max_gap`) | 45 | the largest snapshot age ChainSafe's archive reached each day, beside the committed point-in-time age | **kept as history.** Only 6 of their days overlap the declared series, so they hold history nothing else does |
| Proxy measurement | 3 (`daily_indexed_transactions` ×2, `incidents_in_month`) | 768 | evidence a service ran that day, not the committed metric recovered | **kept as history, never declared.** Useful context about Blockscout and the status page before nightly collection began, but not a reading of any commitment |
| Retired commitment | 1 (`secured-finance/usdfc-collateral-tvl-floor`) | 378 | a year of DefiLlama TVL for a commitment Secured Finance no longer carries | **kept as history** for a commitment that no longer exists |
| Exploratory residue | 13 | 13 | single `live-review` readings from 2026-07-15, for functions since renamed or dropped | **kept as history** |

The set is closed: 24 triples, 1,269 rows, the last dated 2026-08-24.

**Nothing new can join them.** `fpm.observations.append_observations` refuses a triple the
registry does not declare, and `tests/test_observations_declared.py` fails on any undeclared
reading dated after 2026-08-24 — which catches the backfill path too, since that one writes
through `merge` and never sees the guard.

## What each column is for

On every row of `kernel_timeseries_metrics_by_project`:

- **`grant_ref`** — the Karma application id (`APP-…`) of the grant that PAYS for this metric. This
  is the key to use when rendering against a grant, and it is not the same thing as the team: one
  recipient can hold two grants, and `team` cannot tell them apart. **`grant_ref IS NOT NULL` is
  the filter for "funded projects"** — it currently yields 14 grants, one per funded project.
  Empty on the one entry no grant pays for (a cross-check we run at our own expense); see
  the Filfox note under `oso_project_slug` below.
- **`oso_project_slug`** — the OSO project slug of the party receiving payment. Carried as a plain
  column, deliberately **not** as a foreign key into `filpgf_public.projects`: a handful of these
  projects are not in that table, and an inner join would silently drop them rather than showing an
  uncovered project.

  One row names a provider nobody pays: the `mainnet-block-explorer` freshness check measured from
  **Filfox**, slug `filfox`. That is a SECOND provider of the `mainnet-explorer` kernel function
  alongside Blockscout's own — two independent implementations of one Essential function, which is
  what the tier posture asks for — and not a Blockscout commitment. Both the FilOz and Plumbline
  Appendix 1 §4 tables record Filfox as "third party, ProPGF funded? N", so it carries **no
  `grant_ref`**. Funding is `grant_ref`; this column is only who serves the function.

  Until 2026-09-22 this row read `unfunded`, a sentinel that is not a real OSO project. That left a
  null `project_display_name`, so a consumer labelling from it fell back to the team string and
  rendered the row as "blockscout" — reading as though Blockscout held no grant. **Label a row from
  `funded_project_name`, falling back to `project_display_name`; never from `team`.**

  It sits in the Blockscout team file because `team` is our registry filename stem — where a
  commitment is tracked, and the key its 40 readings since 2026-07-15 are stored under — NOT a
  funding attribution. `oso_project_slug` is the attribution.

  So a count of distinct `oso_project_slug` is 15 while the funded-project count is 14. Filter on
  **`grant_ref IS NOT NULL`** rather than on any slug value: that is the only reliable funding
  filter, and a future third-party cross-check will be null too.
- **`karma_project_id`** / **`karma_project_slug`** — the Karma project the grant is attached to,
  resolved from `grant_ref`. The **id** (`0x…`) is the stable key and the one to join on; the
  **slug** is human-readable but MUTABLE — Karma derives it from the application title, so it
  changes on a rename and collisions take a numeric suffix (`filponto-1`). Both are null on the
  `unfunded` cross-check. Note the Karma project is not the same entity as `oso_project_slug`: it
  is the applicant's project on Karma (e.g. grant `APP-HDYJESMD-2WLL00` pays OSO slug `filozone`
  but its Karma project is `curio`), so this is the key for reconciling against Karma, not for
  funding attribution.
- **`funded_project_name`** — the recipient name a reader recognises, resolved from `grant_ref`
  via `registry/_grants.yaml`. Use this to LABEL a row. Do NOT label from `oso_project_slug`: it is
  a different identity and sometimes a stale one. Plumbline's OSO project is `reiers-filecoin`, so
  labelling from the slug rendered the recipient as "Reiers"; ChainSafe's is
  `filecoin-community-services-chainsafe` while the live Karma application is
  `filecoin-infrastructure-services` (the community-services slug 404s on Karma). Null on the
  `unfunded` cross-check, which is the one row with no recipient to name.
- **`kernel_id`** — the one kernel function this metric evidences. `non-kernel` means the metric is
  real but evidences nothing the inventory names; it is published as itself so it can't be mistaken
  for a missing value.
- **`project_display_name`** — the payee's display name where OSSD has one, null otherwise. Render
  this rather than `team`; `team` is our filename stem, not what anyone calls themselves.
- **`method`** — how that day's reading was taken: `nightly` (the unattended run), `live-review`
  (taken during a review), `backfill:<host>` where the source's own history was reconstructed
  after the fact, or `backfill:oso-warehouse` — the one value that is not a host — where the
  metric reads a dated table already in the OSO warehouse and its history was rebuilt by
  replaying the metric's own statement once per past day. A day can carry more than one row for one commitment when a backfill lands beside
  a nightly reading; they are different observations of the same day, not duplicates.

  **Three dates were OUR outage, not any source's: 2026-08-22, 2026-08-23 and 2026-09-18.**
  Exclude all three from any coverage or availability denominator you compute — charging a team
  for them measures us, not them. Our own public dashboard drops them outright.

  - **2026-08-22 / 2026-08-23** — OSO migrated the payload type of its run-request mutations and
    every fetch raised a bare 400, so 38 of 38 commitments recorded a null on both nights. Two
    metric-days were later recovered under `backfill:api.github.com` and
    `backfill:api.geckoterminal.com`.
  - **2026-09-18** — an OSO-side stall drove every ingestion poll to its ceiling; our nightly job
    reached its own 60-minute cap four manifests in and was cancelled, so none of the 41
    commitments recorded a value. OSO recovered unaided (the 19th read 41 of 41 normally). Six
    metric-days were recovered under `backfill:` methods; the other 35 are point-in-time.

  **A recovered day is still an excluded day.** Where a `backfill:` row exists for one of these
  dates the value is real and you may use it; what you should not do is count the *absence* of a
  value on those dates against a team, because the absence is ours. The rest are point-in-time and
  gone for good — `docs/metric-history.md` says which are which and why.

  This list is maintained by hand and is the whole mechanism: **these tables carry no error
  column**, so there is nothing in the data itself that distinguishes a night our platform failed
  from a night a source went dark. If you are computing availability from these tables, hard-code
  these three dates as exclusions.
- **`threshold_source`** — `signed-appendix` when the bar was read out of a signed appendix,
  `provisional` otherwise. Every row is `provisional` today, and every `threshold_op` is null.
- **`time_interval`** — always `daily`, for shape-compatibility with the sibling
  `timeseries_metrics_by_project`.

**Adopted only, and six columns are NOT here.** The mart is built through
`filecoin.metrics.metrics_filpgf_sla`, which joins `state = 'adopted'` — a draft is not a
commitment, so drafts never reach these tables at all. Their existence is visible only as
`kernel_functions.draft_metrics`. That also means **`state`, `origin`, `source_host`, `is_fixture`,
`kernel_id_resolves` and `repos` are not columns of this table**: they belong to
`filecoin.entities.registry_kernel_metrics`, one layer below, which is internal to the Filecoin org
and not public-read. An earlier version of this page listed them here and told you to filter on
`state`, which was doubly wrong — the column does not exist, and the filtering is already done. If
you need any of them, ask; do not write a query against them.

`kernel_functions` carries the inventory **including functions nothing measures yet**, with the
counts already computed. That is the point: coverage against only the covered functions always
reads 100%.

```sql
SELECT tier, kernel_function, adopted_metrics, adopted_teams
FROM filecoin.filpgf_public.kernel_functions
WHERE is_in_scope          -- irreplaceable + essential, the tiers ProPGF funds
ORDER BY adopted_metrics, kernel_function
```

## When a metric's definition changes

A metric keeps its name when we change how it is computed, so its series continues across the
change. Readings from before the change are left as they were: they were correct measurements
under the definition in force that day, and the same rule that stops us voiding a reading for a
bad name stops us rewriting one for a changed formula. When you see a step in a series, check here
before reading it as a change in the service.

| Metric | From | Before | After | Why |
|---|---|---|---|---|
| `oif-ipni` / `ipni_error_free_ratio` | 2026-11-11 | share of **every listed** provider with no `LastError` | share of providers that **advertised in the past 14 days** with no `LastError` | On 2026-11-03 the indexer re-checked its whole roster and recorded an error against 51 of 163 providers. All of those failures were on the provider's side: endpoints that time out, expired certificates, dead DNS. Most of those providers had been dormant for months. The old ratio fell from 0.966 to 0.664 overnight while every provider active in the past week stayed error-free. IPNI is pruning those dormant providers, and expects that to take a few weeks. Under the new definition the 2026-11-10 value is 0.968, so expect the series to step up from about 0.68. |
| `oif-ipni` / `ipni_error_free_ratio` | 2026-11-16 | share of providers that **advertised in the past 14 days** with no `LastError` | share of **every listed** provider with no `LastError`, the original definition | This reverts the interim definition above. IPNI's pruning landed on 2026-11-14 and took the roster from 166 providers to 114. On 2026-11-15, 6 of 113 providers carried an error, all dormant for 19 days or more, so the all-providers ratio was 0.947. The definition IPNI signed now passes on its own, so the workaround is no longer needed. The 14-day readings were 0.968 to 1.000, so expect the series to step down to about 0.95. |

## Compliance is not a column, on purpose

No table stores pass/fail. The bar rides on each reading **as it stood on that day**, and the
outcome is derived at render time from the two columns. That way correcting a threshold fixes
history — the mart rebuilds nightly against the corrected series — instead of leaving old rows
judged against a number nobody agreed to.

**As of 2026-08-20 nothing is scored at all.** Every bar has been withdrawn, in the registry and
across the whole history, because the agreements carrying them are not executed — a number in a
draft appendix is not yet a promise. So `threshold_op` is null on every row, every reading derives
as `unscored`, and the derivation below currently tells you only that. The numbers are not lost; they sit
in the maintainer-local facts files and come back, unchanged, when contracts are countersigned. The
derivation stays documented because it is what the table is for.

If you need the outcome, derive it with the same rule the dashboard uses:

```sql
CASE
  WHEN amount       IS NULL THEN 'indeterminate'  -- no defensible number that day
  WHEN threshold_op IS NULL THEN 'unscored'       -- measured, but no agreed bar
  WHEN threshold_op = '>=' THEN IF(amount >= threshold_value, 'pass', 'fail')
  WHEN threshold_op = '<=' THEN IF(amount <= threshold_value, 'pass', 'fail')
  WHEN threshold_op = '>'  THEN IF(amount >  threshold_value, 'pass', 'fail')
  WHEN threshold_op = '<'  THEN IF(amount <  threshold_value, 'pass', 'fail')
  WHEN threshold_op = '==' THEN IF(amount =  threshold_value, 'pass', 'fail')
  ELSE 'unscored'
END AS sla_outcome
```

No join needed: `threshold_op` and `threshold_value` are columns on the same row as `amount`, and
`threshold_source` says whether the number came from a signed appendix or is provisional.

`indeterminate` and `unscored` are different failures and must not be collapsed: the first is ours
(we could not get a defensible number that day), the second is the absence of an agreed bar. Neither
is a breach, and neither should render as one.

## Regenerating

This repo owns the landing tables:

```bash
uv run python -m scripts.exports write                       # CSVs from registry/
uv run python -m scripts.exports upload --oso-org <uuid>     # regenerate, then republish both
```

`data/kernel_functions.csv` and `data/kernel_metrics.csv` are derived — never hand-edit them.
`tests/test_exports.py` fails when the committed copies disagree with `registry/`, so a manifest
change that forgets to regenerate cannot merge.

The mart on top is `insights-private/projects/filecoin/models/` — four `staging__filpgf__*`
models, two `registry_kernel_*` entities, `metrics_filpgf_sla`, and the two `filpgf_public`
marts. Deploy with that repo's `scripts/deploy_models.py`, layer by layer in DAG order. Every
model runs `@daily` on its own, so a registry change reaches the mart within a day of the nightly
republish without anyone doing anything.

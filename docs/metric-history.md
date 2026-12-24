# Where each metric's history comes from

> **Since 2026-12-15 metrics are polled hourly on Artio**, and the published daily reading is the good
> one nearest 05:23 UTC. "The nightly" below means that daily reading. `data/observations.csv` is a
> frozen archive to that date. The recovery strategies this document names lived in
> `scripts/observations.py`, which was removed with the nightly; read them at commit `84f6a8f`. A
> recovered value is now written with `scripts/corrections.py backfill`.

Two kinds of metric run through this system, and the difference matters more than it sounds.

Some read a **dated list** at the source: releases, commits, snapshot listings, resolved incidents.
Ask GitHub next year what `ChainSafe/forest` released in August 2026 and it can still tell you.
Others read a **live gauge**: is this RPC endpoint up, how far behind is the chain head, what is the
pool price right now. Ask that source tomorrow what its value was yesterday and it has no idea — it
never recorded one.

Which kind a metric is decides three things a funded team and an outside reader both care about:

- **whether a missed day can be recovered.** [`docs/public-datasets.md`](public-datasets.md) notes
  that two metric-days from our 2026-08-22/23 outage were recovered while "the rest are
  point-in-time and gone for good." This document is the detail behind that sentence.
- **whether a proposed threshold can be checked against history** before anyone commits to it.
- **how much weight one daily sample carries.** A release cadence computed over a release list is
  exact. A head-lag reading from a single 05:30 UTC probe describes one moment of one day.

None of this is a judgement about a team or its infrastructure. It is a property of the endpoint a
metric happens to read, and it is sometimes fixable by reading a different one — see
[Metrics that could gain history](#metrics-that-could-gain-history).

**One caution on reading the tables below.** `team` here is the manifest filename stem, which is
not always the operator of the source being read. `blockscout/mainnet-block-explorer`, for
instance, reads Filfox. `docs/public-datasets.md` makes the same point about `team` versus
`project_display_name`.

---

## The test

A source can answer for a past date if **the same question asked later returns the same answer.**
Three properties:

1. **Each item carries its own timestamp** — `published_at`, `committed_at`, `resolved_at`, a dated
   filename.
2. **Each item has a stable ID** — a commit SHA, release tag, incident id, snapshot filename. This
   is what lets a re-fetch merge with what we already hold instead of duplicating it.
3. **The list reaches back far enough to cover the date you are asking about.**

The third property is a practical limit rather than a principle, and it bites. Our live snapshot
fetch asks for `limit=20`; the backfill script asks the same endpoint for `limit=250`. GitHub lists
are bounded by `per_page` and this pipeline deliberately does not paginate for depth. So "the source
keeps a list" means the source keeps a **window**, and the window's depth is a property of the
endpoint, not a guarantee. Nor are dated items always immutable — a GitHub release can be edited or
deleted after publication.

Live gauges fail the first two properties outright: no items, no IDs, and a single value that
changes every few seconds.

## The split today

Across the 60 SLA entries in `registry/` as of 2026-09-11 (41 adopted and running, 19 in draft):

| Status of past dates | Metrics |
|---|---|
| **Recomputable from the source, and the history actually JOINS the commitment** | 17 |
| Dated items, but no historical query established | 2 |
| Provider publishes *related* history under a different measurement | 3 |
| No historical evidence found anywhere | 36 |
| No live measurement configured yet (fixture placeholder) | 2 |

Those five rows partition the 60. Counted 2026-09-11 by asking, for each registry entry, whether
`data/observations.csv` holds a `backfill:` row under that entry's own
`(team, function_id, metric)` — which is the only definition that means anything, because it is the
one the mart joins on.

**Separately, and NOT part of that partition: 11 recovered series join no commitment at all.** They
carry metric names no registry entry uses, so they are invisible downstream. See the warning below;
do not count them as coverage.

Sorted by the shape of the endpoint the metric currently reads:

| Endpoint shape | Metrics | Past dates available? |
|---|---|---|
| **Running total in a subgraph** — one cumulative number, no time dimension | 1 | yes, in FULL: the events behind the total are dated, so it is rebuildable by replaying them |
| **Dated list** — timestamped items with stable IDs | 21 | 19 yes, within the source's window; the 2 Filfox rows have no historical query |
| State snapshot — current roster, price, power | 13 | 1 yes (pool volume, from OHLCV candles); 12 no |
| Health probe — "am I up right now" | 11 | 1 yes (drand status, from the incidents endpoint); 10 no |
| RPC pointer — chain head, `eth_call` at `latest` | 10 | no |
| Search count — a `total_count` over a changing set | 2 | no |
| Fixture placeholder — nothing measured yet | 2 | n/a |

Both tables total 60 because both partition the same registry, but they cut it differently: the
first by whether a past is recoverable, the second by the shape of the endpoint each metric reads.
The cuts disagree in interesting places, and those are the rows worth reading twice. Two Filfox
entries are dated lists we cannot query historically. Two gauge-shaped metrics turn out to be
recoverable from a second endpoint. And the single running-total row is recoverable only from a
different entity of the same source — the shape of the endpoint does not decide it there.

### A backfill only counts if it reproduces the live number

The hardest lesson in this file, learned 2026-09-11 and worth reading before writing any new
recovery.

`avg_days_between_releases` looked un-backfillable for a year, and it was not. 377 rows of history
existed the whole time under the name `days_between_releases`, reaching neither the mart nor the
dashboard. That was CORRECT behaviour: the backfill computed the gap since the previous release,
dated on the release day, while the registry commits to a rolling average over the fetch window.
Different quantities, so the join dropped them, so the metric showed thirty days of history while
four hundred sat in the system of record attached to nothing.

Nobody noticed because nothing fails when this happens. The rows write, the tests pass, the mart
builds, the page renders — it just renders less than it could, with no indication that it is.

**So the test for any recovery is: does it reproduce the value the nightly reads, today?** Not "is
it plausible", not "does it look like the same shape". The two backfills written on 2026-09-11
both assert it, and one asserts it every run:

- release cadence recomputes the registry's own formula, over the registry's own window, and was
  checked against every overlapping nightly day — agreement to ~1e-5 days.
- Filecoin Pay sums the settlement events behind `Token.totalSettledAmount` and **refuses to
  write** unless they reproduce that running total to the wei.

The corollary is the second row in the table above. Eleven keys carry recomputed history that
joins no commitment — `daily_indexed_transactions`, `snapshot_age_seconds_daily_max_gap`,
`incidents_in_month` and others. Each is a real measurement of a real thing, and each is invisible.
They are kept deliberately; just do not count them as coverage.

### Where two of these metrics now get their history

- **`filecoin_pay_volume_curio_services`** reads a public Goldsky subgraph — the one behind
  `pay.filecoin.cloud`, which renders client-side and exposes no API of its own. The metric is a
  running total with no time dimension, but the settlements that produced it carry `createdAt`, so
  the cumulative series is recoverable. 246 days, back to the first settlement on 2026-01-09.
- **`pdp_active_proof_sets` is NOT recoverable, and this is the record of why so nobody re-tries
  it.** The nightly reads `networkMetric.totalActiveProofSets` = 1,127. The obvious reconstruction,
  counting `isActive` datasets, gives 1,171. `DataSet` carries `createdAt` but no deactivation
  timestamp, and `eventLogs` holds one `DataSetCreated` in its first thousand rows, so the
  lifecycle cannot be replayed either. The counter is maintained internally by the subgraph's event
  handlers. Recovering it needs the PDP explorer to publish a dated snapshot.

  It can still be READ AT A PAST BLOCK, which fills a lost night without rebuilding anything:
  `backfill --only pdp-proofsets --date D` queries the counter with `block: {number: N}` while
  Goldsky retains N, and past that counts `PDPVerifier.dataSetLive()` on chain via Glif -- only
  after checking the two agree at a recent block. Both are shallow: the subgraph keeps only what its
  current deployment has indexed since it went live, and Glif's archive answered ~6,600 epochs back
  on 2026-10-15 but not a month. So this fills days, not history. It filled 2026-10-13..15, lost
  when FilOz moved the subgraph to a new Goldsky project.

  The move also exposed that **readings before 2026-10-13 run high.** The old deployment counted
  1,171 active on 10-12; the new one counts 956, and all 1,733 of its data sets' `isActive` match
  `dataSetLive()` on chain, with no deletion spike in between. The old one was missing ~215
  deactivations. Neither source reaches back far enough to correct those readings.

The shape of the endpoint decides it, not the vendor. No source in this registry is better or worse
than another on this axis, and two of the exceptions below are cases where a provider we read as a
gauge also publishes a perfectly good history elsewhere.

---

## Metrics we can recompute for a past date

### GitHub releases — 8 metrics · key: release `id`

| Team | Function | Repo |
|---|---|---|
| chainsafe | `forest-release-cadence` | `ChainSafe/forest` |
| filoz | `curio-sealing-release-cadence` | `filecoin-project/curio` |
| filoz | `lotus-consensus-client-release-cadence` *(draft)* | `filecoin-project/lotus` |
| filoz | `evm-eam-actor-maintenance` *(draft)* | `filecoin-project/builtin-actors` |
| filoz | `builtin-actors` *(draft)* | `filecoin-project/builtin-actors` |
| randamu | `drand-release-cadence` | `drand/drand` |
| libp2p-networking | `libp2p-release-cadence` *(draft)* | `libp2p/go-libp2p` |
| zondax | `rosetta-release-currency` | `Zondax/rosetta-filecoin-proxy` |

### Subgraph settlement events — 1 metric · key: settlement `id`

| Team | Function | Source |
|---|---|---|
| filoz | `curio-filecoin-pay-service-volume` | Goldsky `filecoin-pay-mainnet` subgraph |

The metric itself reads a running total with no time dimension, so this is the one case here where
the recoverable history lives in a *different entity* of the same source rather than in the one the
nightly reads. 246 days recovered, 2026-01-09 onward.

### GitHub commits — 6 metrics · key: commit `sha`

| Team | Function | Repo |
|---|---|---|
| fil-b | `network-documentation-commit-recency` | `filecoin-project/filecoin-docs` |
| lily | `lily-etl-maintenance` *(draft)* | `filecoin-project/lily` |
| proving | `rust-fil-proofs-maintenance` *(draft)* | `filecoin-project/rust-fil-proofs` |
| proving | `proving-crypto-primitives-maintenance` *(draft)* | `filecoin-project/bellperson` |
| venus | `sophon-miner-maintenance` *(draft)* | `ipfs-force-community/sophon-miner` |
| venus | `damocles-maintenance` *(draft)* | `ipfs-force-community/damocles` |

### GitHub workflow runs — 1 metric · key: run `id`

| Team | Function | Source |
|---|---|---|
| filecoin-data-portal | `network-data-portal-pipeline-freshness` | `davidgasquez/filecoin-data-portal` → `pipeline.yml/runs` |

**A basis change on 2026-09-14, worth knowing before comparing across it.** Until that date the
reading measured from a run's `created_at` (when it was QUEUED); it now measures from `updated_at`
(when it finished). In every sample those differ by about 30 minutes, so readings before 09-14 sit
roughly **0.02 days LOWER** than the same run would read today. That is well inside the day-to-day
scatter of the series (0.47-0.55) and no threshold is attached, so nothing is rescored — but it is
a real discontinuity and the old rows were not rewritten, because they are honest records of what
was measured at the time under the definition then in force.

The same change dropped the `status=success` query filter; see the registry comment for why. That
affects which rows are fetched, not what the number means, so it introduces no discontinuity.

### Snapshot archive listings — 4 metrics · key: snapshot filename

Host: `forest-archive.chainsafe.dev`

| Team | Function | Path |
|---|---|---|
| chainsafe | `mainnet-snapshot-freshness` | `/list/mainnet/latest-v2` |
| chainsafe | `calibnet-snapshot-freshness` | `/list/calibnet/latest-v2` |
| chainsafe | `mainnet-diff-snapshot-freshness` *(draft)* | `/list/mainnet/diff` |
| chainsafe | `mainnet-lite-snapshot-freshness` *(draft)* | `/list/mainnet/lite` |

### Two we recover from a *different* endpoint than the metric reads — 2 metrics

These are the interesting cases, because the metric as configured reads a gauge, yet the same
provider publishes a history that reconstructs it exactly:

| Team | Function | Metric reads | History comes from |
|---|---|---|---|
| randamu | `drand-relay-statuspage` | `summary.json` — the *current* status indicator | `/api/v2/incidents.json`, with each incident's `created_at` and `resolved_at` |
| secured-finance | `usdfc-axlusdc-pool-volume` | the pool's current trailing-24h volume | GeckoTerminal hourly OHLCV candles, re-summed over the same trailing window |

Both are implemented in `scripts/observations.py` and both have landed real rows in
`data/observations.csv` under `backfill:drand.statuspage.io` and `backfill:api.geckoterminal.com`.
They are the proof that endpoint shape, not provider, is what limits recovery.

### Dated, but with no historical query we have established — 2 metrics

| Team | Function | Source |
|---|---|---|
| blockscout | `mainnet-block-explorer` | `filfox.info/api/v1/tipset/recent` |
| libp2p-networking | `mainnet-block-propagation-cadence` *(draft)* | `filfox.info/api/v1/tipset/recent` |

Tipsets carry heights and timestamps, so the items qualify — but `/tipset/recent` returns only a
recent window and we have not established a way to ask it about a past date. Treated as
unrecoverable until someone demonstrates otherwise.

### A gauge we can read at a past block, for 14 days — 1 metric

`secured-finance/usdfc-peg-deviation` reads `slot0()` on the USDFC/axlUSDC pool. It is a gauge,
but an `eth_call` takes a block, so the same read at a past epoch reproduces the nightly exactly.
`filecoin.chain.love` serves state back 336 hours and refuses anything older, so the window is
fourteen days and closing: `backfill --only usdfc-peg` fills null days inside it and skips the rest.

It exists because of the **2026-10-13 GeckoTerminal freeze**. GeckoTerminal stopped indexing every
USDFC pool at 10:00 UTC that day (the last hourly candle) while the pool went on trading on-chain.
For seven nights it served one frozen price, reserve and a zero 24h volume, then dropped the pool
from the list endpoint, so the transform found no row. The peg then read +0.0071 while the pool sat
below peg. All 21 GeckoTerminal readings for 2026-10-14..20 are voided. The peg moved to `slot0()`
and was recovered on chain for 2026-10-14..26.

Pool depth and 24h volume cannot each be one `eth_call`, so their nightly stays on GeckoTerminal and
reads `indeterminate` until it recovers. The candle strategy above cannot fill them, because the
candles stop at the same hour. `backfill --only usdfc-pool` rebuilds them from the pool instead.
Depth is `balanceOf(pool)` for both tokens at the `slot0()` price, and volume is the axlUSDC leg of
the pool's Swap logs over the trailing 2,880 epochs. axlUSDC is valued at 1 USD. Both were checked
against GeckoTerminal on 2026-10-13, the last day it was good. Depth came out at 21,435.91 against
21,426.66 (0.04%). Hourly volume was within 0.16% on every full hour.
**While GeckoTerminal stays dark, this has to be re-run within 14 days or the nights are lost.**
Lotus intermittently fails `eth_getLogs` with `failed to load event message` on a full 360-epoch
window whose parts all load, so a failing window is halved until it loads. A day that still fails is
left empty, never summed from part of its logs.

GeckoTerminal came back on 2026-10-30: the depth and volume nightlies read from that night on. The
three nights before it (2026-10-27..29) were recovered with this strategy on 2026-11-02, inside the
window. Two of the volume days needed several runs before `eth_getLogs` loaded. The failing event
message changed on every attempt, so the fault was in the node and not missing data. The gap from
10-14 to 10-30 is now closed for all three metrics.

The new source reads the pool's spot price and the old one read GeckoTerminal's last-trade price. On
2026-10-13, the last day both were good, they differed by 0.0017, so the series has a small
definitional step at 2026-10-14.

## Metrics where our nightly reading is the only record

For 36 of the 60, the endpoint reports "how are you right now?" — chain head lag, RPC uptime and
latency, health checks, current miner power, current pool price and peg, subgraph indexing
freshness, the IPNI provider roster — and we have found no historical source for the same
measurement anywhere.

`filoz/curio-pdp-active-proofsets` belongs here, and belongs here for an unusual reason: its
subgraph DOES carry history, just not of the thing the metric measures. See
[the note above](#where-two-of-these-metrics-now-get-their-history) before attempting it.

**For these, the row written each night is the only record that exists.** Two consequences worth
stating plainly, because they affect how the published series should be read:

- **A missed day is a permanent gap.** There is nothing to backfill from. This is why the
  2026-08-22/23 outage left permanent nulls for most commitments and recovered only the few whose
  sources keep their own history — and why 2026-09-18 went the same way: an OSO-side stall cost
  the whole night, and 6 of the 41 adopted commitments were recoverable. The other 35 are gauges.

  The 2026-09-18 recovery is a clean worked example of the rule this document turns on. Six
  strategies were run against that date and produced nine rows; three were dropped before
  writing because their `(team, function_id, metric)` belongs to a **draft** entry rather than
  an adopted one (`filoz/evm-eam-actor-maintenance`,
  `filoz/lotus-consensus-client-release-cadence`, `libp2p-networking/libp2p-release-cadence`).
  The mart joins `state = 'adopted'`, the nightly never measured them, so those rows would have
  recovered nothing and joined nothing — the eleven invisible series described above, growing by
  three. Two further strategies (`ages`, `statuspage`) produced no row for the date at all.
  Six written, and each checked both ways before it was: the three rolling averages reproduce the
  adjacent nightlies to ~1e-5, and the one `derive: age_*` metric was put through
  `age_growth_violation` against both the day before and the day after, because a backfill writes
  through `fpm.observations` and never passes the write-time guard.

  **Recovery and outage exclusion are independent, and a recovery does not buy back coverage.**
  It is tempting to read the "a reading outranks `x`" rule in the dashboard's `roll()` as meaning
  a recovered metric counts as read on an outage day. It does not. For a **daily** metric the key
  filter drops a `PLATFORM_OUTAGES` date unconditionally, value or no value; for a **weekly or
  monthly** one the bucket holds days the outage never touched and was already `"u"` anyway. The
  exclusion is what protects the percentage in both cases.

  So what a recovery is *for* is the series, not the denominator: `data/observations.csv` and the
  mart carry a real number for that date instead of a hole, and anyone computing their own
  availability gets the value rather than having to trust our exclusion list. That is worth doing
  on its own, but do not describe it as restoring coverage.

  One more thing the 2026-09-18 pass established: **`tests/test_observations_age_invariant.py`
  groups by `method`**, so it checks a `backfill:` series against itself and a `nightly` series
  against itself, and never compares a backfilled row with the nightly rows on either side of it.
  A backfilled age row inserted between two nightlies is therefore checked by nobody unless you
  do it by hand, which is why the check above was run manually against both neighbours.
- **A single sample stands for a whole day.** The published reading is one taken at roughly
  05:23 UTC; the other hourly readings stay in `filecoin.pgf_monitor`. For a gauge, that is a sample, not a summary: an endpoint down for six hours in the
  afternoon reads as healthy, and one down for ninety seconds at 05:30 reads as broken. Read a run
  of days rather than any single day. (Two metrics are exceptions — see the
  [appendix](#appendix--two-metrics-that-report-their-own-window).)

About half the metrics carry a bar today. A gauge metric's bar has less history behind it than a dated-list metric's, simply because the
history only starts when we start looking.

### Three where a related history exists, but it is a different measurement — 3 metrics

Worth separating from both buckets above, because the distinction is easy to overstate in either
direction:

| Team | Function | Live metric | Related history available |
|---|---|---|---|
| blockscout | `fevm-mainnet-explorer-blockscout` | head-block age | daily indexed transactions, via the stats-service `newTxns` line |
| blockscout | `calibnet-explorer-blockscout` | head-block age | as above, on the testnet host |
| filecoin-infra-misc | `network-monitoring-status-page` *(draft)* | page-update age | incident counts per month, from `status.filecoin.io` |

Rows of this kind are in the series (under `backfill:filecoin.blockscout.com`,
`backfill:filecoin-testnet.blockscout.com` and `backfill:status.filecoin.io`) and carry a note
saying what they are. They are evidence that the service was doing its job on a given day; they are
**not** the committed metric recovered, and should not be read as it.

## Metrics that could gain history

Some of the 31 could move into the recoverable column by **reading a different endpoint from the
same provider.** The two proven cases above began exactly this way, so this is a real avenue rather
than a hopeful one.

Leads we consider worth investigating, none of them yet verified:

| Current shape | Lead |
|---|---|
| Search count (`total_count` of matching issues/PRs) | the issue/PR list itself, with dates, rather than the count |
| State snapshot | provider OHLCV history; block-pinned subgraph queries; per-address message history |
| Health probe | a monitor's ranged-uptime API; a status page's `/incidents` endpoint |
| RPC pointer | a block-pinned `eth_call` against an archival node |
| Any shape | **the API behind a dashboard that has none of its own** — `pay.filecoin.cloud` renders client-side and exposes no endpoint, but its JS names the public Goldsky subgraph underneath, which is already an allowlisted host. Worth opening the bundle before concluding a source cannot answer |

These are leads, not one-line changes. Any of them may need a new selector or new transform SQL,
may need authentication or pagination, and a new source host must be added to
`registry/_allowlist.txt` in an **earlier** PR than the manifest that uses it. Switching a metric's
endpoint also changes what is being measured, so it is a conversation with the team and the
committee, not a config tweak.

The general lesson is the part worth carrying to any metric anyone proposes next: **when a provider
hands you a "right now" number, check whether they also publish the history behind it.** Sometimes
they do, and reading that instead makes the commitment auditable rather than trusted. If you know
of such an endpoint for a metric of yours, open an issue or a PR — a metric with real history is
better for the team being measured, not worse.

## The two with nothing measured yet

`trusted-setup-param-hosting` and `shared-infra-stewardship` (both `filecoin-infra-misc`, draft) are
a manual gateway check and a quarterly committee attestation. Both are declared with the `fixture`
adapter and a placeholder payload — the manifest names a URL, but no live measurement is configured,
and the entries say so in their own SLA statements. They are in the registry so the kernel inventory
has an honest denominator, not because anything is being read.

---

## What we plan to build

For the 21 recomputable metrics we currently keep only the number read on the days we looked. The
plan is to accumulate the source's own dated list instead — fetch the items, store them keyed on
their stable ID so re-fetches merge rather than duplicate, and compute the metric as a query over
the accumulated table. Tracked as `OSO-4981`.

One pattern covers 19 of the 21, so the work is deliberately narrow: GitHub first (15 metrics), then
the snapshot listings (4), the same shape against a different host.

What improves:

- Those metrics become computable **for every date from the day accumulation starts**, rather than
  only for the days we sampled.
- Age-style metrics ("days since last commit") become exact rather than interpolated between
  sampled days.
- Backfill strategies in `scripts/observations.py` that re-fetch URLs the registry already declares
  can be retired, removing a second implementation that can drift from the first.

Two limits, stated up front so the plan is not read as more than it is:

- **No retroactive depth beyond the source's window.** Accumulating forward does not reconstruct
  history the source no longer serves. Existing readings in `data/observations.csv` remain the
  record for the days they cover; this is additive, not a migration.
- **It changes nothing for the other 31.** Routing a gauge metric through the same machinery moves
  the same one-number-a-day into a different table. No pipeline can invent history a source never
  kept.

## Where the readings live

On Artio, since 2026-12-15. Until then they were committed to `data/observations.csv` and
`data/thresholds.csv`, for provenance: every reading arrived in an attributable commit. Hourly polling
outgrew that. What replaces it:

- **Every hourly reading is kept** in `filecoin.pgf_monitor`, and carries the registry commit it was
  measured against.
- **Corrections are rows, not edits.** `pgf_monitor_records.corrections` and `threshold_corrections`
  record who changed what, when and why; the raw reading underneath is untouched.
- **What is measured, and against which bar, still changes only by reviewed PR** in this repo. The code
  of the models that measure it lives in Artio.

The two CSVs stay as the record of what was believed up to that date. Adjudicated verdicts are a third
thing, published to a separate warehouse table, as
[`docs/public-datasets.md`](public-datasets.md) describes.

---

## Appendix — two metrics that report their own window

`chain-love/rpc-endpoint-uptime` and `chain-love/rpc-latency-p50` are worth calling out because they
are the exception to "a single sample stands for a whole day."

Both read Chain.Love's own monitoring feed, and both are **operator-reported aggregates over the
provider's own window**: the uptime figure is availability across a trailing window, and the latency
figure is a `response_time_p50_seconds` that the monitor has already computed from its own samples.
One fetch of an aggregate is not the same thing as one probe, so these two do not carry the
single-sample caveat that the other gauge metrics do.

What they do carry is a different property: the sampling is the operator's, so the metric is
self-reported by design — which is normal for uptime reporting and is stated in each SLA statement.
Sampling the endpoint independently would produce a *different* measurement rather than a more
accurate one, and would be a change to what was agreed, so it is not something to do quietly. The
same is true of roughly ten head-lag and health metrics where one 05:30 UTC probe stands in for a
day: the fix there is more samples, which is a change to the commitment, not a bug in it.

# Dashboards

**One public page.** The ProPGF monitoring dashboard is an OSO static page in the `filecoin` org on artio.so:

<https://www.artio.so/filecoin/pages/propgf-kernel-health-live>

It is rebuilt by its dataset schedule (09:55, 11:55, 13:55 UTC), after the mart dataset
`filpgf_public` rebuilds at 08:30, and reads the two `filecoin.filpgf_public.*` mart tables and
nothing else. The old `/filecoin/propgf-kernel-health-live` and `.../view` addresses redirect to it.

The page source lives in OSO: model `propgf_kernel_health_live` in dataset
`propgf_kernel_health_live_page`, a Python UDM that renders the HTML, linked to the page by a
STATIC_PAGE action. A copy is in `oso/propgf_kernel_health_live.py`.

**`propgf-kernel-public.py` is no longer the published surface.** The marimo notebook is kept as a
local view (`uv run marimo run dashboards/propgf-kernel-public.py`) and because
`tests/test_outage_policy.py` reads its `PLATFORM_OUTAGES` policy. The notebook publish workflow,
`scripts/publish_page.py`, `scripts/check_published_page.py` and `fpm.published_page` were removed
(2026-12-16): the notebook is not what readers see, so a freshness check on it would raise false
alarms. A stale static page shows as an old `latestRevision.createdAt` from
`staticPageByName(orgName, name)` in the OSO GraphQL API.

## Two notebooks were retired on 2026-09-14

`propgf-kernel-health.py` (the internal committee view: landing tables + `funding_model_static.*`,
adjudication state, the Batch-3 funding slate) and `propgf-kernel-mockup_v2.py` (the design
reference the public page was built from) are gone, from this repo and from the platform.

The mockup was already inert — its embedded payload was stale by design and kept rendering dropped
`Reiers/*` drafts and two removed Blockscout metrics, which is why the public page was rebuilt to
query live in the first place.

The internal one was a problem. It had been published, and a published notebook renders whatever it
queried into a static page: its `funding_model_static.*` values were reachable at
`/filecoin/propgf-kernel-health/view` with no account, no cookie and no API key. **A notebook that
reads private models must never be published.** If the committee needs that view again, run it
locally with `marimo run` and leave it unpublished.

## `propgf-kernel-public.py`

Built entirely from the two public mart tables
(`filecoin.filpgf_public.kernel_timeseries_metrics_by_project` and `kernel_functions`),
so any OSO API key reproduces every number on it. Nav, hero tier ladder, objective,
timeline, tier cards, a two-tab inventory (by project / by function) with expandable rows,
program coverage tiles, method and glossary.

Three deliberate departures from the design reference it was built from, each because the public
tables cannot support the claim:

- **No money.** The design reference's committed-amount tiles and per-project USD bars are gone; the
  bar now tracks reading coverage. What a grant is worth belongs on no public page.
- **Coverage, not SLA.** Every threshold was withdrawn on 2026-08-20, so the slot the
  reference filled with "SLA met - 90d" carries reading coverage instead: the share of the
  periods a metric's own cadence expects that carry a value. Gaps are drawn amber and
  described as ours, never as a breach.
- **No source block.** The mart carries how each reading was taken (`method`) but not the
  endpoint or the SQL that reduces it to a scalar, so the card names the collection route
  and the Method section says the endpoint is missing on purpose.

### What the denominator is allowed to charge a team for

Both rules live in the `collection_policy` cell, are stated on the page, and were added
2026-08-26 after every Ankr commitment read 26% for reasons that were entirely ours:

- **`COVERAGE_FROM = "2026-08-22"`** — coverage is judged from the day unattended nightly
  collection became the record, never from a metric's first ad-hoc probe. 41 commitments
  across 17 teams carry a single `live-review` reading on 2026-07-15; anchoring the
  denominator on it charged each of them for the month before the instrument existed. It
  is a floor, not an override: a metric first collected later still starts at its own
  first reading.
- **`PLATFORM_OUTAGES = {"2026-08-22", "2026-08-23", "2026-09-18"}`** — nights our own
  platform, not any source, returned nothing. The first two are the run-group change that
  made `run { id }` a 400 for all twelve teams. **2026-09-18** is a different fault with the
  same consequence: an OSO-side stall drove every ingestion poll to its 30×10s ceiling, the
  nightly job hit its 60-minute cap four manifests in and was cancelled, and not one of the
  41 commitments recorded a value. OSO recovered unaided — the 19th read 41 of 41 in 25
  minutes. Those periods leave the denominator outright rather than counting as gaps. Dated
  by hand because the public mart has no error column — only `method` — so there is nothing
  to pattern-match on, and a list you must edit by hand cannot quietly swallow a source that
  really did go dark. A weekly or monthly bucket only drops if the outage cost the *whole*
  period.

  Adding a date here is **three edits**: this list, the `collection_policy` cell, and the
  `method` section of `docs/public-datasets.md`, which is the promise outside consumers
  build their own denominators on. `tests/test_outage_policy.py` fails when they disagree.
  A day excluded here but absent from the contract protects a team on our page only.

  Exclusion and recovery are independent, but **a recovery does not buy back coverage** —
  worth stating because the "a reading outranks `x`" rule in `roll()` suggests it might.
  For a **daily** metric the key filter drops a `PLATFORM_OUTAGES` date unconditionally, so
  having a value does not put the day back in the denominator. For a **weekly or monthly**
  one the bucket holds days the outage never touched and was already `"u"` without the
  recovery. The exclusion is what protects the percentage in both cases. Recovered rows earn
  their place in the *series*, not the denominator: an outside consumer computing their own
  number gets a real value for that date instead of a hole. Six of the 41 were recovered for
  2026-09-18, two for 2026-08-22. See `docs/metric-history.md`.

  And the exclusion has a real limit, since it is a hand-written list of dates: a source that
  genuinely went dark on an excluded date is invisible to coverage too. Ranking `"x"` below
  both other outcomes stops that *within* a weekly or monthly bucket, but nothing recovers a
  daily one. Keep the list to nights our own platform demonstrably failed for everyone.

The stylesheet is character-for-character the mockup's, plus three rules: a blue strip bar
for "read, unscored", a slate one for a period our own platform lost (`--k-skip`), and an
amber `.pill.gap`.

## Run it

```bash
# from the repo root
uv sync --extra dashboards
uv run marimo run dashboards/propgf-kernel-public.py     # read-only app view
# or, to edit:
uv run marimo edit dashboards/propgf-kernel-public.py
```

Set `OSO_API_KEY` in your environment (an [Open Source Observer](https://www.artio.so) API key)
so the notebook can query the warehouse live:

```bash
export OSO_API_KEY=...    # or put it in a .env the shell loads
```

## Data sources

Two tables, and deliberately no others:

- `filecoin.filpgf_public.kernel_timeseries_metrics_by_project` — every reading, with the bar as
  it stood that day.
- `filecoin.filpgf_public.kernel_functions` — the kernel inventory, including the functions
  nothing measures yet, so coverage has an honest denominator.

Both are public-read, which is what lets the page claim any OSO API key reproduces every number on
it. `docs/public-datasets.md` is the contract for those tables. Nothing here reads
`funding_model_static.*`, and nothing here should: that is how the retired internal view ended up
publishing private funding values.

## No offline fallback, on purpose

The page has no bundled snapshot. Without a reachable warehouse the query fails and the cell
errors, which is the intended behaviour — a dashboard that silently falls back to stale embedded
data is worse than one that visibly cannot answer. Every number is either live or absent.

One row per commitment-day is chosen at render (`_preferred()`): a reading with a value beats a
null, and among readings with a value the `nightly` one wins over a `backfill:` reconstruction. The
mart applies the same null-versus-value rule one layer earlier, so this is belt-and-braces for the
case the mart deliberately leaves alone — two rows that BOTH carry values.

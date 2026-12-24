---
name: review-and-land
description: Use when a ProPGF reviewer wants to run the monitoring pipeline over metrics that are already flowing — check the readings, adjudicate recommendations, land verdicts to the warehouse, or produce a health report. Reviews READINGS, not the choice of metric. Triggers on "run the review", "are the metrics flowing", "land the verdicts", "kernel health report". To review or change which metrics a team is held to, use `reconcile-metrics`.
---

# Review a team and land verdicts

You are acting for the committee. The model's recommendation is ADVISORY — a human
(the user) adjudicates unless they explicitly ask for `--dev-auto-approve`.

Scope: this skill judges **readings against thresholds that already exist**. Whether the threshold
or the source is the right one is `reconcile-metrics`.

## New here? Read this first

`README.md` explains the program; `docs/guide-reviewers.md` is the full committee playbook this
skill condenses. Vocabulary used throughout: a **manifest** (`registry/<team>.yaml`) is one team's
declaration of the kernel functions it maintains and the threshold it commits to for each; **the
registry** is all of `registry/`; an **SLA outcome** is one reading judged against one threshold;
**landing** writes those verdicts to the OSO warehouse where the committee and community can query
them.

Prerequisites:

- `uv sync` once.
- **Everything below is runnable offline** with fixtures — start there (step 2's first command)
  before touching anything live.
- Live runs only: a `.env` at the repo root holding `OSO_API_KEY`, and the org UUID. Ask the user
  for both if you don't have them; never echo the key. No credentials means you can still do
  step 1 and the offline demo, which is enough to learn the shape.

## Workflow

1. **Registry sanity** (offline, always first):
   ```bash
   uv run pytest -q
   uv run python scripts/validate_draft.py --all
   ```

2. **Run the review**. Offline fixture demo — no credentials, no network:
   ```bash
   uv run fpm review chainsafe --manifest tests/fixtures/chainsafe.yaml --store /tmp/s \
     --dev-auto-approve          # drop this flag to adjudicate each result yourself
   ```
   Without `--dev-auto-approve` the command **prompts for each recommendation and blocks**; run
   non-interactively (an agent, a pipe, CI) it dies on `EOFError`. That is the flag's only correct
   use — a learning run. Never use it on a real review.
   Live — reads the day's published reading from Artio, fetches nothing itself:
   ```bash
   export $(grep -v '^#' .env | xargs)   # OSO_API_KEY; never echo it
   uv run fpm review <team> --live --live-oso --store .fpm_store
   ```
   Present each recommendation to the user for adjudication (approve/revise/reject/defer)
   — do not auto-approve on their behalf.

3. **Interpret outcomes**: `pass` fine · `fail` = SLA breach, check observed vs threshold
   and whether the source itself moved · `indeterminate` = the source produced no
   defensible number (look at `source_metadata` for `fetch_error` / `note`;
   this is a data problem, not automatically a team problem).

4. **Land** (writes warehouse tables; confirm with the user before running; filecoin's org UUID is
   35c17c26-4aa8-47ba-ba75-be8fe1e3718c):
   ```bash
   uv run fpm land --store .fpm_store --oso-org <uuid>
   ```
   Defaults land `filpgf_sla_verdicts` (public) + `filpgf_sla_verdicts_private`.
   NEVER use `--public-name filpgf_public` — that name belongs to a pre-existing UDM.
   A store built with `--dev-auto-approve` raises `UnadjudicatedVerdictError` and lands
   nothing: re-run the review and adjudicate the calls, rather than reaching for a flag.

5. **Report**: query `filecoin.filpgf_sla_verdicts.filpgf_sla_verdicts` (team,
   function_id, metric, observed_value, sla_outcome, adjudicated_status) and summarize
   breaches/indeterminates with their evidence. The public dashboard
   (`dashboards/propgf-kernel-public.py`) is the visual companion.

## Backfilling history

A metric adopted today starts with one point. Some can be given a past; the rule for whether they
should is narrow, and getting it wrong is invisible rather than loud.

**A backfill is only real if it reproduces the value the nightly reads TODAY.** Not "looks like the
same shape", not "is plausible for that source". `avg_days_between_releases` sat with 377 rows of
recovered history for a year, reaching neither the mart nor the dashboard, because the strategy
computed the gap since the previous release while the registry commits to a rolling average. Both
are real measurements; only one is the commitment. Nothing failed — the rows wrote, the tests
passed, the page just showed thirty days instead of four hundred.

So before writing any recovery:

1. **Recompute the registry's own formula, in the registry's own window.** Read the manifest's
   `transform.sql` and `source.endpoint` rather than reimplementing the idea of the metric. Where
   a filter exists, apply it in the same ORDER the pipeline does — the fetch bounds the window,
   then the SQL filters what came back.
2. **Check it against the overlap.** Reconstruct a day the nightly already measured and compare.
   Agreement to a few decimal places is the pass; anything else means it is a different quantity.
3. **Assert it in the strategy where you can**, so it cannot silently drift later. The Filecoin Pay
   recovery refuses to write unless the settlement events sum to the running total the nightly reads.
4. **Take the triple from the registry**, never from memory. A hardcoded copy is how the metric name drifted out of joining range in the first place.

Write it with `scripts/corrections.py backfill` (prints the row; `--yes` appends it, so confirm with the
user first). It is ignored where the day already has a value, so it can fill a gap but never displace a
reading. A wrong reading is `void`, not a backfill. The bulk recovery strategies the nightly used are at
commit `84f6a8f` in `scripts/observations.py`. `docs/metric-history.md` records which metrics have a
recoverable past, which do not, and why — update it rather than rediscovering it.

## PR review (manifest changes)

Static gate output → goalpost report (`MATERIAL`/`loosened` lines need committee eyes)
→ if sound, CODEOWNERS approval and merge → check the function's first hourly reading in
`filecoin.pgf_monitor.pgf_monitor_readings_all`, and void a bad day with `scripts/corrections.py`. A material or loosened goalpost does NOT fail the gate — it is reported and
the job exits 0, because that call belongs to the committee. Red means schema, kernel slot,
transform SQL or allowlist. New allowlist hosts must land in an EARLIER PR
than the metric that uses them: the gate reads the allowlist from the base branch.

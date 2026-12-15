# pgf-monitor kernel readings on OSO

**What.** `filecoin.pgf_monitor.pgf_monitor_readings` measures every function in the public
pgf-monitor registry (`registry/*.yaml` on `filecoin-project/pgf-monitor` main) from inside the
filecoin OSO org. It does what `fpm observe` does in GitHub Actions, without one OSO ingestion per
metric and without the runner's 5-minute poll ceiling. It runs beside the nightly job. It does not
feed `filpgf_public` yet.

- Dataset: https://www.artio.so/filecoin/data/pgf_monitor
- Code: `pgf_monitor_readings.py` (this folder is a copy; the platform holds the released revision).
- Schedule: hourly (dataset cron `0 * * * *`, UTC).

## How it measures

Each run:

1. Reads `registry/*.yaml`, `_allowlist.txt` and `_sql_allowlist.txt` from main at one commit
   (recorded per row as `registry_sha`). A small YAML reader covers the subset the registry uses;
   `tests/test_yaml.py` proves it equals PyYAML on every registry file.
2. `http-json`: sends only the declared request (`base_url` + `query`, `method`, `params` as the JSON
   body for POST or query string for GET, one page). `{{`/`}}` in params become `{`/`}`, as dlt
   formats them. The host must be on `_allowlist.txt`. Auth is only `Authorization: Bearer` from
   `source.auth.secret_ref`, limited to `GH_API_TOKEN` and `BERYX_API_TOKEN` (filecoin Default
   environment).
3. Flattens the response the way dlt does (data_selector or dlt's record auto-detection, snake_case
   names, `a__b` for nested objects, nested arrays dropped, ISO strings as `timestamp with time zone`).
   `tests/test_dlt.py` lands the same responses with dlt and compares columns, types and row counts.
4. Transform SQL: same contract as `fpm.transform.validate` (one SELECT, one column, only `raw`, only
   `:now`, `:now_tz`, `:window_*` tokens). The response is bound as `WITH raw (...) AS (VALUES ...)`
   and the SQL runs in Trino through `context.query`, so the dialect, integer division and time
   functions are the nightly's. Extract specs use a port of `fpm.reduce.derive_observed`.
5. `oso-sql`: the statement must read only tables on `_sql_allowlist.txt`; it runs as written, so its
   staleness floor stays.
6. `now` for a function is the moment its response arrived (the nightly uses the dlt load time).

**Guard.** A registry PR is the only way to change what is measured. Two walls stop a transform from
reading private data: the SQL check above, and the platform rule that `context.query` reads only the
tables in `depends_on`: only allowlisted public tables that an `oso-sql` metric reads (today
`filecoin.probelab.miner_power_by_agent`). The two `filecoin.fdp_raw.*` lines on the allowlist name
tables that no longer exist (the dataset is now `fdp_raw_archived`), so they are left out. A new
allowlisted host or table also needs a new model revision (`external_origins` / `depends_on`).

## Output

One row per `(poll_slot, team, function_id)` (upsert, so a re-run in the same hour replaces its rows):
`value`, `status` (`ok` / `error`), `error` (why a reading is missing), `http_status`, `attempts`,
`raw_rows`, `measured_at`, threshold `op`/`value`/`source` from the registry, `registry_sha`.

Not done here (slice 2): the age guard (`fpm.guards`) and the pick of one reading per day for the mart.

## How to check

```sql
-- readings per hour slot: expect one row per registry function
SELECT poll_slot, count(*) AS n, count_if(status = 'ok') AS ok
FROM filecoin.pgf_monitor.pgf_monitor_readings GROUP BY 1 ORDER BY 1 DESC LIMIT 24;

-- what failed in the newest slot, and why
SELECT team, function_id, http_status, error FROM filecoin.pgf_monitor.pgf_monitor_readings
WHERE status = 'error' AND poll_slot = (SELECT max(poll_slot) FROM filecoin.pgf_monitor.pgf_monitor_readings);
```

`comparison-2026-12-15.md` lists each function with the nightly value, the model value and a verdict.

## System of record on OSO (slice 2)

| Table | What | Written by |
|---|---|---|
| `filecoin.pgf_monitor.pgf_monitor_readings` | every hourly reading, append-only (upsert per hour slot) | the model, hourly |
| `filecoin.pgf_monitor_records.observations_history` | `data/observations.csv` at pgf-monitor `c912566` (2026-12-15), all methods and notes | one-time import |
| `filecoin.pgf_monitor_records.thresholds_history` | `data/thresholds.csv` at the same commit | one-time import |
| `filecoin.pgf_monitor_records.corrections` | backfill / void rows: `observed_at, team, function_id, metric, value, action, method, author, reason, created_at` | a person or agent, by re-upload |
| `filecoin.pgf_monitor.pgf_sla_observations_daily` | same columns as `filpgf_sla_observations` | Python model, every run |
| `filecoin.pgf_monitor.pgf_sla_thresholds_daily` | same columns as `filpgf_sla_thresholds` | SQL model, every run |
| `filecoin.pgf_monitor_records.readings_pre_rebuild_2026_12_15` | the 141 readings (13:00-15:00 UTC) saved before the forced fresh build | one-time copy |

**Daily observations** = history rows as they stand, then for each day after the history's last day one row per
(day, team, function_id) from the readings slot nearest 05:23 UTC with status ok (else the nearest failed slot, null
value, error as note), method `oso-hourly`; then corrections (`void` nulls every row of the key and notes
`void: <reason>`; `backfill` adds a row unless the key already has a value); then the fpm age guard on `derive:
age_*` metrics against the last published value on an earlier day (tests: `tests/test_daily.py`).

**To correct a reading:** append a row to `corrections.csv`, upload it to the static model with REPLACE (the file is the
whole table), run the `pgf_monitor` dataset. No git commit is needed.

**Release rule for the readings model:** forwards-only, always. A recompute starts a new build and drops every past
slot. Add new columns at the end: the stored table appends them there, and any other position fails the run.
On 2026-12-15 adding `derive` mid-schema stopped the build ("schema drift"); the only way out was a fresh build, after
the 141 rows were copied to `readings_pre_rebuild_2026_12_15`.

**Diffs:** `sql/diff_observations.sql`, `sql/diff_thresholds.sql` (view vs published static models).

## Local tests

`tests/` holds a stand-in `oso` module (urllib for HTTP, the OSO SQL API for Trino; needs
`OSO_FILECOIN_API_KEY`) and:

- `run_local.py MODEL OUT.csv` runs the model end to end (set `PGF_CLONE` to a pgf-monitor checkout;
  the registry is served from it).
- `test_yaml.py MODEL CLONE` compares the YAML reader with PyYAML.
- `test_dlt.py MODEL CLONE [filter]` compares flattening with dlt (`pip install "dlt[duckdb]"`).
- `compare.py observations.csv OUT.csv DAY` prints nightly vs model per function.

## propgf_kernel_health_live (public page render model)

`propgf_kernel_health_live.py` is the Python UDM `filecoin.propgf_kernel_health_live_page.propgf_kernel_health_live`.
It renders the public kernel health HTML from the `filpgf_public` mart and a STATIC_PAGE action
serves it as `https://www.artio.so/filecoin/pages/propgf-kernel-health-live`. Dataset cron
`55 9,11,13 * * *` UTC. This folder holds a copy; the platform holds the released revision.

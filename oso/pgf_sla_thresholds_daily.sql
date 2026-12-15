-- Daily thresholds shaped like filecoin.filpgf_sla_thresholds: the imported history as it stands, then,
-- for each later day, the registry threshold carried by the readings slot nearest 05:23 UTC.
WITH hist AS (
  SELECT
    CAST(observed_at AS VARCHAR) AS observed_at,
    team,
    function_id,
    metric,
    CAST(threshold_op AS VARCHAR) AS threshold_op,
    CAST(threshold_value AS DOUBLE) AS threshold_value,
    CAST(source AS VARCHAR) AS source
  FROM filecoin.pgf_monitor_records.thresholds_history
),
cutoff AS (
  SELECT max(observed_at) AS last_day FROM hist
),
ranked AS (
  SELECT
    CAST(r.observed_at AS VARCHAR) AS observed_at,
    r.team,
    r.function_id,
    r.metric,
    r.threshold_op,
    r.threshold_value,
    CAST(coalesce(r.threshold_source, 'provisional') AS VARCHAR) AS source,
    row_number() OVER (
      PARTITION BY r.observed_at, r.team, r.function_id
      ORDER BY abs(hour(r.poll_slot) * 60 + minute(r.poll_slot) - 323), r.poll_slot
    ) AS rn
  FROM filecoin.pgf_monitor.pgf_monitor_readings AS r
  CROSS JOIN cutoff AS c
  WHERE CAST(r.observed_at AS VARCHAR) > c.last_day
    AND r.metric IS NOT NULL
)
SELECT observed_at, team, function_id, metric, threshold_op, threshold_value, source
FROM hist
UNION ALL
SELECT observed_at, team, function_id, metric, threshold_op, threshold_value, source
FROM ranked
WHERE rn = 1

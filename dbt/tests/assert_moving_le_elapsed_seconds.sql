-- Singular test: moving seconds must never exceed total elapsed seconds.
-- A stage with any NULL timestamp has elapsed_seconds = 0 by definition, so it is skipped.
WITH untimed_stages AS (
    SELECT DISTINCT stage_id
    FROM {{ ref('stg_telemetry_points') }}
    WHERE ts_utc IS NULL
)

SELECT
    stage_id,
    moving_seconds,
    elapsed_seconds
FROM {{ ref('mart_stage_summary') }}
WHERE moving_seconds > (elapsed_seconds + 1e-4)
  AND stage_id NOT IN (SELECT stage_id FROM untimed_stages)

UNION ALL

SELECT
    d.trip_id || ':' || CAST(d.trip_date AS VARCHAR) AS stage_id,
    d.total_moving_seconds AS moving_seconds,
    d.total_elapsed_seconds AS elapsed_seconds
FROM {{ ref('mart_trip_daily_summary') }} AS d
WHERE d.total_moving_seconds > (d.total_elapsed_seconds + 1e-4)
  AND NOT EXISTS (
      SELECT 1
      FROM {{ ref('mart_stage_summary') }} AS s
      WHERE s.trip_id = d.trip_id
        AND s.started_at_local_date = d.started_at_local_date
        AND s.stage_id IN (SELECT stage_id FROM untimed_stages)
  )

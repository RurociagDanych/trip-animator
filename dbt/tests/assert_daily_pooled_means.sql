-- Singular test: daily heart rate, power and cadence means are pooled over the raw samples.
WITH pooled AS (
    SELECT
        s.trip_id,
        s.started_at_local_date,
        AVG(p.hr_bpm) AS avg_hr_bpm,
        AVG(p.watts) AS avg_watts,
        AVG(p.cadence) AS avg_cadence
    FROM {{ ref('stg_telemetry_points') }} AS p
    JOIN {{ ref('mart_stage_summary') }} AS s
      ON s.trip_id = p.trip_id AND s.stage_id = p.stage_id
    GROUP BY s.trip_id, s.started_at_local_date
)

SELECT
    d.trip_id,
    d.started_at_local_date
FROM {{ ref('mart_trip_daily_summary') }} AS d
JOIN pooled USING (trip_id, started_at_local_date)
WHERE ABS(d.avg_hr_bpm - pooled.avg_hr_bpm) > 1e-6
   OR ABS(d.avg_watts - pooled.avg_watts) > 1e-6
   OR ABS(d.avg_cadence - pooled.avg_cadence) > 1e-6
   OR (d.avg_hr_bpm IS NULL) <> (pooled.avg_hr_bpm IS NULL)
   OR (d.avg_watts IS NULL) <> (pooled.avg_watts IS NULL)
   OR (d.avg_cadence IS NULL) <> (pooled.avg_cadence IS NULL)

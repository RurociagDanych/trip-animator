-- Singular test: per-stage sample counts never exceed the point count, and an average exists only with samples.
SELECT
    stage_id,
    point_count,
    hr_sample_count,
    watts_sample_count,
    cadence_sample_count
FROM {{ ref('mart_stage_summary') }}
WHERE hr_sample_count < 0
   OR watts_sample_count < 0
   OR cadence_sample_count < 0
   OR hr_sample_count > point_count
   OR watts_sample_count > point_count
   OR cadence_sample_count > point_count
   OR (avg_hr_bpm IS NOT NULL AND hr_sample_count = 0)
   OR (avg_watts IS NOT NULL AND watts_sample_count = 0)
   OR (avg_cadence IS NOT NULL AND cadence_sample_count = 0)

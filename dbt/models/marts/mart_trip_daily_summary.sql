SELECT
    trip_id,
    started_at_local_date,
    started_at_local_date AS trip_date,
    COUNT(*)::INTEGER AS stage_count,
    SUM(point_count)::BIGINT AS total_points,
    SUM(total_distance_m)::DOUBLE AS total_distance_m,
    SUM(elevation_gain_m)::DOUBLE AS total_elevation_gain_m,
    SUM(elevation_loss_m)::DOUBLE AS total_elevation_loss_m,
    SUM(moving_seconds)::DOUBLE AS total_moving_seconds,
    SUM(elapsed_seconds)::DOUBLE AS total_elapsed_seconds,
    MAX(max_speed_mps)::DOUBLE AS peak_speed_mps,
    (SUM(avg_hr_bpm * hr_sample_count) / NULLIF(SUM(hr_sample_count), 0))::DOUBLE AS avg_hr_bpm,
    (SUM(avg_watts * watts_sample_count) / NULLIF(SUM(watts_sample_count), 0))::DOUBLE AS avg_watts,
    (SUM(avg_cadence * cadence_sample_count) / NULLIF(SUM(cadence_sample_count), 0))::DOUBLE AS avg_cadence
FROM {{ ref('mart_stage_summary') }}
GROUP BY trip_id, started_at_local_date

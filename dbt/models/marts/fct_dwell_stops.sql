-- depends_on: {{ ref('mart_stage_summary') }}
{{
    config(
        materialized='incremental',
        unique_key='stage_id',
        incremental_strategy='delete+insert',
        pre_hook="{% if is_incremental() %} DELETE FROM {{ this }} WHERE stage_id NOT IN (SELECT stage_id FROM {{ ref('mart_stage_summary') }}) OR stage_id IN (SELECT stage_id FROM {{ ref('mart_stage_summary') }} WHERE _dbt_invocation_id = '{{ invocation_id }}'); {% endif %}"
    )
}}
WITH RECURSIVE flagged AS (
    SELECT
        trip_id,
        stage_id,
        ROW_NUMBER() OVER (PARTITION BY trip_id, stage_id ORDER BY seq) AS rn,
        ts_utc,
        lat,
        lon,
        (NOT COALESCE(is_moving, TRUE) OR COALESCE(speed_mps < 0.5, FALSE))
            AND ts_utc IS NOT NULL
            AND EPOCH_US(ts_utc) >= 0 AS is_dwell
    FROM {{ ref('stg_telemetry_points') }}
    {% if is_incremental() %}
    WHERE stage_id IN (
        SELECT stage_id
        FROM {{ ref('mart_stage_summary') }}
        WHERE _dbt_invocation_id = '{{ invocation_id }}'
    )
    {% endif %}
),
islands AS (
    SELECT
        *,
        SUM(CASE WHEN is_dwell THEN 0 ELSE 1 END) OVER (
            PARTITION BY trip_id, stage_id ORDER BY rn
        ) AS island_grp
    FROM flagged
),
dwell_points AS (
    SELECT trip_id, stage_id, island_grp, rn, ts_utc, lat, lon
    FROM islands
    WHERE is_dwell
),
walk AS (
    SELECT
        p.trip_id,
        p.stage_id,
        p.island_grp,
        p.rn,
        p.rn AS anchor_rn,
        p.lat AS anchor_lat,
        p.lon AS anchor_lon,
        p.lat,
        p.lon,
        p.ts_utc
    FROM dwell_points AS p
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY p.trip_id, p.stage_id, p.island_grp ORDER BY p.rn
    ) = 1

    UNION ALL

    SELECT
        p.trip_id,
        p.stage_id,
        p.island_grp,
        p.rn,
        CASE WHEN moved.is_far THEN p.rn ELSE w.anchor_rn END,
        CASE WHEN moved.is_far THEN p.lat ELSE w.anchor_lat END,
        CASE WHEN moved.is_far THEN p.lon ELSE w.anchor_lon END,
        p.lat,
        p.lon,
        p.ts_utc
    FROM walk AS w
    JOIN dwell_points AS p
      ON p.trip_id = w.trip_id
     AND p.stage_id = w.stage_id
     AND p.island_grp = w.island_grp
     AND p.rn = w.rn + 1
    CROSS JOIN LATERAL (
        SELECT 2.0 * {{ var("earth_radius_m") }} * ASIN(SQRT(LEAST(
            POWER(SIN(RADIANS(p.lat - w.anchor_lat) / 2.0), 2)
            + COS(RADIANS(w.anchor_lat)) * COS(RADIANS(p.lat))
              * POWER(SIN(RADIANS(p.lon - w.anchor_lon) / 2.0), 2),
            1.0
        ))) > 30.0 AS is_far
    ) AS moved
),
clusters AS (
    SELECT
        trip_id,
        stage_id,
        anchor_rn,
        COUNT(*) AS point_count,
        AVG(lat)::DOUBLE AS lat,
        AVG(lon)::DOUBLE AS lon,
        ARG_MIN(ts_utc, rn) AS started_at_utc,
        ARG_MAX(ts_utc, rn) AS ended_at_utc,
        (EPOCH_US(ARG_MAX(ts_utc, rn)) - EPOCH_US(ARG_MIN(ts_utc, rn))) / 1000000.0 AS duration_s
    FROM walk
    GROUP BY trip_id, stage_id, island_grp, anchor_rn
    HAVING COUNT(*) >= 2
       AND (EPOCH_US(ARG_MAX(ts_utc, rn)) - EPOCH_US(ARG_MIN(ts_utc, rn))) / 1000000.0 >= 180.0
),
local_hours AS (
    SELECT
        *,
        (
            (
                EXTRACT(HOUR FROM started_at_utc AT TIME ZONE 'UTC')::INTEGER
                + CAST(ROUND(lon / 15.0) AS INTEGER)
            ) % 24 + 24
        ) % 24 AS local_hour
    FROM clusters
)
SELECT
    stage_id || ':dwell:' || CAST(ROW_NUMBER() OVER (PARTITION BY stage_id ORDER BY anchor_rn ASC) AS VARCHAR) AS dwell_id,
    trip_id,
    stage_id,
    ROUND(lat, 6)::DOUBLE AS lat,
    ROUND(lon, 6)::DOUBLE AS lon,
    started_at_utc,
    ended_at_utc,
    ROUND(duration_s, 1)::DOUBLE AS duration_s,
    CASE
        WHEN duration_s >= 14400.0 THEN 'tent'
        WHEN duration_s >= 1800.0 AND (local_hour BETWEEN 11 AND 14 OR local_hour BETWEEN 18 AND 21) THEN 'meal'
        ELSE 'coffee'
    END AS suggested_icon
FROM local_hours

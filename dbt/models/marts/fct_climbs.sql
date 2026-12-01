-- depends_on: {{ ref('mart_stage_summary') }}
{% set build_id = var("summit_names_build_id", "") | replace("'", "''") if var("summit_names_path", "") | length > 0 else "" %}
{% set keep_stored = var("summit_names_keep_stored", false) %}
{% if is_incremental() %}
{% set stored_build_ids = adapter.get_columns_in_relation(this) | map(attribute='name') | list %}
{% set has_build_column = 'summit_names_build_id' in stored_build_ids %}
{% endif %}
{{
    config(
        materialized='incremental',
        on_schema_change='append_new_columns',
        unique_key='stage_id',
        incremental_strategy='delete+insert',
        pre_hook="{% if is_incremental() %} DELETE FROM {{ this }} WHERE stage_id NOT IN (SELECT stage_id FROM {{ ref('mart_stage_summary') }}) OR stage_id IN (SELECT stage_id FROM {{ ref('mart_stage_summary') }} WHERE _dbt_invocation_id = '{{ invocation_id }}'); {% endif %}"
    )
}}
WITH base AS (
    SELECT
        trip_id,
        stage_id,
        seq,
        segment_idx,
        lat,
        lon,
        elev_m,
        cum_dist_m,
        grade_pct,
        cum_dist_m - FIRST_VALUE(cum_dist_m) OVER (PARTITION BY trip_id, stage_id ORDER BY seq) AS rel_dist_m,
        LAG(segment_idx) OVER (PARTITION BY trip_id, stage_id ORDER BY seq) AS prev_seg,
        LAG(elev_m) OVER (PARTITION BY trip_id, stage_id ORDER BY seq) AS prev_elev_m
    FROM {{ ref('stg_telemetry_points') }}
    {% if is_incremental() %}
    WHERE stage_id IN (
        SELECT stage_id
        FROM {{ ref('mart_stage_summary') }}
        WHERE _dbt_invocation_id = '{{ invocation_id }}'
        {% if keep_stored %}
        {% elif has_build_column %}
        UNION
        SELECT stage_id
        FROM {{ this }}
        WHERE summit_names_build_id IS DISTINCT FROM NULLIF('{{ build_id }}', '')
        {% else %}
        UNION
        SELECT stage_id
        FROM {{ ref('mart_stage_summary') }}
        {% endif %}
    )
    {% endif %}
),
flagged AS (
    SELECT
        *,
        CASE
            WHEN prev_seg = segment_idx
                 AND elev_m IS NOT NULL
                 AND prev_elev_m IS NOT NULL
                 AND COALESCE(grade_pct, 0.0) >= 3.0
            THEN 1
            ELSE 0
        END AS is_climb_pt,
        CASE
            WHEN prev_seg = segment_idx AND elev_m IS NOT NULL AND prev_elev_m IS NOT NULL
            THEN GREATEST(elev_m - prev_elev_m, 0.0)
            ELSE 0.0
        END AS pos_elev_m
    FROM base
),
islands AS (
    SELECT
        *,
        SUM(CASE WHEN is_climb_pt = 0 THEN 1 ELSE 0 END) OVER (
            PARTITION BY trip_id, stage_id ORDER BY seq
        ) AS island_grp
    FROM flagged
),
climb_runs AS (
    SELECT
        trip_id,
        stage_id,
        island_grp,
        MIN(rel_dist_m)::DOUBLE AS start_dist_m,
        MAX(rel_dist_m)::DOUBLE AS end_dist_m,
        (MAX(rel_dist_m) - MIN(rel_dist_m))::DOUBLE AS distance_m,
        SUM(pos_elev_m)::DOUBLE AS elevation_gain_m,
        MAX(elev_m)::DOUBLE AS summit_elev_m,
        MAX(grade_pct)::DOUBLE AS max_grade_pct,
        ARG_MAX(lat, elev_m)::DOUBLE AS summit_lat,
        ARG_MAX(lon, elev_m)::DOUBLE AS summit_lon
    FROM islands
    WHERE is_climb_pt = 1
    GROUP BY trip_id, stage_id, island_grp
    HAVING (MAX(rel_dist_m) - MIN(rel_dist_m)) >= 500.0
       AND SUM(pos_elev_m) >= 30.0
),
scored AS (
    SELECT
        trip_id,
        stage_id,
        ROW_NUMBER() OVER (PARTITION BY stage_id ORDER BY start_dist_m ASC) AS climb_idx,
        start_dist_m,
        end_dist_m,
        distance_m,
        elevation_gain_m,
        summit_elev_m,
        summit_lat,
        summit_lon,
        (elevation_gain_m / NULLIF(distance_m, 0.0)) * 100.0 AS avg_grade_pct,
        COALESCE(max_grade_pct, (elevation_gain_m / NULLIF(distance_m, 0.0)) * 100.0) AS max_grade_pct,
        (distance_m / 1000.0) * POWER((elevation_gain_m / NULLIF(distance_m, 0.0)) * 100.0, 2) AS fiets_score
    FROM climb_runs
),
summit_names AS (
    {% if var("summit_names_path", "") | length > 0 %}
    SELECT osm_id, name, kind, lat, lon, ele_m
    FROM read_parquet('{{ var("summit_names_path") }}')
    WHERE name IS NOT NULL
      AND lat IS NOT NULL
      AND lon IS NOT NULL
      AND kind IN ('pass', 'saddle', 'peak')
    {% else %}
    SELECT
        CAST(NULL AS BIGINT) AS osm_id,
        CAST(NULL AS VARCHAR) AS name,
        CAST(NULL AS VARCHAR) AS kind,
        CAST(NULL AS DOUBLE) AS lat,
        CAST(NULL AS DOUBLE) AS lon,
        CAST(NULL AS DOUBLE) AS ele_m
    WHERE FALSE
    {% endif %}
),
track_segments AS (
    SELECT
        stage_id,
        rel_dist_m AS start_rel_m,
        COALESCE(
            CASE WHEN LEAD(segment_idx) OVER w = segment_idx THEN LEAD(rel_dist_m) OVER w END,
            rel_dist_m
        ) AS next_rel_m,
        lat AS start_lat,
        lon AS start_lon,
        COALESCE(
            CASE WHEN LEAD(segment_idx) OVER w = segment_idx THEN LEAD(lat) OVER w END,
            lat
        ) AS next_lat,
        COALESCE(
            CASE WHEN LEAD(segment_idx) OVER w = segment_idx THEN LEAD(lon) OVER w END,
            lon
        ) AS next_lon
    FROM base
    WINDOW w AS (PARTITION BY trip_id, stage_id ORDER BY seq)
),
climb_candidates AS (
    SELECT
        s.stage_id,
        s.climb_idx,
        s.start_dist_m,
        s.end_dist_m,
        s.summit_lat,
        s.summit_lon,
        f.osm_id,
        f.name,
        f.kind,
        CASE f.kind WHEN 'pass' THEN 0 WHEN 'saddle' THEN 1 ELSE 2 END AS kind_rank,
        f.lat AS f_lat,
        f.lon AS f_lon
    FROM scored AS s
    JOIN summit_names AS f
      ON f.lat BETWEEN s.summit_lat - {{ var("summit_name_candidate_radius_m") }} / (RADIANS(1.0) * {{ var("earth_radius_m") }}) * 1.01
                   AND s.summit_lat + {{ var("summit_name_candidate_radius_m") }} / (RADIANS(1.0) * {{ var("earth_radius_m") }}) * 1.01
     AND ABS(f.lon - s.summit_lon)
             <= {{ var("summit_name_candidate_radius_m") }}
                / (RADIANS(1.0) * {{ var("earth_radius_m") }} * GREATEST(COS(RADIANS(s.summit_lat)), 0.000001)) * 1.01
    WHERE 2.0 * {{ var("earth_radius_m") }} * ASIN(SQRT(LEAST(
            POWER(SIN(RADIANS(f.lat - s.summit_lat) / 2.0), 2)
            + COS(RADIANS(s.summit_lat)) * COS(RADIANS(f.lat))
              * POWER(SIN(RADIANS(f.lon - s.summit_lon) / 2.0), 2),
            1.0
        ))) <= {{ var("summit_name_candidate_radius_m") }}
      AND (
          f.kind <> 'peak'
          OR f.ele_m IS NULL
          OR ABS(f.ele_m - s.summit_elev_m) <= {{ var("summit_name_peak_elevation_tolerance_m") }}
      )
),
candidate_segments AS (
    SELECT
        c.stage_id,
        c.climb_idx,
        c.osm_id,
        c.name,
        c.kind_rank,
        c.summit_lat,
        c.summit_lon,
        c.f_lat,
        c.f_lon,
        g.start_lat,
        g.start_lon,
        g.next_lat,
        g.next_lon,
        CASE
            WHEN g.next_rel_m > c.end_dist_m + {{ var("summit_name_track_tail_m") }}
                 AND g.next_rel_m > g.start_rel_m
            THEN (c.end_dist_m + {{ var("summit_name_track_tail_m") }} - g.start_rel_m)
                 / (g.next_rel_m - g.start_rel_m)
            ELSE 1.0
        END AS clip
    FROM climb_candidates AS c
    JOIN track_segments AS g
      ON g.stage_id = c.stage_id
     AND g.next_rel_m >= c.start_dist_m
     AND g.start_rel_m < c.end_dist_m + {{ var("summit_name_track_tail_m") }}
),
segment_geometry AS (
    SELECT
        stage_id,
        climb_idx,
        osm_id,
        name,
        kind_rank,
        (f_lon - summit_lon) * RADIANS(1.0) * {{ var("earth_radius_m") }} * COS(RADIANS(summit_lat)) AS px,
        (f_lat - summit_lat) * RADIANS(1.0) * {{ var("earth_radius_m") }} AS py,
        (start_lon - summit_lon) * RADIANS(1.0) * {{ var("earth_radius_m") }} * COS(RADIANS(summit_lat)) AS sx,
        (start_lat - summit_lat) * RADIANS(1.0) * {{ var("earth_radius_m") }} AS sy,
        (start_lon + clip * (next_lon - start_lon) - summit_lon)
            * RADIANS(1.0) * {{ var("earth_radius_m") }} * COS(RADIANS(summit_lat)) AS ex,
        (start_lat + clip * (next_lat - start_lat) - summit_lat)
            * RADIANS(1.0) * {{ var("earth_radius_m") }} AS ey
    FROM candidate_segments
),
segment_projection AS (
    SELECT
        *,
        CASE
            WHEN (ex - sx) * (ex - sx) + (ey - sy) * (ey - sy) > 0.0
            THEN LEAST(GREATEST(
                ((px - sx) * (ex - sx) + (py - sy) * (ey - sy))
                / ((ex - sx) * (ex - sx) + (ey - sy) * (ey - sy)),
                0.0
            ), 1.0)
            ELSE 0.0
        END AS t
    FROM segment_geometry
),
track_distances AS (
    SELECT
        stage_id,
        climb_idx,
        osm_id,
        name,
        kind_rank,
        MIN(SQRT(
            POWER(px - (sx + t * (ex - sx)), 2) + POWER(py - (sy + t * (ey - sy)), 2)
        )) AS track_dist_m
    FROM segment_projection
    GROUP BY stage_id, climb_idx, osm_id, name, kind_rank
),
matched AS (
    SELECT
        stage_id,
        climb_idx,
        name AS summit_name,
        CASE kind_rank WHEN 0 THEN 'pass' WHEN 1 THEN 'saddle' ELSE 'peak' END AS summit_name_kind,
        ROW_NUMBER() OVER (
            PARTITION BY stage_id, climb_idx
            ORDER BY track_dist_m ASC, kind_rank ASC, osm_id ASC
        ) AS rn
    FROM track_distances
    WHERE track_dist_m <= {{ var("summit_name_track_radius_m") }}
)
SELECT
    s.stage_id || ':climb:' || CAST(s.climb_idx AS VARCHAR) AS climb_id,
    s.trip_id,
    s.stage_id,
    COALESCE(
        m.summit_name,
        'Climb ' || CAST(s.climb_idx AS VARCHAR) || ' (' || CAST(ROUND(s.summit_elev_m) AS VARCHAR) || 'm)'
    ) AS name,
    m.summit_name AS summit_name,
    m.summit_name_kind AS summit_name_kind,
    NULLIF('{{ build_id }}', '')::VARCHAR AS summit_names_build_id,
    CASE
        WHEN s.fiets_score >= 600.0 THEN 'HC'
        WHEN s.fiets_score >= 300.0 THEN 'Cat 1'
        WHEN s.fiets_score >= 150.0 THEN 'Cat 2'
        WHEN s.fiets_score >= 75.0 THEN 'Cat 3'
        ELSE 'Cat 4'
    END AS category,
    ROUND(s.start_dist_m, 1)::DOUBLE AS start_dist_m,
    ROUND(s.end_dist_m, 1)::DOUBLE AS end_dist_m,
    ROUND(s.distance_m, 1)::DOUBLE AS distance_m,
    ROUND(s.elevation_gain_m, 1)::DOUBLE AS elevation_gain_m,
    ROUND(s.avg_grade_pct, 2)::DOUBLE AS avg_grade_pct,
    ROUND(s.max_grade_pct, 2)::DOUBLE AS max_grade_pct,
    ROUND(s.fiets_score, 2)::DOUBLE AS fiets_score,
    ROUND(s.summit_lat, 6)::DOUBLE AS summit_lat,
    ROUND(s.summit_lon, 6)::DOUBLE AS summit_lon,
    ROUND(s.summit_elev_m, 1)::DOUBLE AS summit_elev_m
FROM scored AS s
LEFT JOIN matched AS m
  ON m.stage_id = s.stage_id AND m.climb_idx = s.climb_idx AND m.rn = 1

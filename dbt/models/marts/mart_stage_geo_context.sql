{{
    config(
        materialized='incremental',
        unique_key='stage_id',
        incremental_strategy='delete+insert',
        pre_hook="{% if is_incremental() %} DELETE FROM {{ this }} WHERE stage_id NOT IN (SELECT stage_id FROM {{ ref('mart_stage_summary') }}) OR stage_id IN (SELECT stage_id FROM {{ ref('mart_stage_summary') }} WHERE _dbt_invocation_id = '{{ invocation_id }}'); {% endif %}"
    )
}}
WITH target_stages AS (
    SELECT stage_id
    FROM {{ ref('mart_stage_summary') }}
    {% if is_incremental() %}
    WHERE _dbt_invocation_id = '{{ invocation_id }}'
    UNION
    SELECT m.stage_id
    FROM {{ ref('mart_stage_summary') }} AS m
    JOIN {{ this }} AS g ON g.stage_id = m.stage_id
    WHERE g.passes IS DISTINCT FROM COALESCE(
        (
            SELECT LIST(DISTINCT c.summit_name ORDER BY c.summit_name ASC)
            FROM {{ ref('fct_climbs') }} AS c
            WHERE c.stage_id = m.stage_id
              AND c.summit_name IS NOT NULL
              AND c.summit_name_kind IN ('pass', 'saddle')
        ),
        CAST([] AS VARCHAR[])
    )
    {% endif %}
),
stage_pts AS (
    SELECT
        trip_id,
        stage_id,
        lat,
        lon,
        ROW_NUMBER() OVER (PARTITION BY stage_id ORDER BY seq ASC) AS rn,
        COUNT(*) OVER (PARTITION BY stage_id) AS total_n
    FROM {{ ref('stg_telemetry_points') }}
    WHERE stage_id IN (SELECT stage_id FROM target_stages)
),
sampled AS (
    SELECT trip_id, stage_id, lat, lon
    FROM stage_pts
    WHERE total_n <= 200 OR (rn % GREATEST((total_n / 200)::BIGINT, 1)) = 1
),
countries_ref AS (
    SELECT name, min_lat, max_lat, min_lon, max_lon, geometry
    FROM read_parquet('{{ var("ref_data_dir", "../data/ref") }}/countries.parquet')
),
regions_ref AS (
    SELECT name, min_lat, max_lat, min_lon, max_lon, geometry
    FROM read_parquet('{{ var("ref_data_dir", "../data/ref") }}/admin_regions.parquet')
),
stage_countries AS (
    SELECT
        s.stage_id,
        LIST(DISTINCT c.name ORDER BY c.name ASC) AS countries
    FROM sampled AS s
    JOIN countries_ref AS c
      ON s.lat BETWEEN c.min_lat AND c.max_lat
     AND s.lon BETWEEN c.min_lon AND c.max_lon
     AND ST_Intersects(c.geometry, ST_Point(s.lon, s.lat))
    GROUP BY s.stage_id
),
stage_regions AS (
    SELECT
        s.stage_id,
        LIST(DISTINCT r.name ORDER BY r.name ASC) AS regions
    FROM sampled AS s
    JOIN regions_ref AS r
      ON s.lat BETWEEN r.min_lat AND r.max_lat
     AND s.lon BETWEEN r.min_lon AND r.max_lon
     AND ST_Intersects(r.geometry, ST_Point(s.lon, s.lat))
    GROUP BY s.stage_id
),
stage_passes AS (
    SELECT
        stage_id,
        LIST(DISTINCT summit_name ORDER BY summit_name ASC) AS passes
    FROM {{ ref('fct_climbs') }}
    WHERE summit_name IS NOT NULL
      AND summit_name_kind IN ('pass', 'saddle')
    GROUP BY stage_id
)
SELECT
    m.stage_id,
    m.trip_id,
    COALESCE(sc.countries, CAST([] AS VARCHAR[])) AS countries,
    sc.countries[1] AS primary_country,
    COALESCE(sr.regions, CAST([] AS VARCHAR[])) AS regions,
    COALESCE(sp.passes, CAST([] AS VARCHAR[])) AS passes
FROM {{ ref('mart_stage_summary') }} AS m
LEFT JOIN stage_countries AS sc ON sc.stage_id = m.stage_id
LEFT JOIN stage_regions AS sr ON sr.stage_id = m.stage_id
LEFT JOIN stage_passes AS sp ON sp.stage_id = m.stage_id
WHERE m.stage_id IN (SELECT stage_id FROM target_stages)

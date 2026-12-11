{{ config(materialized='table') }}
SELECT
    {{ var('gold_schema_version') }}::INTEGER AS schema_version,
    CAST(current_timestamp AS TIMESTAMP) AS built_at

"""Raw SQL statements used by the render worker queue and lease code."""

from __future__ import annotations

NOTIFY_RENDER_JOB_SQL = """
SELECT pg_notify('render_job_events', %(payload)s);
"""

CLAIM_JOB_SQL = """
WITH candidate AS (
    SELECT id
    FROM render_jobs
    WHERE COALESCE(render_backend, 'local') = 'local'
      AND (
        status = 'queued'
        OR (
            status = 'running'
            AND COALESCE(is_chunked, FALSE) = FALSE
            AND lease_expires_at < NOW()
        )
    )
      AND attempt_count < %(max_attempts)s
    ORDER BY created_at ASC
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
UPDATE render_jobs rj
SET status = 'running',
    progress_pct = 0,
    attempt_count = rj.attempt_count + 1,
    lease_expires_at = NOW() + make_interval(secs => %(lease_seconds)s),
    updated_at = NOW()
FROM candidate
WHERE rj.id = candidate.id
RETURNING rj.id, rj.project_id, rj.owner_user_id, rj.spec_json, rj.attempt_count;
"""

REAP_EXHAUSTED_SQL = """
UPDATE render_jobs
SET status = 'failed',
    lease_expires_at = NULL,
    error_message = COALESCE(
        error_message,
        'Render job exceeded maximum retry attempts after lease expiration'
    ),
    updated_at = NOW()
WHERE COALESCE(render_backend, 'local') = 'local'
  AND status = 'running'
  AND COALESCE(is_chunked, FALSE) = FALSE
  AND lease_expires_at < NOW()
  AND attempt_count >= %(max_attempts)s
RETURNING id, progress_pct, project_id;
"""

JOB_COST_METRICS_SQL = """
SELECT
    GREATEST(
        0,
        FLOOR(EXTRACT(EPOCH FROM (NOW() - COALESCE(MIN(c.created_at), rj.created_at))) * 1000)
    )::BIGINT AS elapsed_ms,
    GREATEST(COUNT(c.id), 1)::INTEGER AS chunk_count
FROM render_jobs rj
LEFT JOIN render_job_chunks c ON c.render_job_id = rj.id
WHERE rj.id = %(job_id)s
GROUP BY rj.id, rj.created_at;
"""

HEARTBEAT_SQL = """
UPDATE render_jobs
SET progress_pct = GREATEST(progress_pct, %(progress_pct)s),
    lease_expires_at = NOW() + make_interval(secs => %(lease_seconds)s),
    updated_at = NOW()
WHERE id = %(job_id)s
  AND status = 'running'
  AND attempt_count = %(attempt_count)s
RETURNING status, progress_pct;
"""

UPDATE_CHUNKED_PROGRESS_SQL = """
UPDATE render_jobs
SET progress_pct = GREATEST(progress_pct, %(progress_pct)s),
    updated_at = NOW()
WHERE id = %(job_id)s
  AND status = 'running'
RETURNING status, progress_pct;
"""

CHECK_STATUS_SQL = """
SELECT status
FROM render_jobs
WHERE id = %(job_id)s;
"""

LOAD_JOB_SQL = """
SELECT id, project_id, owner_user_id, spec_json, attempt_count, status
FROM render_jobs
WHERE id = %(job_id)s;
"""

MARK_SUCCEEDED_SQL = """
UPDATE render_jobs
SET status = 'succeeded',
    progress_pct = 100,
    lease_expires_at = NULL,
    output_object_key = %(output_object_key)s,
    thumbnail_key = %(thumbnail_key)s,
    expires_at = %(expires_at)s,
    error_message = NULL,
    updated_at = NOW()
WHERE id = %(job_id)s
  AND status = 'running'
  AND attempt_count = %(attempt_count)s
RETURNING id;
"""

MARK_FAILED_SQL = """
UPDATE render_jobs
SET status = CASE
        WHEN attempt_count >= %(max_attempts)s OR %(fatal)s THEN 'failed'
        ELSE 'queued'
    END,
    progress_pct = CASE
        WHEN attempt_count >= %(max_attempts)s OR %(fatal)s THEN progress_pct
        ELSE 0
    END,
    lease_expires_at = NULL,
    error_message = %(error_message)s,
    updated_at = NOW()
WHERE id = %(job_id)s
  AND status = 'running'
  AND attempt_count = %(attempt_count)s
RETURNING status, progress_pct;
"""

MARK_JOB_CHUNKED_SQL = """
UPDATE render_jobs
SET is_chunked = TRUE,
    total_frames = %(total_frames)s,
    lease_expires_at = NULL,
    updated_at = NOW()
WHERE id = %(job_id)s
  AND status = 'running'
  AND attempt_count = %(attempt_count)s
RETURNING id;
"""

FAIL_CHUNKED_JOB_SQL = """
UPDATE render_jobs
SET status = 'failed',
    lease_expires_at = NULL,
    error_message = %(error_message)s,
    updated_at = NOW()
WHERE id = %(job_id)s
  AND status = 'running'
RETURNING id, owner_user_id, project_id, progress_pct;
"""

INSERT_CHUNK_SQL = """
INSERT INTO render_job_chunks (
    id, render_job_id, chunk_index, start_frame, end_frame,
    preroll_frames, status, attempt_count, created_at, updated_at
)
VALUES (
    %(id)s, %(render_job_id)s, %(chunk_index)s, %(start_frame)s, %(end_frame)s,
    %(preroll_frames)s, 'queued', 0, NOW(), NOW()
)
ON CONFLICT (render_job_id, chunk_index) DO NOTHING;
"""

REAP_EXHAUSTED_CHUNKS_SQL = """
UPDATE render_job_chunks
SET status = 'failed',
    lease_expires_at = NULL,
    error_message = COALESCE(
        error_message,
        'Render chunk exceeded maximum retry attempts after lease expiration'
    ),
    updated_at = NOW()
WHERE status = 'running'
  AND lease_expires_at < NOW()
  AND attempt_count >= %(max_attempts)s
RETURNING id, render_job_id, chunk_index;
"""

CLAIM_CHUNK_SQL = """
WITH candidate AS (
    SELECT c.id
    FROM render_job_chunks c
    JOIN render_jobs rj ON rj.id = c.render_job_id
    WHERE rj.status = 'running'
      AND (
          c.status = 'queued'
          OR (c.status = 'running' AND c.lease_expires_at < NOW())
      )
      AND c.attempt_count < %(max_attempts)s
    ORDER BY rj.created_at ASC, c.chunk_index ASC
    FOR UPDATE OF c SKIP LOCKED
    LIMIT 1
)
UPDATE render_job_chunks c
SET status = 'running',
    attempt_count = c.attempt_count + 1,
    lease_expires_at = NOW() + make_interval(secs => %(lease_seconds)s),
    updated_at = NOW()
FROM candidate
WHERE c.id = candidate.id
RETURNING c.id, c.render_job_id, c.chunk_index, c.start_frame, c.end_frame,
          c.preroll_frames, c.attempt_count;
"""

CLAIM_CHUNK_FOR_JOB_SQL = """
WITH candidate AS (
    SELECT c.id
    FROM render_job_chunks c
    JOIN render_jobs rj ON rj.id = c.render_job_id
    WHERE c.render_job_id = %(job_id)s
      AND rj.status = 'running'
      AND (
          c.status = 'queued'
          OR (c.status = 'running' AND c.lease_expires_at < NOW())
      )
      AND c.attempt_count < %(max_attempts)s
    ORDER BY c.chunk_index ASC
    FOR UPDATE OF c SKIP LOCKED
    LIMIT 1
)
UPDATE render_job_chunks c
SET status = 'running',
    attempt_count = c.attempt_count + 1,
    lease_expires_at = NOW() + make_interval(secs => %(lease_seconds)s),
    updated_at = NOW()
FROM candidate
WHERE c.id = candidate.id
RETURNING c.id, c.render_job_id, c.chunk_index, c.start_frame, c.end_frame,
          c.preroll_frames, c.attempt_count;
"""

CHUNK_HEARTBEAT_SQL = """
UPDATE render_job_chunks
SET lease_expires_at = NOW() + make_interval(secs => %(lease_seconds)s),
    updated_at = NOW()
WHERE id = %(chunk_id)s
  AND status = 'running'
  AND attempt_count = %(attempt_count)s
RETURNING status;
"""

MARK_CHUNK_SUCCEEDED_SQL = """
UPDATE render_job_chunks
SET status = 'succeeded',
    lease_expires_at = NULL,
    chunk_object_key = %(chunk_object_key)s,
    error_message = NULL,
    updated_at = NOW()
WHERE id = %(chunk_id)s
  AND status = 'running'
  AND attempt_count = %(attempt_count)s
RETURNING render_job_id;
"""

MARK_CHUNK_FAILED_SQL = """
UPDATE render_job_chunks
SET status = CASE
        WHEN attempt_count >= %(max_attempts)s OR %(fatal)s THEN 'failed'
        ELSE 'queued'
    END,
    lease_expires_at = NULL,
    error_message = %(error_message)s,
    updated_at = NOW()
WHERE id = %(chunk_id)s
  AND status = 'running'
  AND attempt_count = %(attempt_count)s
RETURNING status;
"""

CANCEL_REMAINING_CHUNKS_SQL = """
UPDATE render_job_chunks
SET status = 'cancelled',
    lease_expires_at = NULL,
    updated_at = NOW()
WHERE render_job_id = %(job_id)s
  AND status IN ('queued', 'running');
"""

CHUNK_PROGRESS_SUMMARY_SQL = """
SELECT
    COUNT(*)::INTEGER AS total_chunks,
    COUNT(*) FILTER (WHERE status = 'succeeded')::INTEGER AS succeeded_chunks
FROM render_job_chunks
WHERE render_job_id = %(job_id)s;
"""

CLAIM_READY_FINALIZE_SQL = """
WITH ready_job AS (
    SELECT rj.id
    FROM render_jobs rj
    WHERE rj.status = 'running'
      AND rj.is_chunked = TRUE
      AND (rj.lease_expires_at IS NULL OR rj.lease_expires_at < NOW())
      AND NOT EXISTS (
          SELECT 1
          FROM render_job_chunks c
          WHERE c.render_job_id = rj.id
            AND c.status != 'succeeded'
      )
      AND EXISTS (
          SELECT 1
          FROM render_job_chunks c
          WHERE c.render_job_id = rj.id
      )
    ORDER BY rj.created_at ASC
    FOR UPDATE OF rj SKIP LOCKED
    LIMIT 1
)
UPDATE render_jobs rj
SET lease_expires_at = NOW() + make_interval(secs => %(lease_seconds)s),
    progress_pct = GREATEST(rj.progress_pct, 96),
    updated_at = NOW()
FROM ready_job
WHERE rj.id = ready_job.id
RETURNING rj.id, rj.project_id, rj.owner_user_id, rj.spec_json, rj.attempt_count;
"""

CLAIM_SPECIFIC_FINALIZE_SQL = """
WITH ready_job AS (
    SELECT rj.id
    FROM render_jobs rj
    WHERE rj.id = %(job_id)s
      AND rj.status = 'running'
      AND rj.is_chunked = TRUE
      AND (rj.lease_expires_at IS NULL OR rj.lease_expires_at < NOW())
      AND NOT EXISTS (
          SELECT 1
          FROM render_job_chunks c
          WHERE c.render_job_id = rj.id
            AND c.status != 'succeeded'
      )
      AND EXISTS (
          SELECT 1
          FROM render_job_chunks c
          WHERE c.render_job_id = rj.id
      )
    FOR UPDATE OF rj SKIP LOCKED
)
UPDATE render_jobs rj
SET lease_expires_at = NOW() + make_interval(secs => %(lease_seconds)s),
    progress_pct = GREATEST(rj.progress_pct, 96),
    updated_at = NOW()
FROM ready_job
WHERE rj.id = ready_job.id
RETURNING rj.id, rj.project_id, rj.owner_user_id, rj.spec_json, rj.attempt_count;
"""

LOAD_SUCCEEDED_CHUNKS_SQL = """
SELECT chunk_index, start_frame, end_frame, chunk_object_key
FROM render_job_chunks
WHERE render_job_id = %(job_id)s
  AND status = 'succeeded'
ORDER BY chunk_index ASC;
"""

LOAD_PROJECT_SQL = """
SELECT title
FROM projects
WHERE id = %(project_id)s;
"""

LOAD_STAGES_SQL = """
SELECT
    id,
    project_id,
    name,
    stage_order,
    day_index,
    trim_start_s,
    trim_end_s,
    silver_object_key,
    distance_m,
    elevation_gain_m,
    moving_seconds,
    elapsed_seconds,
    has_timestamps,
    activity_type
FROM stages
WHERE project_id = %(project_id)s
ORDER BY stage_order ASC;
"""

LOAD_PROJECT_PHOTOS_SQL = """
SELECT
    id,
    project_id,
    thumb_object_key,
    width,
    height,
    caption,
    taken_at_utc,
    lat,
    lon,
    matched_lat,
    matched_lon,
    matched_progress,
    match_method,
    object_key
FROM project_photos
WHERE project_id = %(project_id)s
  AND enabled = TRUE
ORDER BY taken_at_utc ASC NULLS LAST, created_at ASC;
"""

INSERT_AUDIT_EVENT_SQL = """
INSERT INTO audit_events (user_id, project_id, event_type, metadata_json)
VALUES (%(user_id)s, %(project_id)s, %(event_type)s, %(metadata_json)s::jsonb);
"""

REFUND_JOB_CREDITS_SQL = """
INSERT INTO credit_ledger_entries (
    id, user_id, delta, entry_type, render_job_id, idempotency_key, note
)
SELECT
    %(entry_id)s,
    rj.owner_user_id,
    rj.credits_charged,
    'render_refund',
    rj.id,
    %(idempotency_key)s,
    %(note)s
FROM render_jobs rj
WHERE rj.id = %(job_id)s AND rj.credits_charged > 0
ON CONFLICT (idempotency_key) DO NOTHING;
"""

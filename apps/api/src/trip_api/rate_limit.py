"""Database-backed fixed-window rate limiter."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from trip_api.db import RateLimitRecord, get_isolated_engine


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _open_rate_limit_session(db: Session) -> Session:
    bind = db.get_bind()
    engine = bind.engine if isinstance(bind, Connection) else bind
    return Session(
        bind=get_isolated_engine(engine), autoflush=False, autocommit=False, expire_on_commit=False
    )


def check_rate_limit(
    db: Session,
    *,
    bucket_key: str,
    limit: int,
    window_seconds: int,
    cost: int = 1,
) -> None:
    """Enforce a persistent database-backed rate limit for a bucket key.

    The counter is written through a separate session so the caller's transaction is untouched.
    """
    if cost < 1:
        raise ValueError("cost must be >= 1")
    if limit <= 0 or window_seconds <= 0:
        return

    now = datetime.now(UTC)
    retry_after: int | None = None

    with _open_rate_limit_session(db) as rl_db:
        is_postgres = rl_db.get_bind().dialect.name == "postgresql"

        stmt = select(RateLimitRecord).where(RateLimitRecord.bucket_key == bucket_key)
        if is_postgres:
            stmt = stmt.with_for_update()

        record = rl_db.scalar(stmt)
        if record is None:
            if cost > limit:
                retry_after = window_seconds
                rl_db.rollback()
            elif is_postgres:
                insert_stmt = (
                    pg_insert(RateLimitRecord)
                    .values(
                        bucket_key=bucket_key,
                        window_start=now,
                        request_count=cost,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(index_elements=[RateLimitRecord.bucket_key])
                    .returning(RateLimitRecord.bucket_key)
                )
                if rl_db.scalar(insert_stmt) is not None:
                    rl_db.commit()
                    return
                record = rl_db.scalar(stmt)
                if record is None:
                    rl_db.rollback()
                    raise RuntimeError("Rate limit record missing after insert conflict")
            else:
                record = RateLimitRecord(
                    bucket_key=bucket_key,
                    window_start=now,
                    request_count=cost,
                    updated_at=now,
                )
                rl_db.add(record)
                try:
                    rl_db.commit()
                    return
                except IntegrityError:
                    rl_db.rollback()
                    record = rl_db.scalar(stmt)
                    if record is None:
                        raise

        if retry_after is None and record is not None:
            window_start = _ensure_utc(record.window_start)
            elapsed = (now - window_start).total_seconds()
            if elapsed >= window_seconds:
                if cost > limit:
                    retry_after = window_seconds
                    rl_db.rollback()
                else:
                    record.window_start = now
                    record.request_count = cost
                    record.updated_at = now
                    rl_db.commit()
                    return
            elif record.request_count + cost > limit:
                retry_after = max(1, int(window_seconds - elapsed))
                rl_db.rollback()
            else:
                record.request_count += cost
                record.updated_at = now
                rl_db.commit()
                return

    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

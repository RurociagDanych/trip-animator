"""Backfilling existing user stages into the Vault."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

import polars as pl
from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_object_store import ObjectStore

from trip_api.db import (
    Project,
    Stage,
    VaultActivity,
    VaultSyncState,
)
from trip_api.services import materialize_silver_parquet
from trip_api.vault.geometry import prepare_vault_geometry_from_dataframe
from trip_api.vault.mirror import mirror_stage_to_vault
from trip_api.vault.state import bump_user_vault_version
from trip_api.vault.tiles import recompute_user_chronological_new_tiles
from trip_api.vault.types import (
    PreparedStageVaultGeometry,
)

logger = logging.getLogger(__name__)


def backfill_user_stages_to_vault(
    db: Session,
    store: ObjectStore,
    user_id: uuid.UUID,
) -> dict[str, int]:
    """Idempotently mirror unlinked user `Stage` rows into `vault_activities` lock-free."""
    stages = list(
        db.scalars(
            select(Stage)
            .join(Project, Stage.project_id == Project.id)
            .where(Project.owner_user_id == user_id)
            .order_by(Stage.created_at.asc(), Stage.id.asc())
        ).all()
    )

    scanned_stages = len(stages)
    skipped_stages = 0
    failed_stages = 0
    prepared_items: list[tuple[uuid.UUID, PreparedStageVaultGeometry]] = []

    existing_vault_ids = set(
        db.scalars(select(VaultActivity.id).where(VaultActivity.user_id == user_id)).all()
    )

    # Phase 1: Read Silver Parquets from ObjectStore outside any DB write lock.
    for st in stages:
        if any(
            warning.get("code") == "vault_canonical_excluded_split_segment"
            for warning in (st.warnings_json or [])
            if isinstance(warning, dict)
        ):
            skipped_stages += 1
            continue
        if st.vault_activity_id is not None and st.vault_activity_id in existing_vault_ids:
            skipped_stages += 1
            continue
        if st.trim_start_s is not None or st.trim_end_s is not None:
            skipped_stages += 1
            continue
        try:
            with materialize_silver_parquet(store, st) as parquet_path:
                df = pl.read_parquet(parquet_path)
            geom = prepare_vault_geometry_from_dataframe(df)
            prepared_items.append((st.id, geom))
        except Exception as exc:
            logger.warning("Failed preparing Vault geometry for stage %s: %s", st.id, exc)
            failed_stages += 1

    mirrored_stages = 0
    linked_stages = 0
    now_utc = datetime.now(UTC)
    for stage_id, geom in prepared_items:
        stage_row = db.get(Stage, stage_id)
        if stage_row is None:
            continue
        existed_before = (
            stage_row.strava_activity_id is not None
            and db.scalar(
                select(VaultActivity.id).where(
                    VaultActivity.user_id == user_id,
                    VaultActivity.source_provider == "strava",
                    VaultActivity.external_activity_id == str(stage_row.strava_activity_id),
                )
            )
            is not None
        )
        mirror_stage_to_vault(
            db,
            user_id=user_id,
            stage=stage_row,
            geometry=geom,
            recompute_new_tiles=False,
            now=now_utc,
        )
        linked_stages += 1
        if not existed_before:
            mirrored_stages += 1

    if linked_stages > 0:
        recompute_user_chronological_new_tiles(db, user_id)
        vault_version = bump_user_vault_version(db, user_id)
        db.commit()
    else:
        state = db.scalar(
            select(VaultSyncState).where(
                VaultSyncState.user_id == user_id,
                VaultSyncState.provider == "strava",
            )
        )
        vault_version = int(state.vault_version) if state is not None else 1

    return {
        "scanned_stages": scanned_stages,
        "mirrored_stages": mirrored_stages,
        "linked_stages": linked_stages,
        "skipped_stages": skipped_stages,
        "failed_stages": failed_stages,
        "vault_version": vault_version,
    }

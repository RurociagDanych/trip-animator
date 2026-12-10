"""Z14 explorer tile indexing for Vault activities."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from trip_telemetry.tiles import (
    compute_chronological_new_tile_counts,
    tile_key,
)

from trip_api.db import (
    VaultActivity,
    VaultActivityTile,
)
from trip_api.vault.types import (
    VAULT_EXPLORER_ZOOM,
)

logger = logging.getLogger(__name__)


def _replace_activity_z14_tiles(
    db: Session,
    *,
    vault_activity_id: uuid.UUID,
    user_id: uuid.UUID,
    tiles: Sequence[tuple[int, int]] | set[tuple[int, int]] | frozenset[tuple[int, int]],
) -> int:
    db.execute(
        delete(VaultActivityTile).where(
            VaultActivityTile.vault_activity_id == vault_activity_id,
            VaultActivityTile.zoom == VAULT_EXPLORER_ZOOM,
        )
    )
    unique_tiles = sorted(set(tiles))
    if unique_tiles:
        db.add_all(
            [
                VaultActivityTile(
                    vault_activity_id=vault_activity_id,
                    zoom=VAULT_EXPLORER_ZOOM,
                    tile_x=tx,
                    tile_y=ty,
                    user_id=user_id,
                    tile_key=tile_key(VAULT_EXPLORER_ZOOM, tx, ty),
                )
                for tx, ty in unique_tiles
            ]
        )
    return len(unique_tiles)


def recompute_user_chronological_new_tiles(
    db: Session,
    user_id: uuid.UUID,
) -> int:
    """Recompute chronological first-visit `new_tiles_z14_count` ordered by (started_at, id)."""
    db.flush()
    activities = list(
        db.scalars(
            select(VaultActivity)
            .where(VaultActivity.user_id == user_id)
            .order_by(VaultActivity.started_at.asc(), VaultActivity.id.asc())
        ).all()
    )
    if not activities:
        return 0

    tile_rows = db.execute(
        select(VaultActivityTile.vault_activity_id, VaultActivityTile.tile_key).where(
            VaultActivityTile.user_id == user_id,
            VaultActivityTile.zoom == VAULT_EXPLORER_ZOOM,
        )
    ).all()
    tiles_by_activity: dict[uuid.UUID, list[int]] = {}
    for act_id, t_key in tile_rows:
        tiles_by_activity.setdefault(act_id, []).append(int(t_key))

    ordered_input = [(act.id, tiles_by_activity.get(act.id, ())) for act in activities]
    counts = compute_chronological_new_tile_counts(ordered_input)

    updated = 0
    for act in activities:
        next_count = int(counts.get(act.id, 0))
        if act.new_tiles_z14_count != next_count:
            act.new_tiles_z14_count = next_count
            updated += 1
    db.flush()
    return updated

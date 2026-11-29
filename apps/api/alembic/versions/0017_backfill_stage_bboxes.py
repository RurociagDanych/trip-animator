"""Backfill NULL stage bounding boxes from the linked vault activity.

Stages built from a library activity through the standalone source path were
stored without a bounding box although their tracks have GPS. Only stages with all four
fields empty are filled, so a partly set box is never mixed with the activity's box.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017_backfill_stage_bboxes"
down_revision: str | Sequence[str] | None = "0016_weather_cache_and_sync_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UPGRADE_SQL = """
UPDATE stages SET
  min_lat = (SELECT v.min_lat FROM vault_activities v WHERE v.id = stages.vault_activity_id),
  max_lat = (SELECT v.max_lat FROM vault_activities v WHERE v.id = stages.vault_activity_id),
  min_lon = (SELECT v.min_lon FROM vault_activities v WHERE v.id = stages.vault_activity_id),
  max_lon = (SELECT v.max_lon FROM vault_activities v WHERE v.id = stages.vault_activity_id)
WHERE min_lat IS NULL
  AND max_lat IS NULL
  AND min_lon IS NULL
  AND max_lon IS NULL
  AND vault_activity_id IN (
    SELECT v.id FROM vault_activities v
    WHERE v.min_lat IS NOT NULL
      AND v.max_lat IS NOT NULL
      AND v.min_lon IS NOT NULL
      AND v.max_lon IS NOT NULL
  )
"""


def upgrade() -> None:
    op.execute(_UPGRADE_SQL)


def downgrade() -> None:
    """Do nothing: the filled boxes are correct data and cannot be told apart from original ones."""

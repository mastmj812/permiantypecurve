"""pdp_monthly_forecasts.excluded — per-well exclusion from the drop.

The PDP tab's monthly source lets the engineer keep a well out of the
v2 package. Locks and engineer-set parameters need no column: they live
per stream inside ``streams``.

Revision ID: 0037_pdp_monthly_excluded
Revises: 0036_pdp_monthly_forecasts
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0037_pdp_monthly_excluded"
down_revision: str | Sequence[str] | None = "0036_pdp_monthly_forecasts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # IF NOT EXISTS: the column was added by hand on the dev database while
    # the review screen was being checked; the migration must still apply.
    op.execute(
        "ALTER TABLE pdp_monthly_forecasts "
        "ADD COLUMN IF NOT EXISTS excluded boolean NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.drop_column("pdp_monthly_forecasts", "excluded")

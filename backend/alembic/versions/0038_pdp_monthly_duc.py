"""pdp_monthly_forecasts.duc — a DUC's type-curve assignment.

A drilled, uncompleted interest well has no decline to forecast. The
engineer assigns it one of the drop's zone curves; the v2 package then
carries it as a ``status = duc`` row keyed to that curve.

Revision ID: 0038_pdp_monthly_duc
Revises: 0037_pdp_monthly_excluded
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0038_pdp_monthly_duc"
down_revision: str | Sequence[str] | None = "0037_pdp_monthly_excluded"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # IF NOT EXISTS: the column was added by hand on the dev database while
    # the DUC rows were being checked; the migration must still apply.
    op.execute("ALTER TABLE pdp_monthly_forecasts ADD COLUMN IF NOT EXISTS duc jsonb")


def downgrade() -> None:
    op.drop_column("pdp_monthly_forecasts", "duc")

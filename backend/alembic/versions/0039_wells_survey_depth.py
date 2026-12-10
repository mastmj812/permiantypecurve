"""wells: survey landing depth, planned-survey flag, tag source.

The Inspect gun-barrel plots the depth the warehouse tag rule judges on
(the median survey TVD along the lateral) and marks the wells whose depth
is a header value, a round-100 permit depth or a planned survey. Display
only: ``tvd_ft`` is unchanged and remains what forecasts and exports read.

Revision ID: 0039_wells_survey_depth
Revises: 0038_pdp_monthly_duc
Create Date: 2026-12-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0039_wells_survey_depth"
down_revision: str | Sequence[str] | None = "0038_pdp_monthly_duc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("wells", sa.Column("lat_tvd_p50_ft", sa.Float(), nullable=True))
    op.add_column("wells", sa.Column("directional_survey_is_planned", sa.Boolean(), nullable=True))
    op.add_column(
        "wells", sa.Column("formation_blueox_source", sa.String(length=32), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("wells", "formation_blueox_source")
    op.drop_column("wells", "directional_survey_is_planned")
    op.drop_column("wells", "lat_tvd_p50_ft")

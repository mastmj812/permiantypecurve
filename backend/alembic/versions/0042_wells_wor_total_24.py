"""wells.wor_total_24: total water / total oil over months 1-24 (display only).

Passthrough of ``curated.water_data_quality.wor_total_24`` (engineering_db sql/41 v3, live 2026-12-28): the sum of water
over the sum of oil across months 1-24 on production, counting only months with oil > 0 and water > 0. It is the number
BOX and deal-intake cap their water analogs on (15). Here it is SHOWN on the type-curve wells page beside the per-stream
water switch so the engineer can see it when deciding. Nothing is filtered or excluded by it, so no index.

NULL until the next well-header sync fills it.

Revision ID: 0042_wells_wor_total_24
Revises: 0041_tc_stream_membership
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0042_wells_wor_total_24"
down_revision: str | Sequence[str] | None = "0041_tc_stream_membership"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("wells", sa.Column("wor_total_24", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("wells", "wor_total_24")

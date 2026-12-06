"""deal_land_packages — Land's <Deal>_land.gpkg stored on the deal.

The Blue Ox v2 engineering drop keys locations to the unit_id of Land's
`units` layer; the file is stored once at kickoff and read at export.
See app.db.models.deal_land_packages.

Revision ID: 0035_deal_land_packages
Revises: 0034_blueox_exports
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0035_deal_land_packages"
down_revision: str | Sequence[str] | None = "0034_blueox_exports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "deal_land_packages",
        sa.Column(
            "deal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "deals.id", ondelete="CASCADE", name="fk_deal_land_packages_deal_id_deals"
            ),
            primary_key=True,
        ),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("summary", postgresql.JSONB(), nullable=False),
        sa.Column(
            "uploaded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("uploaded_by", sa.String(255)),
    )


def downgrade() -> None:
    op.drop_table("deal_land_packages")

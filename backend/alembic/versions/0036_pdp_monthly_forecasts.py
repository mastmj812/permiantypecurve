"""pdp_monthly_forecasts — deal-scoped PDP forecasts from public monthly data.

One row per (deal, well in Land's well_interests): a forecast or a skip
with its reason. See app.db.models.pdp_monthly and
app.forecasting.pdp_monthly.

Revision ID: 0036_pdp_monthly_forecasts
Revises: 0035_deal_land_packages
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0036_pdp_monthly_forecasts"
down_revision: str | Sequence[str] | None = "0035_deal_land_packages"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pdp_monthly_forecasts",
        sa.Column(
            "deal_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "deals.id", ondelete="CASCADE", name="fk_pdp_monthly_forecasts_deal_id_deals"
            ),
            primary_key=True,
        ),
        sa.Column("api10", sa.String(10), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("skip_reason", sa.String(255)),
        sa.Column("data_through", sa.Date()),
        sa.Column("first_prod", sa.Date()),
        sa.Column("streams", postgresql.JSONB(), nullable=False),
        sa.Column("remaining", postgresql.JSONB(), nullable=False),
        sa.Column("flags", postgresql.JSONB(), nullable=False),
        sa.Column("nri", sa.Float()),
        sa.Column("wi", sa.Float()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("pdp_monthly_forecasts")

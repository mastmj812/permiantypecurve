"""tag_review_items: the formation-tag review queue.

Flagged wells from the warehouse neighbour screen, with the reviewer's
verdict. Display and record only: no tag is changed from this table.

Revision ID: 0040_tag_review_items
Revises: 0039_wells_survey_depth
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0040_tag_review_items"
down_revision: str | Sequence[str] | None = "0039_wells_survey_depth"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tag_review_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("batch", sa.String(length=64), nullable=False),
        sa.Column("item", sa.Integer(), nullable=False),
        sa.Column("api10", sa.String(length=10), nullable=False),
        sa.Column("well_name", sa.String(length=255), nullable=True),
        sa.Column("basin", sa.String(length=32), nullable=True),
        sa.Column("county", sa.String(length=64), nullable=True),
        sa.Column("flag_class", sa.String(length=64), nullable=True),
        sa.Column("current_tag", sa.String(length=32), nullable=True),
        sa.Column("proposed", sa.String(length=32), nullable=True),
        sa.Column("runner_up", sa.String(length=32), nullable=True),
        sa.Column("depth_ft", sa.Float(), nullable=True),
        sa.Column("depth_source", sa.String(length=32), nullable=True),
        sa.Column("band_med_ft", sa.Float(), nullable=True),
        sa.Column("delta_ft", sa.Float(), nullable=True),
        sa.Column("margin_ft", sa.Float(), nullable=True),
        sa.Column("witnesses", sa.Integer(), nullable=True),
        sa.Column(
            "neighbour_api10s",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "source_row",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("verdict", sa.String(length=16), nullable=True),
        sa.Column("verdict_bench", sa.String(length=32), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.String(length=255), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("batch", "api10", name="uq_tag_review_batch_api10"),
    )
    op.create_index("ix_tag_review_items_batch", "tag_review_items", ["batch"])


def downgrade() -> None:
    op.drop_index("ix_tag_review_items_batch", table_name="tag_review_items")
    op.drop_table("tag_review_items")

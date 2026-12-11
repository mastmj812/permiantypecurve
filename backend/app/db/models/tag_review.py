"""Formation-tag review queue.

One row per flagged well of an uploaded ``review_queue.csv`` (written by
engineering_db ``scripts.tag_neighbor_screen``). The reviewer opens the
well with its neighbours in the Inspect gun-barrel and records a verdict
here. Nothing in this table changes a tag: the verdicts leave anduin as a
CSV that the warehouse's seed builder reads, and a seed load is its own
explicit step there.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TagReviewItem(Base):
    __tablename__ = "tag_review_items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    batch: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    item: Mapped[int] = mapped_column(Integer, nullable=False)
    api10: Mapped[str] = mapped_column(String(10), nullable=False)
    well_name: Mapped[str | None] = mapped_column(String(255))
    basin: Mapped[str | None] = mapped_column(String(32))
    county: Mapped[str | None] = mapped_column(String(64))
    flag_class: Mapped[str | None] = mapped_column(String(64))
    current_tag: Mapped[str | None] = mapped_column(String(32))
    proposed: Mapped[str | None] = mapped_column(String(32))
    runner_up: Mapped[str | None] = mapped_column(String(32))
    depth_ft: Mapped[float | None] = mapped_column(Float)
    depth_source: Mapped[str | None] = mapped_column(String(32))
    band_med_ft: Mapped[float | None] = mapped_column(Float)
    delta_ft: Mapped[float | None] = mapped_column(Float)
    margin_ft: Mapped[float | None] = mapped_column(Float)
    witnesses: Mapped[int | None] = mapped_column(Integer)
    neighbour_api10s: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # The uploaded row verbatim (every column the screen wrote).
    source_row: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    # agree | reject | bench | suspect_tvd; NULL = undecided.
    verdict: Mapped[str | None] = mapped_column(String(16))
    verdict_bench: Mapped[str | None] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(String(255))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("batch", "api10", name="uq_tag_review_batch_api10"),)

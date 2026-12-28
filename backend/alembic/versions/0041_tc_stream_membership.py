"""type_curves.stream_membership: which cohort wells feed gas / water, and stream-only wells.

Per-stream well membership (docs/per-stream-membership/DESIGN.md). ``{}`` = every cohort well feeds every stream, which
is how every curve computed before this column. Shape, per stream (gas / water only):

    {"excluded": {api10: {"code", "note", "at"}}, "extra": {api10: {"at"}}, "source": "manual" | "ratio_cohort"}

BACKFILL: a curve saved with a separate ratio cohort (``series.ratio_cohorts[stream].api10s``, anduin #99: deal-intake
screen curves) gets the equivalent block, so its stream members are exactly that list: cohort wells not on the list
become ``excluded`` (code ``other``, note ``ratio cohort``), listed wells outside the cohort become ``extra``. Marked
``source = "ratio_cohort"``, which keeps the old behaviour of such a cohort (dropped if the stream leaves ratio mode).
The saved ``series`` is not touched: no curve's numbers change in this migration.

Revision ID: 0041_tc_stream_membership
Revises: 0040_tag_review_items
Create Date: 2026-12-28
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0041_tc_stream_membership"
down_revision: str | Sequence[str] | None = "0040_tag_review_items"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL_AT = "2026-12-28T00:00:00+00:00"


def backfill_membership(
    included: Sequence[str], ratio_cohorts: dict[str, Any] | None
) -> dict[str, Any]:
    """The membership equivalent to a saved ``series.ratio_cohorts`` block. Self-contained on purpose (a migration must
    not follow later edits to app code); a test holds it equal to app.type_curves.stream_membership.from_ratio_cohort."""
    inc = [str(a) for a in included or []]
    inc_set = set(inc)
    out: dict[str, Any] = {}
    for stream, block in (ratio_cohorts or {}).items():
        if stream not in ("gas", "water"):
            continue
        listed: dict[str, None] = {}
        for a in (block or {}).get("api10s") or []:
            listed.setdefault(str(a), None)
        if not listed:
            continue
        excluded = {
            a: {"code": "other", "note": "ratio cohort", "at": BACKFILL_AT}
            for a in inc
            if a not in listed
        }
        extra = {a: {"at": BACKFILL_AT} for a in listed if a not in inc_set}
        # kept even when the list equals the cohort: the stream is still fitted as a ratio cohort
        out[stream] = {"excluded": excluded, "extra": extra, "source": "ratio_cohort"}
    return out


def upgrade() -> None:
    op.add_column(
        "type_curves",
        sa.Column(
            "stream_membership", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
    )
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, included_api10s, series -> 'ratio_cohorts' FROM type_curves WHERE series ? 'ratio_cohorts'"
        )
    ).fetchall()
    for tc_id, included, cohorts in rows:
        mem = backfill_membership(included or [], cohorts if isinstance(cohorts, dict) else None)
        if mem:
            conn.execute(
                sa.text(
                    "UPDATE type_curves SET stream_membership = CAST(:m AS jsonb) WHERE id = :i"
                ),
                {"m": json.dumps(mem), "i": tc_id},
            )


def downgrade() -> None:
    op.drop_column("type_curves", "stream_membership")

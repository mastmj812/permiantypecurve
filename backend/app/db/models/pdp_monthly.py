"""Deal-scoped PDP forecasts from public monthly production.

One row per (deal, well) for every well Land lists in ``well_interests``:
either a forecast (``status`` producing / shut_in / inactive, per-stream
parameters in ``streams``) or a skip with its reason (``status`` =
``skipped``). Method: ``app/forecasting/pdp_monthly.py``. Like
``pdp_forecasts`` this is deliberately NOT the global ``forecasts``
table, which feeds type-curve cohorts.

Review state (the PDP tab's monthly source): ``excluded`` keeps a well
out of the drop; a stream's ``locked`` flag and engineer-set (``manual``)
parameters live inside ``streams``. A re-run refits everything else and
carries those three over.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, String, false, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PdpMonthlyForecast(Base):
    __tablename__ = "pdp_monthly_forecasts"

    deal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("deals.id", ondelete="CASCADE"), primary_key=True
    )
    api10: Mapped[str] = mapped_column(String(10), primary_key=True)
    # producing | shut_in | inactive | skipped
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    skip_reason: Mapped[str | None] = mapped_column(String(255))
    data_through: Mapped[date | None] = mapped_column(Date)  # first day of the last reported month
    first_prod: Mapped[date | None] = mapped_column(Date)
    # {stream: StreamForecast.to_json()} — fitted params + anchor ratio.
    streams: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # {stream: remaining volume} = the sum of the forecast months.
    remaining: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    flags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    # Land's well_interests at run time (sums over the well's rows).
    nri: Mapped[float | None] = mapped_column(Float)
    wi: Mapped[float | None] = mapped_column(Float)
    # A DUC's type-curve assignment (the engineer's): {"zone_name",
    # "producing_lateral_ft", "drilled_lateral_ft", "til_month"}. NULL =
    # none. Used only while the well is a DUC (skip_reason says so).
    duc: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Engineer's call: the well stays out of the drop (it is still refitted).
    excluded: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

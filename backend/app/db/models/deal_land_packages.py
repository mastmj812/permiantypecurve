"""Land's package for a deal — the ``<Deal>_land.gpkg`` Land delivers at
kickoff (Blue Ox v2 handoff), stored whole.

One row per deal; a new upload replaces it. The v2 engineering drop
(``exports/blueox_gpkg``) keys every location to the ``unit_id`` of this
file's ``units`` layer (``exports/blueox_gpkg_context``). The file is
kept as delivered rather than parsed into rows because later steps read
more of it (``well_interests`` scopes the PDP forecasts) and because the
drop must be reproducible against exactly the file Land sent
(``sha256``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, LargeBinary, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DealLandPackage(Base):
    __tablename__ = "deal_land_packages"

    deal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("deals.id", ondelete="CASCADE"), primary_key=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)
    # exports.blueox_gpkg_context.land_package_summary at upload time.
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    uploaded_by: Mapped[str | None] = mapped_column(String(255))

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, false, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.enum_helpers import pg_enum


class NormalizationBasis(str, enum.Enum):
    PER_LATERAL_FT = "per_lateral_ft"
    PER_PROPPANT_LB = "per_proppant_lb"
    PER_WELL = "per_well"


class AlignmentMethod(str, enum.Enum):
    PEAK_MONTH = "peak_month"
    FIRST_PROD_MONTH = "first_prod_month"
    # Peak-aligned with ramp lookback: every well's peak sits at the
    # cohort-median ramp length M, with its own ramp occupying the
    # months before. Decline statistics are peak-synchronized (no
    # staggered-peak smearing of qi/Di) while the panel still carries
    # real ramp months for economics / facility planning.
    PEAK_RAMP = "peak_ramp"


class TypeCurve(Base):
    """A saved type curve aggregation. Populated in step 6.

    `series` is the full per-month P10/P25/P50/P75/P90/mean + well-count
    breakdown for oil/gas/water, snapshotted at save time so a recompute
    on changing inputs doesn't silently mutate saved versions.
    """

    __tablename__ = "type_curves"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)

    filter_spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # Cohort membership, api10-keyed as of the cutover (migration 0010).
    # Saved type curves built pre-cutover were truncated rather than
    # backfilled — the user opted for a clean slate over migration-time
    # api14 -> api10 transform complexity.
    included_api10s: Mapped[list[str]] = mapped_column(ARRAY(String(10)), nullable=False)

    normalization_basis: Mapped[NormalizationBasis] = mapped_column(
        pg_enum(NormalizationBasis, name="normalization_basis"), nullable=False
    )
    alignment_method: Mapped[AlignmentMethod] = mapped_column(
        pg_enum(AlignmentMethod, name="alignment_method"), nullable=False
    )

    series: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Self-ref pointer: "save as new version of X" sets version_of = X.id.
    version_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("type_curves.id", ondelete="SET NULL")
    )

    # Optional deal grouping. A deal owns 0..N curves; deleting a deal
    # un-assigns its curves (ON DELETE SET NULL) rather than cascading.
    deal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("deals.id", ondelete="SET NULL"), index=True
    )

    # Stale flag flipped by Phase 2 when overrides / globals / membership
    # change after the last aggregation, signalling that ``series`` no
    # longer reflects current inputs. Phase 1 reads only.
    is_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())

    # Per-TC forecast overrides keyed by ``{api10: {stream: payload}}``.
    # (Pre-cutover this was api14-keyed; migration 0010 truncated and
    # the format is now api10-keyed.) Payload mirrors the forecasts-
    # table fit + derived columns (params/qi/Di/b/Df/eur/fit_r2/
    # manual_override/...) so the read path can hand it to existing
    # components unchanged. resolve_forecast() falls back to the global
    # forecasts row when a stream is missing here.
    forecast_overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    # Geologic risking: per-stream scalar multipliers ``{oil?, gas?,
    # water?}``; absent key = 1.0 (unrisked). Applied at the read/export
    # boundary (app/type_curves/risking.py) — ``series`` stays the clean
    # technical fit, so reaggregation preserves the multiplier and the
    # TweakPanel round-trip can never double-risk. Setting it does NOT
    # flip ``is_stale``.
    risk_multipliers: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    # Per-stream well membership (app/type_curves/stream_membership.py;
    # docs/per-stream-membership/DESIGN.md). Gas / water only:
    #   {stream: {"excluded": {api10: {code, note, at}},   # cohort wells that do NOT feed the stream
    #             "extra":    {api10: {at}},               # wells outside the cohort that feed it only
    #             "source":   "manual" | "ratio_cohort"}}
    # {} = every cohort well feeds every stream. Written only by an
    # engineer's request (manual only: nothing is ever switched off by
    # a rule). Editing it flips ``is_stale``; ``series`` changes on
    # reaggregate. Rides version saves and cohort edits (see the module).
    stream_membership: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    # Type-well build-up provenance — the RAW funnel inputs recorded at
    # save time; the cull waterfall is derived read-side from these
    # (app/type_curves/buildup.py), never stored. Shape (version 2):
    #   {version, recorded_at,
    #    aoi: {polygons: [{geometry: GeoJSON Polygon, kind: lasso|box,
    #                      drawn_at, area_sq_mi}]},
    #    formations: [...],            # universe formation scope
    #    formations_source: draw|inferred,  # v2: "draw" = the filter
    #               # panel's formations at draw time (client-sent);
    #               # "inferred" = derived from included wells (v1 rule)
    #    filter_snapshot: {FilterSpec},# cull criteria at Aggregate time
    #    selection_events: [...],      # narrative of how the cohort was built
    #    universe: {computed_at, well_count, wells: [{api10, name, operator,
    #               formation, first_prod_date, lateral_ft, status}]},
    #    partition: {cutoff_months, short: [...], no_peak: [...]},
    #    exclusions: {api10: {code, note, at}},
    #    manual_exclusions: {api10: {code, note, at}},  # v2: coded map-
    #               # curation removals; attribute the not_selected stage
    #    post_save_removals: [{api10, code, note, at}],
    #    post_save_additions: [{api10, at}]}
    # v1 rows lack formations_source/manual_exclusions — readers .get()
    # both, so old curves render identically.
    # {} = provenance not recorded (pre-0026 curve); exports degrade
    # gracefully rather than fabricating a cull history.
    provenance: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

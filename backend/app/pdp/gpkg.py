"""PDP forecasts for the Blue Ox v2 drop (``<Deal>_eng.gpkg``).

Glue only, like ``app.pdp.export``: the deal's persisted ``pdp_forecasts``
(method of record: ``app/forecasting/daily.py``, seller VDR daily data)
are put on a monthly grid and handed to the pure writer as a
:class:`app.exports.blueox_gpkg.PdpBlock`. Nothing is fitted here.

What differs from the PDP workbook (``exports/blueox_pdp``):

* **Forecast months only.** Month 1 is the first full calendar month
  after each well's last reported day; the seller's actuals are never
  written, and the days between the last report and that month are not
  in the file (the receiver slices forward to its own effective date).
  No effective date is needed.
* **Per well, not per group**, keyed by api10; ownership comes from
  Land's ``well_interests``.
* **Length** = through the month of the well's technical horizon (first
  production + 50 yr), capped at 600 months. The catalog's remaining
  EUR is the sum of the months written.

Volumes are calendar-month, gross 8/8ths: producing-day model rate x
per-well uptime, so ``downtime_applied`` is true on every row. A stream
with no forecast row is zeros for oil / gas and NULL for water.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Deal, PdpForecast, VdrDailyProduction, Well
from app.exports.blueox import InventoryRow
from app.exports.blueox_gpkg import VALID_BASINS, PdpBlock, PdpForecastWell
from app.exports.blueox_pdp import FORECAST_METHOD, PDP_STREAMS
from app.forecasting import daily
from app.pdp.export import PdpExportError, build_well, month_starts
from app.pdp.service import SELLER_PDNP_CATEGORY, PdpConfig, load_daily

MAX_MONTHS = 600
VOLUME_SOURCE = "seller_daily"
VOLUME_BASIS = (
    "calendar-month gross 8/8ths wellhead; producing-day model rate x per-well uptime "
    "(downtime_applied = 1); forecast months only, month 1 = the first full month after each "
    "well's last reported day; volumes stop at first production + 50 yr (raw technical, no "
    "economic limit)"
)
WATER_BASIS = "forecast fitted on seller-measured daily water (VDR), not Novi's TX allocation"
_STATE_BY_API_PREFIX = {"42": "TX", "30": "NM"}


@dataclass(frozen=True)
class PdpSummary:
    """What the deal's PDP tab holds, for the drop screen."""

    n_wells: int
    n_streams: int
    n_locked: int
    data_through: date | None
    vdr_id: str | None


def summary(session: Session, deal: Deal) -> PdpSummary:
    rows = session.execute(
        select(PdpForecast.api10, PdpForecast.locked, PdpForecast.data_through).where(
            PdpForecast.deal_id == deal.id
        )
    ).all()
    return PdpSummary(
        n_wells=len({r[0] for r in rows}),
        n_streams=len(rows),
        n_locked=sum(1 for r in rows if r[1]),
        data_through=max((r[2] for r in rows), default=None),
        vdr_id=(deal.pdp_config or {}).get("vdr_id"),
    )


def next_month(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def forecast_months(data_through: date, horizon: date) -> list[date]:
    """Month starts from the first full month after ``data_through``
    through the horizon's month — at least one, at most 600."""
    first = next_month(data_through)
    n = (horizon.year - first.year) * 12 + (horizon.month - first.month) + 1
    return month_starts(first, max(1, min(MAX_MONTHS, n)))


def _status(oil_method: str | None, seller_category: str | None) -> str:
    if oil_method == "shut_in":
        return "shut_in"
    return "pdnp" if seller_category == SELLER_PDNP_CATEGORY else "producing"


def assemble_block(
    session: Session,
    deal: Deal,
    cfg: PdpConfig,
    context: Mapping[str, tuple[str, InventoryRow]] | None = None,
) -> PdpBlock:
    """Every well with a PDP forecast on the deal -> :class:`PdpBlock`.
    ``context`` = api10 -> (Land unit_id, the drop's display row) for
    wells the drop already carries as context: their unit link and
    gunbarrel offset ride along. Raises :class:`PdpExportError` when the
    deal has no forecasts or a forecast well cannot be keyed (not in the
    wells table, or no Blue Ox basin)."""
    rows = list(
        session.execute(select(PdpForecast).where(PdpForecast.deal_id == deal.id)).scalars()
    )
    if not rows:
        raise PdpExportError("no PDP forecasts for this deal — sync and run the forecast first")
    by_well: dict[str, dict[str, PdpForecast]] = defaultdict(dict)
    for r in rows:
        by_well[r.api10][r.stream.value] = r
    seller = {
        a: (name, cat)
        for a, name, cat in session.execute(
            select(
                VdrDailyProduction.api10,
                func.max(VdrDailyProduction.well_name),
                func.max(VdrDailyProduction.reserve_category),
            )
            .where(VdrDailyProduction.vdr_id == cfg.vdr_id)
            .group_by(VdrDailyProduction.api10)
        ).all()
    }
    headers = {
        w[0]: w
        for w in session.execute(
            select(
                Well.api10,
                Well.name,
                Well.operator,
                Well.basin_blueox,
                Well.formation_blueox,
                Well.county,
                Well.tvd_ft,
                Well.lateral_ft,
                func.ST_X(Well.sh_geom),
                func.ST_Y(Well.sh_geom),
                func.ST_AsText(Well.wellstick),
            ).where(Well.api10.in_(sorted(by_well)))
        ).all()
    }
    problems: list[str] = []
    wells: list[PdpForecastWell] = []
    shut_in: list[str] = []
    for api10, streams in sorted(by_well.items()):
        hdr = headers.get(api10)
        if hdr is None:
            problems.append(f"{api10}: not in the wells table (no basin or bench)")
            continue
        if hdr[3] not in VALID_BASINS:
            problems.append(f"{api10}: Blue Ox basin {hdr[3]!r} is not delaware or midland")
            continue
        raw = load_daily(session, cfg.vdr_id, api10)
        if raw.empty:
            problems.append(f"{api10}: no synced daily production — sync the data room")
            continue
        prep = daily.prepare_daily(raw)
        data_through = prep["prod_date"].max().date()
        any_row = next(iter(streams.values()))
        first_prod = date.fromisoformat(
            any_row.diagnostics.get("first_prod", prep["prod_date"].min().date().isoformat())
        )
        horizon = daily.horizon_end(
            first_prod, float(any_row.diagnostics.get("horizon_years", 50.0))
        )
        months = forecast_months(data_through, horizon)
        seller_name, seller_cat = seller.get(api10, (None, None))
        name = str(seller_name or hdr[1] or api10)
        built = build_well(api10, name, streams, raw, months)
        status = _status(built.methods.get("oil"), seller_cat)
        if status == "shut_in":
            shut_in.append(name)
        unit_id, inv = (context or {}).get(api10, (None, None))
        wells.append(
            PdpForecastWell(
                api10=api10,
                well_name=name,
                operator=str(hdr[2] or "(unknown)"),
                basin=str(hdr[3]),
                bench=str(hdr[4] or "(unmapped)"),
                forecast_start_month=months[0].strftime("%Y-%m"),
                oil_bbl=built.volumes["oil"],
                gas_mcf=built.volumes["gas"],
                water_bbl=built.volumes["water"] if built.methods.get("water") != "none" else None,
                status=status,
                data_through_month=data_through.strftime("%Y-%m"),
                volume_source=VOLUME_SOURCE,
                downtime_applied=True,
                unit_id=unit_id,
                county=hdr[5],
                state=_STATE_BY_API_PREFIX.get(api10[:2]),
                landing_tvd_ft=hdr[6],
                producing_lateral_ft=hdr[7],
                drilled_lateral_ft=inv.drilled_lateral_ft if inv is not None else None,
                gunbarrel_offset_ft=inv.gunbarrel_offset_ft if inv is not None else None,
                gunbarrel_offset_b_ft=inv.gunbarrel_offset_b_ft if inv is not None else None,
                lateral_azimuth_deg=inv.lateral_azimuth_deg if inv is not None else None,
                surface_lon=hdr[8],
                surface_lat=hdr[9],
                heel_lon=inv.heel_a_lon if inv is not None else None,
                heel_lat=inv.heel_a_lat if inv is not None else None,
                toe_lon=inv.toe_a_lon if inv is not None else None,
                toe_lat=inv.toe_a_lat if inv is not None else None,
                wellstick_wkt=hdr[10],
            )
        )
    if problems:
        raise PdpExportError("PDP forecasts cannot be keyed: " + "; ".join(problems))
    fit_stamp = max(r.updated_at for r in rows)
    manifest: list[tuple[str, Any]] = [
        ("pdp_forecast_wells", len(wells)),
        (
            "pdp_forecast_source",
            f"anduin pdp_forecasts on seller VDR daily production ({cfg.vdr_id}), "
            f"as of {fit_stamp:%Y-%m-%d %H:%M} UTC",
        ),
        ("pdp_forecast_method", FORECAST_METHOD),
        ("pdp_volume_basis", VOLUME_BASIS),
        ("pdp_water_basis", WATER_BASIS),
        ("pdp_data_through", max(r.data_through for r in rows).isoformat()),
        (
            "pdp_review_status",
            f"{sum(1 for r in rows if r.locked)} of {len(rows)} well-streams locked",
        ),
        ("pdp_shut_in_wells", "; ".join(sorted(shut_in)) or "none"),
        ("pdp_streams", ", ".join(PDP_STREAMS)),
    ]
    return PdpBlock(wells=tuple(wells), manifest=tuple((k, str(v)) for k, v in manifest))

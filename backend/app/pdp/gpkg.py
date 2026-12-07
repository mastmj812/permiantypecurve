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

Two sources feed one block. A well forecast from seller DAILY data
(``pdp_forecasts``) always wins; every other interest well comes from
the MONTHLY method (``pdp_monthly_forecasts``,
``app.forecasting.pdp_monthly``): fit shape scaled to the trailing
six-month calendar-day rate, so downtime is in the level and
``downtime_applied`` is true there too. Each row says which
(``volume_source`` = ``seller_daily`` | ``public_monthly``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Deal, PdpForecast, PdpMonthlyForecast, VdrDailyProduction, Well
from app.exports.blueox import InventoryRow
from app.exports.blueox_gpkg import VALID_BASINS, PdpBlock, PdpForecastWell
from app.exports.blueox_pdp import FORECAST_METHOD, PDP_STREAMS
from app.forecasting import daily
from app.forecasting import pdp_monthly as monthly_method
from app.pdp.export import PdpExportError, build_well, month_starts
from app.pdp.monthly import SKIP_DUC
from app.pdp.service import SELLER_PDNP_CATEGORY, PdpConfig, PdpConfigError, load_daily

MAX_MONTHS = 600
VOLUME_SOURCE = "seller_daily"
VOLUME_BASIS = (
    "calendar-month gross 8/8ths wellhead; producing-day model rate x per-well uptime "
    "(downtime_applied = 1); forecast months only, month 1 = the first full month after each "
    "well's last reported day; volumes stop at first production + 50 yr (raw technical, no "
    "economic limit)"
)
WATER_BASIS = "forecast fitted on seller-measured daily water (VDR), not Novi's TX allocation"
MONTHLY_SOURCE = "public_monthly"
MONTHLY_METHOD = (
    "standard monthly fit per stream (calendar-day rates, each stream on its own peak, modified "
    "hyperbolic) scaled to the reported volume of the trailing 6 reported months; a portfolio "
    "method, unbiased in total, wide per well (Summit 12-month hold-out, 374 wells: -2.5 % gross, "
    "per-well P10-P90 0.58-1.56)"
)
MONTHLY_VOLUME_BASIS = (
    "calendar-month gross 8/8ths wellhead; routine downtime is in the level (downtime_applied = "
    "1); forecast months only, month 1 = the month after the well's last reported month; exact "
    "monthly integrals through first production + 50 yr (raw technical, no economic limit)"
)
MONTHLY_WATER_BASIS = (
    "forecast on the reported monthly water of every well that has it, by the same method as oil "
    "and gas. Reported water is not always a meter: most Texas public water is a vendor "
    "calculation (a fixed ratio to another stream), so on those wells the volume is of the right "
    "order but its month-to-month shape is not measured"
)
_STATE_BY_API_PREFIX = {"42": "TX", "30": "NM"}


@dataclass(frozen=True)
class PdpSummary:
    """What the deal's PDP tab holds, for the drop screen."""

    n_wells: int
    n_streams: int
    n_locked: int
    data_through: date | None
    vdr_id: str | None
    n_monthly_wells: int = 0  # forecast from public monthly data (not skipped)
    n_monthly_skipped: int = 0
    monthly_data_through: date | None = None
    n_monthly_signed: int = 0  # every stream locked
    n_monthly_manual: int = 0  # at least one engineer-set stream
    n_monthly_excluded: int = 0  # kept out of the drop by the engineer
    n_ducs: int = 0  # DUC interest wells
    n_ducs_assigned: int = 0  # ... with a type curve assigned (and not excluded)


def summary(session: Session, deal: Deal) -> PdpSummary:
    rows = session.execute(
        select(PdpForecast.api10, PdpForecast.locked, PdpForecast.data_through).where(
            PdpForecast.deal_id == deal.id
        )
    ).all()
    daily_apis = {r[0] for r in rows}
    monthly = session.execute(
        select(
            PdpMonthlyForecast.api10,
            PdpMonthlyForecast.status,
            PdpMonthlyForecast.data_through,
            PdpMonthlyForecast.excluded,
            PdpMonthlyForecast.streams,
            PdpMonthlyForecast.skip_reason,
            PdpMonthlyForecast.duc,
        ).where(PdpMonthlyForecast.deal_id == deal.id)
    ).all()
    ducs = [m for m in monthly if m[1] == "skipped" and m[5] == SKIP_DUC]
    fc = [m for m in monthly if m[1] != "skipped" and m[0] not in daily_apis]
    live = [m for m in fc if not m[3]]

    def _all_locked(streams: Any) -> bool:
        return bool(streams) and all(v.get("locked") for v in streams.values())

    def _any_manual(streams: Any) -> bool:
        return any(
            v.get("method") == monthly_method.METHOD_MANUAL for v in (streams or {}).values()
        )

    return PdpSummary(
        n_wells=len(daily_apis),
        n_streams=len(rows),
        n_locked=sum(1 for r in rows if r[1]),
        data_through=max((r[2] for r in rows), default=None),
        vdr_id=(deal.pdp_config or {}).get("vdr_id"),
        n_monthly_wells=len(live),
        n_monthly_skipped=sum(1 for m in monthly if m[1] == "skipped"),
        monthly_data_through=max((m[2] for m in live if m[2] is not None), default=None),
        n_monthly_signed=sum(1 for m in live if _all_locked(m[4])),
        n_monthly_manual=sum(1 for m in live if _any_manual(m[4])),
        n_monthly_excluded=len(fc) - len(live),
        n_ducs=len(ducs),
        n_ducs_assigned=sum(1 for m in ducs if m[6] and not m[3]),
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


def _headers(session: Session, api10s: list[str]) -> dict[str, Any]:
    return {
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
            ).where(Well.api10.in_(api10s))
        ).all()
    }


def _well(
    api10: str,
    hdr: Any,
    name: str,
    ctx: tuple[str, InventoryRow] | None,
    *,
    months: list[date],
    oil: list[float],
    gas: list[float],
    water: list[float] | None,
    status: str,
    data_through: date,
    volume_source: str,
) -> PdpForecastWell:
    unit_id, inv = ctx if ctx is not None else (None, None)
    return PdpForecastWell(
        api10=api10,
        well_name=name,
        operator=str(hdr[2] or "(unknown)"),
        basin=str(hdr[3]),
        bench=str(hdr[4] or "(unmapped)"),
        forecast_start_month=months[0].strftime("%Y-%m"),
        oil_bbl=oil,
        gas_mcf=gas,
        water_bbl=water,
        status=status,
        data_through_month=data_through.strftime("%Y-%m"),
        volume_source=volume_source,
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


def _daily_wells(
    session: Session,
    deal: Deal,
    rows: list[PdpForecast],
    context: Mapping[str, tuple[str, InventoryRow]],
) -> tuple[list[PdpForecastWell], list[tuple[str, Any]]]:
    try:
        cfg = PdpConfig.from_deal(deal)
    except PdpConfigError as exc:
        raise PdpExportError(str(exc)) from exc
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
    headers = _headers(session, sorted(by_well))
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
        wells.append(
            _well(
                api10,
                hdr,
                name,
                context.get(api10),
                months=months,
                oil=built.volumes["oil"],
                gas=built.volumes["gas"],
                water=built.volumes["water"] if built.methods.get("water") != "none" else None,
                status=status,
                data_through=data_through,
                volume_source=VOLUME_SOURCE,
            )
        )
    if problems:
        raise PdpExportError("PDP forecasts cannot be keyed: " + "; ".join(problems))
    fit_stamp = max(r.updated_at for r in rows)
    manifest: list[tuple[str, Any]] = [
        ("pdp_daily_wells", len(wells)),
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
    return wells, manifest


def _monthly_wells(
    session: Session,
    deal: Deal,
    context: Mapping[str, tuple[str, InventoryRow]],
    exclude: set[str],
) -> tuple[list[PdpForecastWell], list[tuple[str, Any]]]:
    all_rows = list(
        session.execute(
            select(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id)
        ).scalars()
    )
    forecast = [r for r in all_rows if r.status != "skipped" and r.api10 not in exclude]
    rows = [r for r in forecast if not r.excluded]
    if not rows:
        return [], []
    headers = _headers(session, sorted(r.api10 for r in rows))
    wells: list[PdpForecastWell] = []
    problems: list[str] = []
    for r in sorted(rows, key=lambda x: x.api10):
        hdr = headers.get(r.api10)
        if hdr is None or hdr[3] not in VALID_BASINS or r.data_through is None:
            problems.append(f"{r.api10}: cannot be keyed (wells table / basin) — re-run")
            continue
        streams = {
            s: monthly_method.StreamForecast.from_json(raw) for s, raw in (r.streams or {}).items()
        }
        n = monthly_method.forecast_month_count(r.data_through, r.first_prod or r.data_through)
        months = month_starts(next_month(r.data_through), n)

        def vols(stream: str, _s: Any = streams, _d: date = r.data_through, _n: int = n) -> Any:
            sf = _s.get(stream)
            return monthly_method.stream_volumes(sf, _d, _n) if sf is not None else None

        water = streams.get("water")
        wells.append(
            _well(
                r.api10,
                hdr,
                str(hdr[1] or r.api10),
                context.get(r.api10),
                months=months,
                oil=vols("oil") or [0.0] * n,
                gas=vols("gas") or [0.0] * n,
                water=vols("water") if water is not None and water.forecasts else None,
                status=r.status,
                data_through=r.data_through,
                volume_source=MONTHLY_SOURCE,
            )
        )
    if problems:
        raise PdpExportError("monthly PDP forecasts: " + "; ".join(problems))
    stamp = max(r.created_at for r in rows)
    skipped = [r for r in all_rows if r.status == "skipped"]
    manifest: list[tuple[str, Any]] = [
        ("pdp_monthly_wells", len(wells)),
        (
            "pdp_monthly_source",
            f"anduin pdp_monthly_forecasts on warehouse monthly production, run {stamp:%Y-%m-%d}",
        ),
        ("pdp_monthly_method", MONTHLY_METHOD),
        ("pdp_monthly_volume_basis", MONTHLY_VOLUME_BASIS),
        ("pdp_monthly_water_basis", _monthly_water_basis(session, rows)),
        (
            "pdp_monthly_data_through",
            max(r.data_through for r in rows if r.data_through).strftime("%Y-%m"),
        ),
        (
            "pdp_monthly_zero_forecast_wells",
            sum(1 for r in rows if r.status in ("shut_in", "inactive")),
        ),
        ("pdp_monthly_interest_wells_not_forecast", len(skipped)),
        ("pdp_monthly_review_status", _monthly_review_status(rows, len(forecast) - len(rows))),
    ]
    return wells, manifest


def _monthly_water_basis(session: Session, rows: list[PdpMonthlyForecast]) -> str:
    """The basis text plus how many written wells fall in each water class."""

    def has_water(r: PdpMonthlyForecast) -> bool:
        raw = (r.streams or {}).get("water")
        return raw is not None and monthly_method.StreamForecast.from_json(raw).forecasts

    with_water = [r.api10 for r in rows if has_water(r)]
    sources = (
        {
            r[0]: r[1]
            for r in session.execute(
                select(Well.api10, Well.water_source).where(Well.api10.in_(with_water))
            ).all()
        }
        if with_water
        else {}
    )
    counts: dict[str, int] = {}
    for a in with_water:
        key = str(sources.get(a) or "unclassified")
        counts[key] = counts.get(key, 0) + 1
    order = ("measured", "calculated", "indeterminate", "insufficient", "unclassified")
    split = ", ".join(f"{counts[k]} {k}" for k in order if counts.get(k))
    return (
        f"{MONTHLY_WATER_BASIS}. Wells with a water forecast: {len(with_water)} of {len(rows)}"
        f"{f' ({split})' if split else ''}; the other {len(rows) - len(with_water)} have NULL water "
        "(no reported water, or none in the trailing months)"
    )


def _monthly_review_status(rows: list[PdpMonthlyForecast], n_excluded: int) -> str:
    def raws(r: PdpMonthlyForecast) -> list[Any]:
        return list((r.streams or {}).values())

    signed = sum(1 for r in rows if raws(r) and all(v.get("locked") for v in raws(r)))
    manual = sum(
        1 for r in rows if any(v.get("method") == monthly_method.METHOD_MANUAL for v in raws(r))
    )
    if not (signed or manual or n_excluded):
        return "machine forecast, not reviewed per well"
    return (
        f"{signed} of {len(rows)} wells signed off by the engineer; {manual} with engineer-set "
        f"parameters on at least one stream (no anchor ratio); {n_excluded} forecast wells left "
        "out by the engineer; the rest are machine forecasts"
    )


DUC_BASIS = (
    "drilled, uncompleted interest wells: no monthly volumes; each row names one of this drop's "
    "curves (curve_id), assigned by the engineer, with its producing and drilled lateral. "
    "forecast_start_month is the stated TIL month when there is one, else the export month "
    "(a placeholder, not a schedule)"
)


def _duc_wells(
    session: Session,
    deal: Deal,
    context: Mapping[str, tuple[str, InventoryRow]],
    exclude: set[str],
    export_month: str,
    duc_units: Mapping[str, str],
) -> tuple[list[PdpForecastWell], list[tuple[str, Any]]]:
    """DUC interest wells with a curve assigned -> curve-keyed rows."""
    rows = [
        r
        for r in session.execute(
            select(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id)
        ).scalars()
        if r.status == "skipped" and r.skip_reason == SKIP_DUC and r.api10 not in exclude
    ]
    assigned = [r for r in rows if r.duc and not r.excluded]
    if not rows:
        return [], []
    headers = _headers(session, sorted(r.api10 for r in assigned)) if assigned else {}
    wells: list[PdpForecastWell] = []
    problems: list[str] = []
    for r in sorted(assigned, key=lambda x: x.api10):
        hdr = headers.get(r.api10)
        duc = r.duc or {}
        if hdr is None or hdr[3] not in VALID_BASINS:
            problems.append(f"{r.api10}: cannot be keyed (wells table / basin)")
            continue
        til = duc.get("til_month") or None
        base = _well(
            r.api10,
            hdr,
            str(hdr[1] or r.api10),
            context.get(r.api10),
            months=[date.fromisoformat(f"{til or export_month}-01")],
            oil=[],
            gas=[],
            water=None,
            status="duc",
            data_through=date.fromisoformat(f"{export_month}-01"),
            volume_source=MONTHLY_SOURCE,
        )
        wells.append(
            replace(
                base,
                data_through_month=None,
                downtime_applied=False,
                unit_id=base.unit_id or duc_units.get(r.api10),
                producing_lateral_ft=duc.get("producing_lateral_ft"),
                drilled_lateral_ft=duc.get("drilled_lateral_ft"),
                curve_id=duc.get("zone_name"),
                til_month=til,
            )
        )
    if problems:
        raise PdpExportError("DUC rows: " + "; ".join(problems))
    by_curve: dict[str, int] = {}
    for w in wells:
        by_curve[str(w.curve_id)] = by_curve.get(str(w.curve_id), 0) + 1
    manifest: list[tuple[str, Any]] = [
        ("pdp_duc_wells", len(wells)),
        ("pdp_duc_basis", DUC_BASIS),
        ("pdp_duc_curves", "; ".join(f"{k} x{v}" for k, v in sorted(by_curve.items())) or "none"),
        ("pdp_duc_wells_without_curve", len(rows) - len(wells)),
    ]
    return wells, manifest


def assemble_block(
    session: Session,
    deal: Deal,
    context: Mapping[str, tuple[str, InventoryRow]] | None = None,
    *,
    export_month: str | None = None,
    duc_units: Mapping[str, str] | None = None,
) -> PdpBlock:
    """Every well with a PDP forecast on the deal -> :class:`PdpBlock`:
    the daily-data wells, then every other well of the monthly run.
    ``context`` = api10 -> (Land unit_id, the drop's display row) for
    wells the drop already carries as context: their unit link and
    gunbarrel offset ride along. Raises :class:`PdpExportError` when the
    deal has no forecast at all or a forecast well cannot be keyed."""
    ctx = context or {}
    daily_rows = list(
        session.execute(select(PdpForecast).where(PdpForecast.deal_id == deal.id)).scalars()
    )
    wells: list[PdpForecastWell] = []
    manifest: list[tuple[str, Any]] = []
    if daily_rows:
        wells, manifest = _daily_wells(session, deal, daily_rows, ctx)
    m_wells, m_manifest = _monthly_wells(session, deal, ctx, {w.api10 for w in wells})
    d_wells, d_manifest = _duc_wells(
        session,
        deal,
        ctx,
        {w.api10 for w in (*wells, *m_wells)},
        export_month or date.today().strftime("%Y-%m"),
        duc_units or {},
    )
    if not wells and not m_wells and not d_wells:
        raise PdpExportError(
            "no PDP forecasts for this deal — run the PDP tab forecast or the monthly PDP run"
        )
    # pdp_forecast_wells counts the wells with a FORECAST; DUC rows are counted apart
    lines = [
        ("pdp_forecast_wells", len(wells) + len(m_wells)),
        *manifest,
        *m_manifest,
        *d_manifest,
    ]
    return PdpBlock(
        wells=(*wells, *m_wells, *d_wells), manifest=tuple((k, str(v)) for k, v in lines)
    )

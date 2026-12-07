"""Run + read the monthly PDP forecasts of a deal (glue).

Scope = the wells Land lists in the stored package's ``well_interests``.
The method is ``app.forecasting.pdp_monthly`` (pure); this module loads
each well's monthly production from anduin's own tables, runs it, and
replaces the deal's rows in ``pdp_monthly_forecasts``. Every interest
well ends up with a row: a forecast, or a skip with its reason.

Decisions of record (Michael):

* Water is forecast for EVERY well that reports it (revised 2026-12-07).
  Most Texas public water is a vendor calculation, not a meter, but a
  missing water stream reads as zero disposal cost downstream — a
  calculated volume of the right order beats none. The stream is
  LABELLED instead: ``wells.water_source`` rides on every review row
  and the drop's manifest counts measured against calculated wells.
  (2026-12-05 to 12-07 Texas wells got no water at all.)
* DUCs are skipped (a DUC needs a curve, not a decline) and so are
  wells outside the two basins the receiver accepts.

Review (2026-12-07): the PDP tab reads these rows through
:func:`stream_rows` / :func:`stream_series` (the daily review's shapes)
and edits them with :func:`set_manual`, :func:`revert_to_auto`,
:func:`set_locked` and :func:`set_excluded`. A re-run keeps all of it.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from datetime import date
from typing import Any

import pandas as pd
from boxfit.well import MONTHLY_COLUMNS, prepare_monthly
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import Deal, DealLandPackage, PdpMonthlyForecast, ProductionMonthly, Well
from app.exports.blueox_gpkg import VALID_BASINS
from app.exports.blueox_gpkg_context import read_well_interests
from app.forecasting import pdp_monthly as method
from app.forecasting.orchestrator import df_terminal_for_subbasin
from app.forecasting.types import ForecastConfig

STATUS_SKIPPED = "skipped"
SKIP_NOT_IN_WELLS = "not in the wells table"
SKIP_DUC = "DUC: needs a curve, not a decline"
SKIP_PLUGGED = "plugged and abandoned"


class PdpMonthlyError(ValueError):
    pass


def _status_value(status: Any) -> str:
    return str(getattr(status, "value", status) or "")


def _monthly_frames(session: Session, api10s: list[str]) -> dict[str, pd.DataFrame]:
    rows = session.execute(
        select(
            ProductionMonthly.api10,
            ProductionMonthly.prod_date,
            ProductionMonthly.oil_bbl,
            ProductionMonthly.gas_mcf,
            ProductionMonthly.water_bbl,
            ProductionMonthly.producing_days,
            ProductionMonthly.rate_calday_bopd,
            ProductionMonthly.rate_calday_mcfd,
            ProductionMonthly.rate_calday_bwpd,
        )
        .where(ProductionMonthly.api10.in_(api10s))
        .order_by(ProductionMonthly.api10, ProductionMonthly.prod_date)
    ).all()
    df = pd.DataFrame(rows, columns=["api10", *MONTHLY_COLUMNS])
    return {
        str(api): prepare_monthly(g.drop(columns="api10").reset_index(drop=True))
        for api, g in df.groupby("api10", sort=True)
    }


def allowed_streams(api10: str) -> tuple[str, ...]:
    """Streams a well may be forecast on: all three, in every state. (Texas
    water was left out until 2026-12-07; see the module docstring.)"""
    return method.STREAMS


def _kept(row: PdpMonthlyForecast | None) -> dict[str, method.StreamForecast]:
    """Streams a re-run must not refit: engineer-set or locked."""
    out: dict[str, method.StreamForecast] = {}
    for s, raw in ((row.streams if row is not None else None) or {}).items():
        sf = method.StreamForecast.from_json(raw)
        if sf.locked or sf.method == method.METHOD_MANUAL:
            out[s] = sf
    return out


def stream_flags(sf: method.StreamForecast) -> list[str]:
    """A stream's review flags. A kept (manual / locked) curve is checked
    against the trailing window the same way the anchor is."""
    flags = list(sf.flags)
    if (
        sf.method == method.METHOD_MANUAL
        and sf.tail_ratio is not None
        and not method.ANCHOR_LOW <= sf.tail_ratio <= method.ANCHOR_HIGH
    ):
        flags.append("manual_off_trailing")
    return flags


def _apply(row: PdpMonthlyForecast, result: method.WellForecast | method.Skipped) -> None:
    """Write one well's outcome onto its row (a NEW streams dict, so the
    JSONB change is always seen)."""
    if isinstance(result, method.Skipped):
        row.status = STATUS_SKIPPED
        row.skip_reason = result.reason
        row.streams, row.remaining, row.flags = {}, {}, []
        row.data_through = row.first_prod = None
        return
    n = method.forecast_month_count(result.data_through, result.first_prod)
    row.status = result.status
    row.skip_reason = None
    row.data_through = result.data_through
    row.first_prod = result.first_prod
    row.streams = {s: sf.to_json() for s, sf in result.streams.items()}
    row.remaining = {
        s: float(sum(method.stream_volumes(sf, result.data_through, n)))
        for s, sf in result.streams.items()
    }
    # stream flags carry their stream: "oil:anchor_low", "gas:di_at_bound"
    row.flags = sorted(
        {*result.flags, *(f"{s}:{f}" for s, sf in result.streams.items() for f in stream_flags(sf))}
    )


def _forecast_one(
    api10: str,
    hdr: Any,
    frame: pd.DataFrame | None,
    as_of: date,
    keep: Mapping[str, method.StreamForecast],
) -> method.WellForecast | method.Skipped:
    """Header gates, then the method. ``hdr`` = (api10, status, basin,
    subbasin, formation_blueox) or None."""
    if hdr is None:
        return method.Skipped(SKIP_NOT_IN_WELLS)
    if _status_value(hdr[1]) == "DUC":
        return method.Skipped(SKIP_DUC)
    if _status_value(hdr[1]) == "PA":
        return method.Skipped(SKIP_PLUGGED)
    if hdr[2] not in VALID_BASINS:
        return method.Skipped(f"basin {hdr[2] or 'unknown'} is not delaware or midland")
    if frame is None:
        return method.Skipped(method.SKIP_NO_PRODUCTION)
    return method.forecast_well(
        frame,
        as_of=as_of,
        subbasin=hdr[3],
        formation_blueox=hdr[4],
        api10=api10,
        streams=allowed_streams(api10),
        keep=keep,
    )


def _headers(session: Session, api10s: list[str]) -> dict[str, Any]:
    return {
        w[0]: w
        for w in session.execute(
            select(
                Well.api10, Well.status, Well.basin_blueox, Well.subbasin, Well.formation_blueox
            ).where(Well.api10.in_(api10s))
        ).all()
    }


def run(session: Session, deal: Deal) -> dict[str, Any]:
    """Forecast every well in the stored Land package's
    ``well_interests`` and replace the deal's rows. Review state survives:
    a well's ``excluded`` flag, and every stream the engineer set by hand
    or locked (those are not refitted). Returns the counts."""
    pkg = session.get(DealLandPackage, deal.id)
    if pkg is None:
        raise PdpMonthlyError("no Land package on this deal — store Land's <Deal>_land.gpkg first")
    interests = read_well_interests(pkg.content)
    if not interests:
        raise PdpMonthlyError("the Land package lists no well_interests wells")
    api10s = sorted(interests)
    wells = _headers(session, api10s)
    frames = _monthly_frames(session, [a for a in api10s if a in wells])
    as_of_ts = max(
        (pd.Timestamp(f["prod_date"].iloc[-1]) for f in frames.values() if not f.empty),
        default=None,
    )
    if as_of_ts is None:
        raise PdpMonthlyError("none of the interest wells has monthly production")
    as_of = date(as_of_ts.year, as_of_ts.month, 1)

    old = {
        r.api10: r
        for r in session.execute(
            select(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id)
        ).scalars()
    }
    carried = {a: (r.excluded, _kept(r), r.duc) for a, r in old.items()}
    session.execute(delete(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id))
    for r in old.values():
        session.expunge(r)
    counts: dict[str, int] = {}
    skips: dict[str, int] = {}
    n_kept = 0
    for api10 in api10s:
        own = interests[api10]
        excluded, keep, duc = carried.get(api10, (False, {}, None))
        row = PdpMonthlyForecast(
            deal_id=deal.id,
            api10=api10,
            status=STATUS_SKIPPED,
            streams={},
            remaining={},
            flags=[],
            nri=own["nri"],
            wi=own["wi"],
            excluded=excluded,
            duc=duc,
        )
        _apply(row, _forecast_one(api10, wells.get(api10), frames.get(api10), as_of, keep))
        if row.status == STATUS_SKIPPED:
            skips[row.skip_reason or "?"] = skips.get(row.skip_reason or "?", 0) + 1
        else:
            n_kept += sum(1 for s in keep if s in row.streams)
        counts[row.status] = counts.get(row.status, 0) + 1
        session.add(row)
    session.commit()
    return {
        "n_interest_wells": len(api10s),
        "as_of_month": as_of.strftime("%Y-%m"),
        "by_status": dict(sorted(counts.items())),
        "skip_reasons": dict(sorted(skips.items(), key=lambda kv: -kv[1])),
        "streams_kept": n_kept,
    }


def _stream(row: PdpMonthlyForecast, stream: str) -> Mapping[str, Any]:
    return (row.streams or {}).get(stream) or {}


def well_signed(row: PdpMonthlyForecast) -> bool:
    """Every stream of the well is locked."""
    streams = row.streams or {}
    return bool(streams) and all(v.get("locked") for v in streams.values())


def review_rows(session: Session, deal: Deal) -> list[dict[str, Any]]:
    """One dict per interest well, largest NET oil rate first — the
    review table. Net rate = trailing calendar-day oil rate x NRI."""
    rows = list(
        session.execute(
            select(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id)
        ).scalars()
    )
    names = {
        w[0]: w
        for w in session.execute(
            select(
                Well.api10, Well.name, Well.operator, Well.basin_blueox, Well.formation_blueox
            ).where(Well.api10.in_([r.api10 for r in rows]))
        ).all()
    }
    out: list[dict[str, Any]] = []
    for r in rows:
        oil, gas = _stream(r, "oil"), _stream(r, "gas")
        rate = oil.get("trailing_rate")
        hdr = names.get(r.api10)
        out.append(
            {
                "api10": r.api10,
                "well_name": hdr[1] if hdr else None,
                "operator": hdr[2] if hdr else None,
                "basin": hdr[3] if hdr else None,
                "bench": hdr[4] if hdr else None,
                "status": r.status,
                "skip_reason": r.skip_reason,
                "data_through": r.data_through.strftime("%Y-%m") if r.data_through else None,
                "nri": r.nri,
                "wi": r.wi,
                "oil_rate": rate,
                "net_oil_rate": (rate or 0.0) * (r.nri or 0.0),
                "oil_anchor": oil.get("anchor_ratio"),
                "gas_anchor": gas.get("anchor_ratio"),
                "oil_di": oil.get("di"),
                "oil_b": oil.get("b"),
                "remaining_oil": (r.remaining or {}).get("oil"),
                "remaining_gas": (r.remaining or {}).get("gas"),
                "has_water": "water" in (r.streams or {}),
                "flags": list(r.flags or []),
                "excluded": bool(r.excluded),
                "signed": well_signed(r),
                "manual": any(
                    v.get("method") == method.METHOD_MANUAL for v in (r.streams or {}).values()
                ),
            }
        )
    out.sort(key=lambda d: (-(d["net_oil_rate"] or 0.0), d["api10"]))
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fc = [r for r in rows if r["status"] != STATUS_SKIPPED]
    net = sum(r["net_oil_rate"] or 0.0 for r in fc)
    top = sum(r["net_oil_rate"] or 0.0 for r in fc[:100])
    by_status: dict[str, int] = {}
    skips: dict[str, int] = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
        if r["status"] == STATUS_SKIPPED:
            key = r["skip_reason"] or "?"
            skips[key] = skips.get(key, 0) + 1
    anchors = sorted(r["oil_anchor"] for r in fc if r["oil_anchor"] is not None)
    return {
        "n_wells": len(rows),
        "n_forecast": len(fc),
        "by_status": dict(sorted(by_status.items())),
        "skip_reasons": dict(sorted(skips.items(), key=lambda kv: -kv[1])),
        "net_oil_rate": net,
        "gross_oil_rate": sum(r["oil_rate"] or 0.0 for r in fc),
        "top100_net_share": (top / net) if net > 0 else None,
        "median_oil_anchor": anchors[len(anchors) // 2] if anchors else None,
        # OIL anchor more than 30 % off the fit, either way
        "n_anchor_flagged": sum(
            1 for r in fc if {"oil:anchor_low", "oil:anchor_high"} & set(r["flags"])
        ),
        "data_through": max((r["data_through"] for r in fc if r["data_through"]), default=None),
        "n_excluded": sum(1 for r in fc if r["excluded"]),
        "n_signed": sum(1 for r in fc if r["signed"] and not r["excluded"]),
        "n_manual": sum(1 for r in fc if r["manual"] and not r["excluded"]),
    }


# ---------------------------------------------------------------------------
# The PDP tab's monthly source: the same review surface as the daily
# (VDR) forecasts, so rows and chart payloads take the daily shapes.
# ---------------------------------------------------------------------------

METHOD_LABEL = {
    method.METHOD_ANCHORED: "monthly_fit",
    method.METHOD_MANUAL: "manual",
    method.METHOD_ZERO: "shut_in",
}


def effective_decline(di: float | None, b: float | None) -> float | None:
    """Arps nominal -> first-year effective (fraction)."""
    if not di:
        return None
    bb = float(b or 0.0)
    return float(1 - math.exp(-di)) if bb < 1e-6 else float(1 - (1 + bb * di) ** (-1 / bb))


def _forward_decline(sf: method.StreamForecast, data_through: date) -> float | None:
    """Rate drop over the year after ``data_through`` (fraction)."""
    k = method.month_index(data_through) + 1
    v = method.applied_volumes(sf, k, 13)
    return float(1 - v[12] / v[0]) if v[0] > 0 else None


# Skips the engineer may answer with their own parameters: the well
# produces, the method just has no decline to scale (too young, or still
# at its peak). Permits, DUCs, plugged and out-of-basin wells stay out.
MANUAL_SKIPS = (method.SKIP_SHORT, method.SKIP_NO_DECLINE)
DI_LO, DI_HI = 0.5, 4.0  # the fit's nominal Di bounds, oil and gas (water: 12.0)
METHOD_NONE = "none"  # a stream with production and no forecast yet


def manual_eligible(row: PdpMonthlyForecast) -> bool:
    return row.status == STATUS_SKIPPED and row.skip_reason in MANUAL_SKIPS


def _row(session: Session, deal: Deal, api10: str) -> PdpMonthlyForecast:
    """The well's row if it is on the review screen: a forecast well, or a
    skipped one the engineer may set by hand."""
    row = session.get(PdpMonthlyForecast, (deal.id, api10))
    if row is None or not (
        manual_eligible(row) or (row.status != STATUS_SKIPPED and row.data_through is not None)
    ):
        raise PdpMonthlyError(f"no monthly PDP forecast for {api10}")
    return row


def _frame_facts(frame: pd.DataFrame | None) -> tuple[date | None, dict[str, float]]:
    """(last reported month, trailing-6-month calendar-day rate per stream)."""
    if frame is None or frame.empty:
        return None, {}
    f = frame.sort_values("prod_date")
    last = pd.Timestamp(f["prod_date"].iloc[-1])
    tail = f.tail(method.TRAIL_MONTHS)
    days = float(sum(pd.Timestamp(d).days_in_month for d in tail["prod_date"]))
    rates = {
        s: float(tail[col].sum()) / days if days > 0 else 0.0
        for s, col in method.VOLUME_COL.items()
    }
    return date(last.year, last.month, 1), rates


def stream_rows(session: Session, deal: Deal) -> list[dict[str, Any]]:
    """One dict per (well, stream) in the PDP tab's row shape. Rates are
    CALENDAR-DAY (uptime is in the level, factor 1.0); ``qi`` is the
    level actually used: the fitted qi times the anchor ratio.

    Besides the forecast streams, a stream that PRODUCES and has no
    forecast gets a placeholder row (method ``none``) so the engineer can
    set it by hand: every allowed stream of a well skipped as too young
    or still at its peak, and a missing stream of a forecast well."""
    rows = [
        r
        for r in session.execute(
            select(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id)
        ).scalars()
        if manual_eligible(r) or (r.status != STATUS_SKIPPED and r.data_through is not None)
    ]
    api10s = [r.api10 for r in rows]
    names = {
        w[0]: w
        for w in session.execute(
            select(
                Well.api10, Well.name, Well.operator, Well.formation_blueox, Well.water_source
            ).where(Well.api10.in_(api10s))
        ).all()
    }
    cums = {
        c[0]: {"oil": c[1], "gas": c[2], "water": c[3]}
        for c in session.execute(
            select(
                ProductionMonthly.api10,
                func.coalesce(func.sum(ProductionMonthly.oil_bbl), 0.0),
                func.coalesce(func.sum(ProductionMonthly.gas_mcf), 0.0),
                func.coalesce(func.sum(ProductionMonthly.water_bbl), 0.0),
            )
            .where(ProductionMonthly.api10.in_(api10s))
            .group_by(ProductionMonthly.api10)
        ).all()
    }

    def open_streams(r: PdpMonthlyForecast) -> list[str]:
        have = set((r.streams or {}) if r.status != STATUS_SKIPPED else ())
        cum = cums.get(r.api10) or {}
        return [
            s for s in allowed_streams(r.api10) if s not in have and float(cum.get(s) or 0.0) > 0
        ]

    todo = {r.api10: open_streams(r) for r in rows}
    facts = {
        a: _frame_facts(f)
        for a, f in _monthly_frames(session, [a for a, ss in todo.items() if ss]).items()
    }
    out: list[dict[str, Any]] = []
    for r in rows:
        hdr = names.get(r.api10)
        last, rates = facts.get(r.api10, (None, {}))
        skipped = r.status == STATUS_SKIPPED
        dt = last if skipped else r.data_through
        if dt is None:
            continue
        oil_rate = (
            rates.get("oil", 0.0) if skipped else _stream(r, "oil").get("trailing_rate") or 0.0
        )
        common = {
            "source": "monthly",
            "api10": r.api10,
            "well_name": hdr[1] if hdr else None,
            "operator": hdr[2] if hdr else None,
            "formation_blueox": hdr[3] if hdr else None,
            # measured | calculated | indeterminate | insufficient | None —
            # how far the WATER stream's reported volumes can be trusted
            "water_source": hdr[4] if hdr else None,
            "data_through": dt.isoformat(),
            "well_status": r.status,
            "skip_reason": r.skip_reason,
            "well_flags": [f for f in (r.flags or []) if ":" not in f],
            "nri": r.nri,
            "wi": r.wi,
            "net_oil_rate": oil_rate * (r.nri or 0.0),
            "excluded": bool(r.excluded),
        }
        for s in todo[r.api10]:
            cum = float((cums.get(r.api10) or {}).get(s) or 0.0)
            out.append(
                {
                    **common,
                    "stream": s,
                    "method": METHOD_NONE,
                    "qi": 0.0,
                    "Di": 0.0,
                    "b": 1.0,
                    "Df": 0.0,
                    "anchor_date": dt.isoformat(),
                    "fit_start_date": None,
                    "uptime_factor": 1.0,
                    "uptime_basis": {"factor": 1.0, "event_days": 0, "routine_down_days": 0},
                    "fit_r2_log": None,
                    "n_points": 0,
                    "tail_ratio": None,
                    "cum_to_date": cum,
                    "remaining": 0.0,
                    "eur": cum,
                    "review_flags": ["not_forecast"],
                    "breaks": [],
                    "diagnostics": {},
                    "manual_override": False,
                    "locked": False,
                    "fitted_qi": None,
                    "anchor_ratio": None,
                    "trailing_rate": rates.get(s),
                }
            )
        for s in method.STREAMS:
            raw = (r.streams or {}).get(s) if not skipped else None
            if raw is None:
                continue
            sf = method.StreamForecast.from_json(raw)
            ratio = sf.anchor_ratio if sf.anchor_ratio is not None else 1.0
            cum = float((cums.get(r.api10) or {}).get(s) or 0.0)
            rem = float((r.remaining or {}).get(s) or 0.0)
            out.append(
                {
                    "source": "monthly",
                    "api10": r.api10,
                    "well_name": hdr[1] if hdr else None,
                    "operator": hdr[2] if hdr else None,
                    "formation_blueox": hdr[3] if hdr else None,
                    "stream": s,
                    "method": METHOD_LABEL.get(sf.method, sf.method),
                    "qi": float(sf.qi or 0.0) * ratio,
                    "Di": float(sf.di or 0.0),
                    "b": float(sf.b if sf.b is not None else 1.0),
                    "Df": float(sf.df or 0.0),
                    "anchor_date": (sf.peak_month or dt).isoformat(),
                    "fit_start_date": None,
                    "data_through": dt.isoformat(),
                    "uptime_factor": 1.0,
                    "uptime_basis": {"factor": 1.0, "event_days": 0, "routine_down_days": 0},
                    "fit_r2_log": sf.fit_r2,
                    "n_points": 0,
                    "tail_ratio": sf.tail_ratio,
                    "cum_to_date": cum,
                    "remaining": rem,
                    "eur": cum + rem,
                    "review_flags": stream_flags(sf),
                    "breaks": [],
                    "diagnostics": {
                        "anchor_effective_decline": effective_decline(sf.di, sf.b),
                        "forward_effective_decline": _forward_decline(sf, dt)
                        if sf.forecasts
                        else None,
                        "at_bound": None,
                        "previous": sf.previous,
                        "donors": sf.basis,
                    },
                    "manual_override": sf.method == method.METHOD_MANUAL,
                    "locked": sf.locked,
                    # monthly-only
                    "fitted_qi": sf.qi if sf.method == method.METHOD_ANCHORED else None,
                    "anchor_ratio": sf.anchor_ratio
                    if sf.method == method.METHOD_ANCHORED
                    else None,
                    "trailing_rate": sf.trailing_rate,
                    "water_source": hdr[4] if hdr else None,
                    "well_status": r.status,
                    "skip_reason": None,
                    "well_flags": [f for f in (r.flags or []) if ":" not in f],
                    "nri": r.nri,
                    "wi": r.wi,
                    "net_oil_rate": oil_rate * (r.nri or 0.0),
                    "excluded": bool(r.excluded),
                }
            )
    return out


def stream_series(
    session: Session, deal: Deal, api10: str, stream: str, years_ahead: float
) -> dict[str, Any]:
    """Chart payload in the daily shape, on months: each reported month's
    calendar-day rate, the forecast model from its anchor to data_through
    + ``years_ahead`` (a machine fit: from the trailing window on), and —
    on a machine fit — the unscaled from-peak fit over the history and
    the trailing window it was scaled to."""
    row = _row(session, deal, api10)
    raw = (row.streams or {}).get(stream) if row.status != STATUS_SKIPPED else None
    if raw is None and stream not in allowed_streams(api10):
        raise PdpMonthlyError(f"no {stream} forecast for {api10}")
    # no forecast yet (a placeholder stream): the reported points alone
    sf = (
        method.StreamForecast.from_json(raw)
        if raw is not None
        else method.StreamForecast(stream=stream, method=method.METHOD_ZERO)
    )
    frame = _monthly_frames(session, [api10]).get(api10)
    dt = row.data_through if row.status != STATUS_SKIPPED else _frame_facts(frame)[0]
    if dt is None:
        raise PdpMonthlyError(f"no monthly production for {api10}")
    actual: list[dict[str, Any]] = []
    months: list[date] = []
    if frame is not None and not frame.empty:
        col = method.VOLUME_COL[stream]
        for d, v in zip(frame["prod_date"], frame[col], strict=True):
            ts = pd.Timestamp(d)
            months.append(date(ts.year, ts.month, 1))
            actual.append(
                {"d": months[-1].isoformat(), "q": float(v) / ts.days_in_month, "down": False}
            )
    dt_idx = method.month_index(dt)
    anchor = sf.peak_month or dt
    k0 = method.month_index(anchor)
    n = max(1, dt_idx + round(years_ahead * 12) - k0 + 1)

    def line(vols: Any, first: int) -> list[dict[str, Any]]:
        return [
            {"d": method.month_of(first + i).isoformat(), "q": float(v) / method.DAYS_PER_MONTH}
            for i, v in enumerate(vols)
        ]

    # A machine fit's level is only meaningful from the trailing window on:
    # over the earlier history the unscaled fit (below) is the curve to read,
    # and the scaled one would sit off the data by the anchor ratio. A manual
    # curve is drawn from its own anchor.
    m0 = k0
    if sf.method == method.METHOD_ANCHORED:
        m0 = max(k0, dt_idx - method.TRAIL_MONTHS + 1)
    model = line(method.applied_volumes(sf, m0, n - (m0 - k0)), m0) if sf.forecasts else []
    fit: list[dict[str, Any]] = []
    if sf.method == method.METHOD_ANCHORED and sf.forecasts and sf.anchor_ratio:
        hist_n = max(1, dt_idx - k0 + 1)
        fit = line(method.applied_volumes(sf, k0, hist_n) / sf.anchor_ratio, k0)
    tail = months[-method.TRAIL_MONTHS :]
    return {
        "api10": api10,
        "stream": stream,
        "basis": "calday",
        "method": METHOD_LABEL.get(sf.method, sf.method) if raw is not None else METHOD_NONE,
        "anchor_date": anchor.isoformat(),
        "fit_start_date": None,
        "data_through": dt.isoformat(),
        "uptime_factor": 1.0,
        "actual": actual,
        "model": model,
        "fit": fit,
        "window": {"start": tail[0].isoformat(), "end": tail[-1].isoformat()} if tail else None,
        "events": [],
        "breaks": [],
    }


def _as_of(session: Session, deal: Deal) -> date:
    v = session.execute(
        select(func.max(PdpMonthlyForecast.data_through)).where(
            PdpMonthlyForecast.deal_id == deal.id
        )
    ).scalar()
    if v is None:
        raise PdpMonthlyError("no monthly PDP run on this deal")
    return date(v.year, v.month, 1)


def _rebuild(
    session: Session,
    deal: Deal,
    row: PdpMonthlyForecast,
    keep: Mapping[str, method.StreamForecast],
) -> None:
    """Re-run one well with ``keep`` and write the outcome. A well that
    only stood on the engineer's parameters goes back to its skip when
    the last of them is reverted — that is the method's answer for it."""
    hdr = _headers(session, [row.api10]).get(row.api10)
    frame = _monthly_frames(session, [row.api10]).get(row.api10)
    _apply(row, _forecast_one(row.api10, hdr, frame, _as_of(session, deal), keep))
    session.commit()


def set_manual(
    session: Session,
    deal: Deal,
    api10: str,
    stream: str,
    *,
    qi: float,
    di: float,
    b: float,
    anchor_date: date,
    basis: dict[str, Any] | None = None,
) -> None:
    """Engineer-set parameters for one stream (method ``manual``): ``qi``
    is the calendar-day rate at the anchor month, no anchor ratio. The
    replaced machine fit is kept under ``previous`` (one level)."""
    row = _row(session, deal, api10)
    if stream not in allowed_streams(api10):
        raise PdpMonthlyError(f"{api10}: {stream} is not a forecast stream")
    keep = _kept(row)
    old_raw = (row.streams or {}).get(stream)
    old = method.StreamForecast.from_json(old_raw) if old_raw else None
    if old is not None and old.method == method.METHOD_MANUAL:
        previous = old.previous
    elif old_raw is not None:
        previous = {k: v for k, v in old_raw.items() if k not in ("previous", "locked")}
    else:
        previous = None
    hdr = _headers(session, [api10]).get(api10)
    df = (old.df if old is not None else None) or df_terminal_for_subbasin(
        hdr[3] if hdr else None, ForecastConfig()
    )
    keep[stream] = method.manual_stream(
        stream,
        qi=qi,
        di=di,
        b=b,
        df=float(df),
        anchor_month=anchor_date,
        previous=previous,
        basis=basis,
    )
    _rebuild(session, deal, row, keep)


def revert_to_auto(session: Session, deal: Deal, api10: str, stream: str) -> None:
    """Drop the engineer's parameters (and lock) on one stream and refit it."""
    row = _row(session, deal, api10)
    if row.status == STATUS_SKIPPED:
        raise PdpMonthlyError(f"{api10}: nothing to revert")
    keep = _kept(row)
    keep.pop(stream, None)
    _rebuild(session, deal, row, keep)


def set_locked(
    session: Session, deal: Deal, api10s: list[str], locked: bool, stream: str | None = None
) -> dict[str, int]:
    """(Un)lock every stream of the listed wells, or one stream. Locking
    only shields a stream from re-runs and edits; parameters are untouched."""
    rows = list(
        session.execute(
            select(PdpMonthlyForecast).where(
                PdpMonthlyForecast.deal_id == deal.id, PdpMonthlyForecast.api10.in_(api10s)
            )
        ).scalars()
    )
    missing = sorted(set(api10s) - {r.api10 for r in rows if r.status != STATUS_SKIPPED})
    if missing:
        raise PdpMonthlyError(f"no monthly PDP forecasts for {missing}")
    changed = n_streams = 0
    for r in rows:
        streams = copy.deepcopy(r.streams or {})
        for s, raw in streams.items():
            if stream is not None and s != stream:
                continue
            n_streams += 1
            if bool(raw.get("locked")) != locked:
                raw["locked"] = locked
                changed += 1
        r.streams = streams
        flag_modified(r, "streams")
    session.commit()
    return {"wells": len(api10s), "streams": n_streams, "changed": changed, "locked": locked}


def set_excluded(session: Session, deal: Deal, api10s: list[str], excluded: bool) -> dict[str, int]:
    """Keep the listed wells out of (or put them back into) the drop."""
    rows = list(
        session.execute(
            select(PdpMonthlyForecast).where(
                PdpMonthlyForecast.deal_id == deal.id, PdpMonthlyForecast.api10.in_(api10s)
            )
        ).scalars()
    )
    missing = sorted(set(api10s) - {r.api10 for r in rows})
    if missing:
        raise PdpMonthlyError(f"not interest wells of this deal: {missing}")
    changed = 0
    for r in rows:
        if r.excluded != excluded:
            r.excluded = excluded
            changed += 1
    session.commit()
    return {"wells": len(api10s), "changed": changed, "excluded": excluded}


def suggest_manual(session: Session, deal: Deal, api10: str, stream: str) -> dict[str, Any]:
    """Manual parameters for a stream the method cannot fit, borrowed
    from same-bench offsets — a SUGGESTION: nothing is stored until the
    engineer applies it.

    The donor pool is the daily method's (``app.pdp.service.cohort_donors``:
    same bench, 5 mi then 10 mi, first production >= 2016, >= 24 months,
    WCXY pooled with WCA_1; donors with no forecast are fitted and stored
    in the global ``forecasts`` table). Di = the donors' median from-peak
    Di, b = the bench prior; the curve sits on the stream's own peak and
    is scaled to the trailing six months
    (:func:`app.forecasting.pdp_monthly.suggest_from_cohort`)."""
    from boxfit.b_prior import lookup_b_prior

    from app.pdp.service import DONOR_RADII_MI, MIN_DONORS, cohort_donors

    _row(session, deal, api10)
    if stream not in allowed_streams(api10):
        raise PdpMonthlyError(f"{api10}: {stream} is not a forecast stream")
    hdr = _headers(session, [api10]).get(api10)
    frame = _monthly_frames(session, [api10]).get(api10)
    if hdr is None or frame is None or frame.empty:
        raise PdpMonthlyError(f"{api10}: no monthly production")
    subbasin, bench = hdr[3], hdr[4]
    donors = cohort_donors(session, api10, stream, bench)
    session.commit()  # donor fits made on the way are kept
    if donors is None:
        raise PdpMonthlyError(
            f"{api10}/{stream}: fewer than {MIN_DONORS} same-bench ({bench or 'unmapped'}) donors "
            f"within {DONOR_RADII_MI[-1]:.0f} mi — set Di by hand"
        )
    prior = lookup_b_prior(subbasin, bench, stream)
    df = float(df_terminal_for_subbasin(subbasin, ForecastConfig()))
    di_hi = method.WATER_DI_HI if stream == "water" else DI_HI
    got = method.suggest_from_cohort(
        stream, frame, cohort_di=float(donors["di_median"]), b=float(prior.b), df=df
    )
    if got is None:
        raise PdpMonthlyError(f"{api10}/{stream}: no peak or no recent volume to scale to")
    basis = {
        "kind": "cohort_di",
        **{k: v for k, v in donors.items() if k not in ("api10s", "autofit_api10s")},
        "b_source": prior.source,
        "b_key": prior.key,
        # Donors pinned at a fit bound are kept (the daily rule); when the
        # MEDIAN itself is the bound the number is the bound, not the bench.
        "di_at_bound": not DI_LO + 1e-3 < float(donors["di_median"]) < di_hi - 1e-3,
        "peak_month": got.anchor_month.isoformat(),
        "months_past_peak": got.months_past_peak,
        "window_months": got.window_months,
    }
    return {
        "api10": api10,
        "stream": stream,
        "qi": got.qi,
        "Di": got.di,
        "b": got.b,
        "anchor_date": got.anchor_month.isoformat(),
        "effective_decline": effective_decline(got.di, got.b),
        "basis": basis,
    }


# ---------------------------------------------------------------------------
# DUCs: a drilled, uncompleted interest well gets a type curve, not a decline
# ---------------------------------------------------------------------------


def is_duc(row: PdpMonthlyForecast) -> bool:
    return row.status == STATUS_SKIPPED and row.skip_reason == SKIP_DUC


def duc_rows(session: Session, deal: Deal) -> list[dict[str, Any]]:
    """The deal's DUC interest wells with their headers and the curve
    assignment, if any. Largest NRI first."""
    rows = [
        r
        for r in session.execute(
            select(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id)
        ).scalars()
        if is_duc(r)
    ]
    hdrs = {
        w[0]: w
        for w in session.execute(
            select(
                Well.api10,
                Well.name,
                Well.operator,
                Well.basin_blueox,
                Well.formation_blueox,
                Well.county,
                Well.lateral_ft,
                Well.tvd_ft,
                func.ST_AsText(Well.wellstick),
            ).where(Well.api10.in_([r.api10 for r in rows]))
        ).all()
    }
    out: list[dict[str, Any]] = []
    for r in rows:
        h = hdrs.get(r.api10)
        out.append(
            {
                "api10": r.api10,
                "well_name": h[1] if h else None,
                "operator": h[2] if h else None,
                "basin": h[3] if h else None,
                "bench": h[4] if h else None,
                "county": h[5] if h else None,
                "lateral_ft": h[6] if h else None,
                "tvd_ft": h[7] if h else None,
                "wellstick_wkt": h[8] if h else None,
                "nri": r.nri,
                "wi": r.wi,
                "excluded": bool(r.excluded),
                "assignment": dict(r.duc) if r.duc else None,
            }
        )
    out.sort(key=lambda d: (-float(d["nri"] or 0.0), str(d["api10"])))
    return out


def set_duc(
    session: Session,
    deal: Deal,
    api10: str,
    *,
    zone_name: str | None,
    producing_lateral_ft: float | None = None,
    drilled_lateral_ft: float | None = None,
    til_month: str | None = None,
) -> dict[str, Any] | None:
    """Assign (or, with ``zone_name`` None, clear) a DUC's type curve.
    Whether the zone exists in the drop and matches the well's basin is
    checked when the package is cut — the config can change in between."""
    row = session.get(PdpMonthlyForecast, (deal.id, api10))
    if row is None or not is_duc(row):
        raise PdpMonthlyError(f"{api10} is not a DUC among this deal's interest wells")
    if zone_name is None:
        row.duc = None
    else:
        for name, v in (
            ("producing_lateral_ft", producing_lateral_ft),
            ("drilled_lateral_ft", drilled_lateral_ft),
        ):
            if v is None or not v > 0:
                raise PdpMonthlyError(f"{api10}: a DUC needs {name} > 0")
        row.duc = {
            "zone_name": zone_name,
            "producing_lateral_ft": float(producing_lateral_ft or 0.0),
            "drilled_lateral_ft": float(drilled_lateral_ft or 0.0),
            "til_month": til_month,
        }
    session.commit()
    return dict(row.duc) if row.duc else None

"""Run + read the monthly PDP forecasts of a deal (glue).

Scope = the wells Land lists in the stored package's ``well_interests``.
The method is ``app.forecasting.pdp_monthly`` (pure); this module loads
each well's monthly production from anduin's own tables, runs it, and
replaces the deal's rows in ``pdp_monthly_forecasts``. Every interest
well ends up with a row: a forecast, or a skip with its reason.

Decisions of record (Michael, 2026-12-05):

* Water is forecast only where it is measured: Texas wells (api ``42``)
  carry vendor-allocated water and get none.
* DUCs are skipped (a DUC needs a curve, not a decline) and so are
  wells outside the two basins the receiver accepts.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

import pandas as pd
from boxfit.well import MONTHLY_COLUMNS, prepare_monthly
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import Deal, DealLandPackage, PdpMonthlyForecast, ProductionMonthly, Well
from app.exports.blueox_gpkg import VALID_BASINS
from app.exports.blueox_gpkg_context import read_well_interests
from app.forecasting import pdp_monthly as method

STATUS_SKIPPED = "skipped"
SKIP_NOT_IN_WELLS = "not in the wells table"
SKIP_DUC = "DUC: needs a curve, not a decline"
SKIP_PLUGGED = "plugged and abandoned"
VENDOR_WATER_API_PREFIX = "42"  # Texas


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
    return ("oil", "gas") if api10.startswith(VENDOR_WATER_API_PREFIX) else method.STREAMS


def run(session: Session, deal: Deal) -> dict[str, Any]:
    """Forecast every well in the stored Land package's
    ``well_interests`` and REPLACE the deal's rows. Returns the counts."""
    pkg = session.get(DealLandPackage, deal.id)
    if pkg is None:
        raise PdpMonthlyError("no Land package on this deal — store Land's <Deal>_land.gpkg first")
    interests = read_well_interests(pkg.content)
    if not interests:
        raise PdpMonthlyError("the Land package lists no well_interests wells")
    api10s = sorted(interests)
    wells = {
        w[0]: w
        for w in session.execute(
            select(
                Well.api10, Well.status, Well.basin_blueox, Well.subbasin, Well.formation_blueox
            ).where(Well.api10.in_(api10s))
        ).all()
    }
    frames = _monthly_frames(session, [a for a in api10s if a in wells])
    as_of_ts = max(
        (pd.Timestamp(f["prod_date"].iloc[-1]) for f in frames.values() if not f.empty),
        default=None,
    )
    if as_of_ts is None:
        raise PdpMonthlyError("none of the interest wells has monthly production")
    as_of = date(as_of_ts.year, as_of_ts.month, 1)

    session.execute(delete(PdpMonthlyForecast).where(PdpMonthlyForecast.deal_id == deal.id))
    counts: dict[str, int] = {}
    skips: dict[str, int] = {}
    for api10 in api10s:
        own = interests[api10]
        row = PdpMonthlyForecast(
            deal_id=deal.id,
            api10=api10,
            status=STATUS_SKIPPED,
            streams={},
            remaining={},
            flags=[],
            nri=own["nri"],
            wi=own["wi"],
        )
        hdr = wells.get(api10)
        reason: str | None = None
        result: method.WellForecast | method.Skipped | None = None
        if hdr is None:
            reason = SKIP_NOT_IN_WELLS
        elif _status_value(hdr[1]) == "DUC":
            reason = SKIP_DUC
        elif _status_value(hdr[1]) == "PA":
            reason = SKIP_PLUGGED
        elif hdr[2] not in VALID_BASINS:
            reason = f"basin {hdr[2] or 'unknown'} is not delaware or midland"
        else:
            frame = frames.get(api10)
            result = (
                method.Skipped(method.SKIP_NO_PRODUCTION)
                if frame is None
                else method.forecast_well(
                    frame,
                    as_of=as_of,
                    subbasin=hdr[3],
                    formation_blueox=hdr[4],
                    api10=api10,
                    streams=allowed_streams(api10),
                )
            )
            if isinstance(result, method.Skipped):
                reason = result.reason
        if isinstance(result, method.WellForecast):
            n = method.forecast_month_count(result.data_through, result.first_prod)
            row.status = result.status
            row.data_through = result.data_through
            row.first_prod = result.first_prod
            row.streams = {s: sf.to_json() for s, sf in result.streams.items()}
            row.remaining = {
                s: float(sum(method.stream_volumes(sf, result.data_through, n)))
                for s, sf in result.streams.items()
            }
            # stream flags carry their stream: "oil:anchor_low", "gas:di_at_bound"
            row.flags = sorted(
                {*result.flags, *(f"{s}:{f}" for s, sf in result.streams.items() for f in sf.flags)}
            )
        else:
            row.skip_reason = reason
            skips[reason or "?"] = skips.get(reason or "?", 0) + 1
        counts[row.status] = counts.get(row.status, 0) + 1
        session.add(row)
    session.commit()
    return {
        "n_interest_wells": len(api10s),
        "as_of_month": as_of.strftime("%Y-%m"),
        "by_status": dict(sorted(counts.items())),
        "skip_reasons": dict(sorted(skips.items(), key=lambda kv: -kv[1])),
    }


def _stream(row: PdpMonthlyForecast, stream: str) -> Mapping[str, Any]:
    return (row.streams or {}).get(stream) or {}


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
    }

"""PDP forecast from public MONTHLY production — the method for deals
with no seller data room (decided on Summit, 2026-12-05). Pure.

The daily method (``forecasting/daily.py``) stays the method of record
wherever a VDR exists. This one is a PORTFOLIO method: on a 12-month
hold-out of 374 Summit interest wells it is unbiased in total (-2.5 %
gross, -0.1 % NRI-weighted) while single wells scatter widely (P10-P90
of predicted / actual 0.58-1.56). The same hold-out showed why the
plain from-peak fit cannot be used: it over-predicts the next year by
17 % gross.

Per stream, on its OWN peak (suite rule 2), calendar-day basis (rule 4):

* **Shape** — the standard monthly fit (``boxfit.well.fit_well_streams``:
  modified hyperbolic, the usual bounds, Di NOMINAL per year).
* **Level** — the fitted curve is scaled by ``anchor_ratio`` = reported
  volume over the trailing :data:`TRAIL_MONTHS` reported months / the
  model's volume over the same months. Every calendar month counts,
  down months included, so routine downtime is already in the level
  (``downtime_applied`` is true downstream; there is no uptime factor).
* **Volumes** — exact per-month integrals of the scaled curve on the
  fit's own clock (months are 1/12 yr from the peak month's start), from
  the month after the last reported month through first production +
  :data:`HORIZON_YEARS` (raw technical, no economic limit), at most
  :data:`MAX_MONTHS`.

Well classes:

* ``producing`` — forecast as above.
* ``shut_in`` — no oil and no gas in the trailing
  :data:`SHUT_IN_MONTHS` reported months: a zero forecast (the daily
  method's rule, on months).
* ``inactive`` — the last report is more than :data:`STALE_MONTHS`
  months older than the portfolio's latest month: a zero forecast.
* An engineer may REPLACE a stream's forecast with their own parameters
  (method ``manual``: qi is the calendar-day rate at the anchor month,
  no anchor ratio, zero before the anchor — a future anchor is a
  restart) and may LOCK a stream. Manual and locked streams are handed
  back in through ``keep`` and are never refitted; a manual stream also
  overrides the shut-in / inactive / too-short classes.
* skipped, with the reason — fewer than :data:`MIN_PRODUCING_MONTHS`
  producing months, or no stream that is both fitted and at least
  :data:`MIN_MONTHS_PAST_PEAK` months past its peak (a well still
  cleaning up has no decline to scale). Never a silent zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from boxfit.cumulative import cum_modified_hyperbolic
from boxfit.fit import detect_at_bound
from boxfit.types import ForecastResult
from boxfit.well import detect_stream_peaks, fit_well_streams

TRAIL_MONTHS = 6
MIN_PRODUCING_MONTHS = 12
MIN_MONTHS_PAST_PEAK = 6
SHUT_IN_MONTHS = 12
STALE_MONTHS = 6
HORIZON_YEARS = 50
MAX_MONTHS = 600
# Review flags only — the ratio is applied whatever its size.
ANCHOR_LOW, ANCHOR_HIGH = 0.7, 1.3
WATER_DI_HI = 12.0
STREAMS: tuple[str, ...] = ("oil", "gas", "water")
VOLUME_COL = {"oil": "oil_bbl", "gas": "gas_mcf", "water": "water_bbl"}

METHOD_ANCHORED = "anchored_fit"
METHOD_ZERO = "zero"
METHOD_MANUAL = "manual"
FORECAST_METHODS = (METHOD_ANCHORED, METHOD_MANUAL)
DAYS_PER_MONTH = 365.25 / 12.0
SKIP_SHORT = "fewer than 12 producing months"
SKIP_NO_DECLINE = "no stream both fitted and 6+ months past its peak"
SKIP_NO_PRODUCTION = "no monthly production"


def month_index(d: date) -> int:
    return d.year * 12 + d.month - 1


def month_of(index: int) -> date:
    return date(index // 12, index % 12 + 1, 1)


@dataclass(frozen=True)
class StreamForecast:
    """One stream's anchored forecast. Rates are calendar-day."""

    stream: str
    method: str  # anchored_fit | zero
    qi: float | None = None  # fitted, BEFORE the anchor ratio
    di: float | None = None  # nominal, per year
    b: float | None = None
    df: float | None = None
    peak_month: date | None = None
    anchor_ratio: float | None = None
    trailing_rate: float | None = None  # reported, calendar-day, trailing window
    fit_r2: float | None = None
    flags: tuple[str, ...] = ()
    # Review state (the PDP tab). ``tail_ratio`` = reported / forecast-model
    # volume over the trailing window: 1.0 by construction on an anchored
    # fit, a real diagnostic on a manual or carried-over stream.
    locked: bool = False
    tail_ratio: float | None = None
    previous: dict[str, Any] | None = None  # the machine fit a manual edit replaced
    # Where engineer-set parameters came from, when they were a suggestion
    # (the same-bench offset cohort that lent Di) — provenance only.
    basis: dict[str, Any] | None = None

    @property
    def forecasts(self) -> bool:
        return self.method in FORECAST_METHODS and bool(self.qi) and self.peak_month is not None

    def to_json(self) -> dict[str, Any]:
        return {
            "stream": self.stream,
            "method": self.method,
            "qi": self.qi,
            "di": self.di,
            "b": self.b,
            "df": self.df,
            "peak_month": self.peak_month.isoformat() if self.peak_month else None,
            "anchor_ratio": self.anchor_ratio,
            "trailing_rate": self.trailing_rate,
            "fit_r2": self.fit_r2,
            "flags": list(self.flags),
            "locked": self.locked,
            "tail_ratio": self.tail_ratio,
            "previous": self.previous,
            "basis": self.basis,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> StreamForecast:
        return cls(
            stream=str(raw["stream"]),
            method=str(raw["method"]),
            qi=raw.get("qi"),
            di=raw.get("di"),
            b=raw.get("b"),
            df=raw.get("df"),
            peak_month=date.fromisoformat(raw["peak_month"]) if raw.get("peak_month") else None,
            anchor_ratio=raw.get("anchor_ratio"),
            trailing_rate=raw.get("trailing_rate"),
            fit_r2=raw.get("fit_r2"),
            flags=tuple(raw.get("flags") or ()),
            locked=bool(raw.get("locked", False)),
            tail_ratio=raw.get("tail_ratio"),
            previous=raw.get("previous"),
            basis=raw.get("basis"),
        )


@dataclass(frozen=True)
class WellForecast:
    status: str  # producing | shut_in | inactive
    data_through: date  # first day of the last reported month
    first_prod: date
    streams: dict[str, StreamForecast] = field(default_factory=dict)
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Skipped:
    reason: str


def model_month_volumes(
    qi: float, di: float, b: float, df: float, k_first: int, n: int
) -> np.ndarray[Any, np.dtype[np.float64]]:
    """Exact volume of months ``k_first .. k_first + n - 1`` after the
    peak month (k = 0 is the peak month), on the fit's clock: month k
    spans [k/12, (k+1)/12] years. Months before the peak month (k < 0)
    are zero — the model does not exist before its anchor."""
    edges = np.maximum(np.arange(k_first, k_first + n + 1, dtype=float), 0.0) / 12.0
    cum = cum_modified_hyperbolic(edges, qi, di, b, df)
    return np.maximum(np.diff(cum), 0.0)


def forecast_month_count(data_through: date, first_prod: date) -> int:
    """Months from the one after ``data_through`` through first
    production + 50 yr — at least 1, at most 600."""
    last = month_index(first_prod) + HORIZON_YEARS * 12
    return max(1, min(MAX_MONTHS, last - month_index(data_through)))


def stream_volumes(sf: StreamForecast, data_through: date, n: int) -> list[float]:
    """The stream's forecast volumes for the ``n`` months after
    ``data_through`` (zeros for a ``zero`` stream)."""
    return [float(v) for v in applied_volumes(sf, month_index(data_through) + 1, n)]


def applied_volumes(
    sf: StreamForecast, first_month: int, n: int
) -> np.ndarray[Any, np.dtype[np.float64]]:
    """Volumes the stream's forecast MODEL gives for the ``n`` calendar
    months from month index ``first_month`` — the fit times its anchor
    ratio, or the manual curve as set. Zeros for a ``zero`` stream and
    before the anchor month."""
    if not sf.forecasts or sf.qi is None or sf.di is None or sf.peak_month is None:
        return np.zeros(n)
    k_first = first_month - month_index(sf.peak_month)
    vols = model_month_volumes(sf.qi, sf.di, sf.b or 1.0, sf.df or 0.08, k_first, n)
    return vols * (sf.anchor_ratio if sf.anchor_ratio is not None else 1.0)


def _trailing(stream: str, m: pd.DataFrame) -> tuple[float, float, int]:
    """(reported volume, calendar days, month count) of the trailing window."""
    tail = m.tail(TRAIL_MONTHS)
    days = float(sum(pd.Timestamp(d).days_in_month for d in tail["prod_date"]))
    return float(tail[VOLUME_COL[stream]].sum()), days, len(tail)


def with_tail(sf: StreamForecast, m: pd.DataFrame) -> StreamForecast:
    """Refresh a kept (manual / locked) stream's trailing rate and tail
    ratio against the current production; parameters are untouched. The
    ratio covers only the trailing months the curve exists in (a manual
    curve anchored inside the window is not charged for the months before
    its anchor); None when it starts after the last reported month."""
    ms = m.sort_values("prod_date")
    tail = ms.tail(TRAIL_MONTHS)
    actual, days, n = _trailing(sf.stream, ms)
    last = pd.Timestamp(ms["prod_date"].iloc[-1])
    first = month_index(date(last.year, last.month, 1)) - n + 1
    model = applied_volumes(sf, first, n)
    live = model > 0
    reported = float(tail[VOLUME_COL[sf.stream]].to_numpy(dtype=float)[live].sum())
    return replace(
        sf,
        trailing_rate=actual / days if days > 0 else None,
        tail_ratio=(reported / float(model[live].sum())) if live.any() else None,
    )


def manual_stream(
    stream: str,
    *,
    qi: float,
    di: float,
    b: float,
    df: float,
    anchor_month: date,
    previous: dict[str, Any] | None = None,
    basis: dict[str, Any] | None = None,
) -> StreamForecast:
    """Engineer-set parameters: ``qi`` is the calendar-day rate at the
    start of ``anchor_month``; no anchor ratio is applied."""
    return StreamForecast(
        stream=stream,
        method=METHOD_MANUAL,
        qi=float(qi),
        di=float(di),
        b=float(b),
        df=float(df),
        peak_month=date(anchor_month.year, anchor_month.month, 1),
        anchor_ratio=1.0,
        previous=previous,
        basis=basis,
    )


@dataclass(frozen=True)
class Suggestion:
    """Manual parameters proposed for a stream the method cannot fit."""

    qi: float  # calendar-day rate at the start of ``anchor_month``
    di: float  # the cohort's from-peak Di, nominal per year, unchanged
    b: float
    df: float
    anchor_month: date  # the stream's OWN peak month
    months_past_peak: int
    window_months: int  # trailing months at or after the peak that set the level


def suggest_from_cohort(
    stream: str, monthly: pd.DataFrame, *, cohort_di: float, b: float, df: float
) -> Suggestion | None:
    """The anchored method with a BORROWED shape, for a well too young to
    fit: the decline of same-bench offsets (``cohort_di`` — their median
    from-peak Di — with ``b``) placed on the stream's own peak month,
    scaled so the model matches the reported volume of the trailing
    :data:`TRAIL_MONTHS` months. Months before the peak are left out of
    both sides (a well that peaked inside the window). None when the
    stream has no real peak or no volume to scale to."""
    m = monthly.sort_values("prod_date").reset_index(drop=True)
    p = detect_stream_peaks(m).get(stream)
    if p is None or cohort_di <= 0:
        return None
    peak = date(p.peak_month_date.year, p.peak_month_date.month, 1)
    tail = m.tail(TRAIL_MONTHS)
    last = pd.Timestamp(tail["prod_date"].iloc[-1])
    k_last = month_index(date(last.year, last.month, 1)) - month_index(peak)
    k0 = k_last - len(tail) + 1
    unit = model_month_volumes(1.0, cohort_di, b, df, k0, len(tail))
    live = np.arange(k0, k0 + len(tail)) >= 0
    actual = float(tail[VOLUME_COL[stream]].to_numpy(dtype=float)[live].sum())
    model = float(unit[live].sum())
    if actual <= 0 or model <= 0:
        return None
    return Suggestion(
        qi=actual / model,
        di=float(cohort_di),
        b=float(b),
        df=float(df),
        anchor_month=peak,
        months_past_peak=int(k_last),
        window_months=int(live.sum()),
    )


def _anchor_stream(
    stream: str, r: ForecastResult, m: pd.DataFrame, dt_idx: int
) -> StreamForecast | None:
    """Scale the fit to the trailing reported months. None = the stream
    cannot be anchored (still near its peak)."""
    if r.peak_month_date is None or not r.di_initial or not r.qi:
        return None
    peak = date(r.peak_month_date.year, r.peak_month_date.month, 1)
    k_last = dt_idx - month_index(peak)
    if k_last < MIN_MONTHS_PAST_PEAK:
        return None
    tail = m.tail(TRAIL_MONTHS)
    actual = float(tail[VOLUME_COL[stream]].sum())
    days = float(sum(pd.Timestamp(d).days_in_month for d in tail["prod_date"]))
    b, df = float(r.b or 1.0), float(r.df_terminal or 0.08)
    k0 = k_last - len(tail) + 1
    model = float(model_month_volumes(float(r.qi), float(r.di_initial), b, df, k0, len(tail)).sum())
    if actual <= 0 or model <= 0:
        return StreamForecast(
            stream=stream,
            method=METHOD_ZERO,
            peak_month=peak,
            trailing_rate=0.0,
            flags=("no_recent_volume",),
        )
    ratio = actual / model
    flags: list[str] = []
    if ratio < ANCHOR_LOW:
        flags.append("anchor_low")
    elif ratio > ANCHOR_HIGH:
        flags.append("anchor_high")
    # Di pinned at a fit bound: the decline SHAPE is the bound, not the
    # well. (b at a bound is the norm on these fits and is not flagged.)
    _any, note = detect_at_bound(
        qi=float(r.qi),
        di=float(r.di_initial),
        b=None,
        peak_rate=float(r.peak_rate or 0.0),
        **({"di_hi": WATER_DI_HI} if stream == "water" else {}),
    )
    if note and "Di at" in note:
        flags.append("di_at_bound")
    return StreamForecast(
        stream=stream,
        method=METHOD_ANCHORED,
        qi=float(r.qi),
        di=float(r.di_initial),
        b=b,
        df=df,
        peak_month=peak,
        anchor_ratio=ratio,
        trailing_rate=actual / days if days > 0 else None,
        fit_r2=float(r.fit_r2) if r.fit_r2 is not None else None,
        flags=tuple(flags),
        tail_ratio=1.0,
    )


def forecast_well(
    monthly: pd.DataFrame,
    *,
    as_of: date,
    subbasin: str | None = None,
    formation_blueox: str | None = None,
    api10: str | None = None,
    streams: Sequence[str] = STREAMS,
    keep: Mapping[str, StreamForecast] | None = None,
) -> WellForecast | Skipped:
    """Anchored monthly PDP forecast for one well.

    ``monthly`` — the production_monthly-shaped frame, NULLs already
    coalesced (``boxfit.well.prepare_monthly``), one row per reported
    month. ``as_of`` — the portfolio's latest reported month (decides
    ``inactive``). ``streams`` — which streams may be forecast (the
    caller may narrow them; the deal run asks for all three). ``keep``
    — streams the engineer set by hand or locked: used as they are,
    never refitted.
    """
    kept = {s: sf for s, sf in (keep or {}).items() if s in STREAMS}
    manual = {s: sf for s, sf in kept.items() if sf.method == METHOD_MANUAL}
    if monthly.empty:
        return Skipped(SKIP_NO_PRODUCTION)
    m = monthly.sort_values("prod_date").reset_index(drop=True)
    hc = m["oil_bbl"] + m["gas_mcf"]
    if int((hc > 0).sum()) == 0:
        return Skipped(SKIP_NO_PRODUCTION)
    first = pd.Timestamp(m.loc[hc > 0, "prod_date"].iloc[0])
    last = pd.Timestamp(m["prod_date"].iloc[-1])
    first_prod, data_through = date(first.year, first.month, 1), date(last.year, last.month, 1)
    dt_idx = month_index(data_through)

    def _manual_only(flag: str) -> WellForecast:
        # The engineer's parameters stand in for a class the method would
        # zero or skip (a restart, a well too young to fit).
        return WellForecast(
            status="producing",
            data_through=data_through,
            first_prod=first_prod,
            streams={s: with_tail(sf, m) for s, sf in manual.items()},
            flags=("manual_only", flag),
        )

    def _zero(status: str, flag: str) -> WellForecast:
        if manual:
            return _manual_only(flag)
        return WellForecast(
            status=status,
            data_through=data_through,
            first_prod=first_prod,
            streams={s: StreamForecast(stream=s, method=METHOD_ZERO) for s in ("oil", "gas")},
            flags=(flag,),
        )

    if month_index(as_of) - dt_idx > STALE_MONTHS:
        return _zero("inactive", "no_report_in_6_months")
    if float(hc.tail(SHUT_IN_MONTHS).sum()) <= 0:
        return _zero("shut_in", "no_production_in_12_months")
    if int((hc > 0).sum()) < MIN_PRODUCING_MONTHS:
        return _manual_only("fewer_than_12_producing_months") if manual else Skipped(SKIP_SHORT)

    need_fit = [s for s in STREAMS if s in streams and s not in kept]
    fits = (
        fit_well_streams(m, subbasin=subbasin, formation_blueox=formation_blueox, api10=api10)
        if need_fit
        else {}
    )
    out: dict[str, StreamForecast] = {}
    flags: list[str] = []
    for s in STREAMS:
        if s in kept:
            out[s] = with_tail(kept[s], m)
            continue
        if s not in streams:
            continue
        r = fits.get(s)
        sf = _anchor_stream(s, r, m, dt_idx) if r is not None else None
        if sf is None:
            flags.append(f"no_{s}_forecast")
            continue
        out[s] = sf
    if not any(sf.forecasts for k, sf in out.items() if k in ("oil", "gas")):
        return Skipped(SKIP_NO_DECLINE)
    return WellForecast(
        status="producing",
        data_through=data_through,
        first_prod=first_prod,
        streams=out,
        flags=tuple(flags),
    )

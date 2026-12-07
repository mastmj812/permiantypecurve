"""PDP forecast from public monthly production (forecasting/pdp_monthly)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
from boxfit.cumulative import cum_modified_hyperbolic
from boxfit.well import MONTHLY_COLUMNS, prepare_monthly

from app.forecasting.pdp_monthly import (
    DAYS_PER_MONTH,
    METHOD_ANCHORED,
    METHOD_MANUAL,
    METHOD_ZERO,
    SKIP_NO_DECLINE,
    SKIP_NO_PRODUCTION,
    SKIP_SHORT,
    Skipped,
    StreamForecast,
    WellForecast,
    forecast_month_count,
    forecast_well,
    manual_stream,
    model_month_volumes,
    month_index,
    month_of,
    stream_volumes,
)

QI, DI, B, DF = 900.0, 1.6, 1.0, 0.08  # Di nominal 1.6/yr = 62 % 1-yr effective at b = 1


def _well(
    n_months: int,
    *,
    level: float = 1.0,
    last_level: float | None = None,
    first: date = date(2021, 1, 1),
    gor: float = 3.0,
    wor: float = 2.0,
) -> pd.DataFrame:
    """A well that peaks in its first month and follows the model
    exactly, x ``level`` (x ``last_level`` over its final 6 months)."""
    vols = model_month_volumes(QI, DI, B, DF, 0, n_months) * level
    if last_level is not None:
        vols[-6:] *= last_level / level
    dates = [month_of(month_index(first) + k) for k in range(n_months)]
    days = np.array([pd.Timestamp(d).days_in_month for d in dates], dtype=float)
    df = pd.DataFrame(
        {
            "prod_date": dates,
            "oil_bbl": vols,
            "gas_mcf": vols * gor,
            "water_bbl": vols * wor,
            "producing_days": days,
            "rate_calday_bopd": vols / days,
            "rate_calday_mcfd": vols * gor / days,
            "rate_calday_bwpd": vols * wor / days,
        }
    )
    return prepare_monthly(df[list(MONTHLY_COLUMNS)])


def test_month_volumes_are_exact_integrals_on_the_fit_clock() -> None:
    v = model_month_volumes(QI, DI, B, DF, 0, 600)
    total = cum_modified_hyperbolic(np.array([50.0]), QI, DI, B, DF)[0]
    assert v.sum() == pytest.approx(total, rel=1e-9)
    assert v[0] > v[1] > v[11] > 0
    # month 60 alone
    assert model_month_volumes(QI, DI, B, DF, 60, 1)[0] == pytest.approx(v[60])


def test_month_count_runs_to_the_fifty_year_horizon() -> None:
    assert forecast_month_count(date(2026, 9, 1), date(2021, 1, 1)) == 532  # Oct 2026 .. Jan 2071
    assert forecast_month_count(date(2026, 9, 1), date(2026, 1, 1)) == 592
    assert forecast_month_count(date(2026, 9, 1), date(1970, 1, 1)) == 1  # past its horizon
    assert forecast_month_count(date(2020, 1, 1), date(2040, 1, 1)) == 600  # capped


def test_a_well_on_its_own_curve_anchors_at_one() -> None:
    m = _well(60)
    f = forecast_well(m, as_of=date(2025, 12, 1), subbasin="Delaware")
    assert isinstance(f, WellForecast) and f.status == "producing"
    assert (f.first_prod, f.data_through) == (date(2021, 1, 1), date(2025, 12, 1))
    oil = f.streams["oil"]
    assert oil.method == METHOD_ANCHORED and oil.peak_month == date(2021, 1, 1)
    assert oil.anchor_ratio == pytest.approx(1.0, abs=0.03)
    # the next 12 months equal the generating curve's months 60-71
    nxt = stream_volumes(oil, f.data_through, 12)
    assert sum(nxt) == pytest.approx(model_month_volumes(QI, DI, B, DF, 60, 12).sum(), rel=0.03)
    # trailing rate is calendar-day: reported volume / calendar days
    tail = m.tail(6)
    assert oil.trailing_rate == pytest.approx(tail.oil_bbl.sum() / 184, rel=1e-9)
    # every stream on its own fit
    assert f.streams["gas"].anchor_ratio == pytest.approx(1.0, abs=0.03)
    assert set(f.streams) == {"oil", "gas", "water"}


def test_the_level_follows_the_last_six_months_not_the_peak() -> None:
    """A well running 40 % under its from-peak curve for the last half
    year: the forecast starts from where the well IS."""
    m = _well(60, last_level=0.6)
    f = forecast_well(m, as_of=date(2025, 12, 1), subbasin="Delaware")
    assert isinstance(f, WellForecast)
    oil = f.streams["oil"]
    nxt = stream_volumes(oil, f.data_through, 6)
    prior = float(m.tail(6).oil_bbl.sum())
    # next six months continue DOWN from the last six, never back up to the fit
    assert 0.80 * prior < sum(nxt) < prior
    assert oil.anchor_ratio is not None and oil.anchor_ratio < 0.75
    assert "anchor_low" in oil.flags
    up = forecast_well(_well(60, last_level=1.5), as_of=date(2025, 12, 1), subbasin="Delaware")
    assert isinstance(up, WellForecast) and "anchor_high" in up.streams["oil"].flags


def test_water_is_left_out_when_not_asked_for() -> None:
    f = forecast_well(_well(60), as_of=date(2025, 12, 1), streams=("oil", "gas"))
    assert isinstance(f, WellForecast) and set(f.streams) == {"oil", "gas"}
    assert f.flags == ()


def test_shut_in_and_inactive_are_zero_forecasts_not_skips() -> None:
    m = _well(48)
    dead = pd.concat(
        [
            m,
            m.tail(12).assign(
                prod_date=[month_of(month_index(date(2025, 1, 1)) + k) for k in range(12)],
                oil_bbl=0.0,
                gas_mcf=0.0,
                water_bbl=0.0,
                rate_calday_bopd=0.0,
                rate_calday_mcfd=0.0,
                rate_calday_bwpd=0.0,
            ),
        ],
        ignore_index=True,
    )
    f = forecast_well(dead, as_of=date(2025, 12, 1))
    assert isinstance(f, WellForecast) and f.status == "shut_in"
    assert f.streams["oil"].method == METHOD_ZERO
    assert stream_volumes(f.streams["oil"], f.data_through, 3) == [0.0, 0.0, 0.0]
    # last report Dec 2024, portfolio at Sep 2025: nine months silent
    f = forecast_well(m, as_of=date(2025, 9, 1))
    assert isinstance(f, WellForecast) and f.status == "inactive"
    assert f.flags == ("no_report_in_6_months",)
    # six months silent is still a live well
    assert forecast_well(m, as_of=date(2025, 6, 1)).status == "producing"  # type: ignore[union-attr]


def test_wells_without_a_usable_decline_are_skipped_with_the_reason() -> None:
    assert forecast_well(_well(9), as_of=date(2021, 9, 1)) == Skipped(SKIP_SHORT)
    empty = _well(12).iloc[0:0]
    assert forecast_well(empty, as_of=date(2025, 1, 1)) == Skipped(SKIP_NO_PRODUCTION)
    # a well whose streams all peak in the last few months (still cleaning up)
    m = _well(14)
    ramp = np.linspace(0.2, 1.0, 14)
    for c in (
        "oil_bbl",
        "gas_mcf",
        "water_bbl",
        "rate_calday_bopd",
        "rate_calday_mcfd",
        "rate_calday_bwpd",
    ):
        m[c] = m[c].to_numpy()[0] * ramp
    assert forecast_well(m, as_of=date(2022, 2, 1)) == Skipped(SKIP_NO_DECLINE)


def test_stream_json_round_trips() -> None:
    f = forecast_well(_well(60), as_of=date(2025, 12, 1))
    assert isinstance(f, WellForecast)
    oil = f.streams["oil"]
    again = StreamForecast.from_json(oil.to_json())
    assert again == oil
    assert stream_volumes(again, f.data_through, 24) == stream_volumes(oil, f.data_through, 24)


def test_only_a_pinned_di_is_flagged_at_bound() -> None:
    """b at a bound is the norm on monthly fits; flagging it would mark
    nearly every well (573 of 578 on Summit's first run)."""
    f = forecast_well(_well(60), as_of=date(2025, 12, 1), subbasin="Delaware")
    assert isinstance(f, WellForecast)
    assert "di_at_bound" not in f.streams["oil"].flags  # Di 1.6 is well inside [0.5, 4.0]
    known = {"anchor_low", "anchor_high", "di_at_bound"}
    assert all(fl in known for sf in f.streams.values() for fl in sf.flags)


# --- review state: engineer-set and locked streams ---------------------------


def test_a_manual_stream_is_its_own_curve_and_zero_before_its_anchor() -> None:
    # qi is the calendar-day rate at the anchor month; Di 0.2/yr nominal
    # = 16.7 % 1-yr effective at b = 1. A future anchor is a restart.
    sf = manual_stream("oil", qi=100.0, di=0.2, b=1.0, df=0.08, anchor_month=date(2026, 3, 15))
    assert (sf.method, sf.peak_month, sf.anchor_ratio) == (METHOD_MANUAL, date(2026, 3, 1), 1.0)
    vols = stream_volumes(sf, date(2025, 12, 1), 6)  # Jan .. Jun 2026
    assert vols[:2] == [0.0, 0.0]
    assert vols[2] == pytest.approx(100.0 * DAYS_PER_MONTH, rel=0.01)
    assert vols[2] > vols[3] > vols[4] > 0
    assert StreamForecast.from_json(sf.to_json()) == sf


def test_kept_streams_are_not_refitted_and_report_their_tail_ratio() -> None:
    first = forecast_well(_well(48), as_of=date(2024, 12, 1), streams=("oil", "gas"))
    assert isinstance(first, WellForecast)
    locked = StreamForecast.from_json({**first.streams["oil"].to_json(), "locked": True})
    manual = manual_stream("gas", qi=500.0, di=0.3, b=1.0, df=0.08, anchor_month=date(2024, 12, 1))
    # six more months at HALF the old level: an unkept oil stream would re-anchor near 0.5
    later = forecast_well(
        _well(54, last_level=0.5),
        as_of=date(2025, 6, 1),
        streams=("oil", "gas"),
        keep={"oil": locked, "gas": manual},
    )
    assert isinstance(later, WellForecast)
    oil, gas = later.streams["oil"], later.streams["gas"]
    assert (oil.qi, oil.di, oil.b, oil.anchor_ratio, oil.locked) == (
        locked.qi,
        locked.di,
        locked.b,
        locked.anchor_ratio,
        True,
    )
    assert oil.tail_ratio == pytest.approx(0.5, abs=0.03)  # reported / the kept curve
    assert gas.method == METHOD_MANUAL and (gas.qi, gas.di) == (500.0, 0.3)
    assert gas.tail_ratio is not None and gas.trailing_rate is not None


def test_manual_parameters_override_the_zero_and_too_short_classes() -> None:
    restart = manual_stream("oil", qi=80.0, di=0.4, b=1.0, df=0.08, anchor_month=date(2026, 6, 1))
    dead = _well(40)
    dead.loc[dead.index[-14:], ["oil_bbl", "gas_mcf", "water_bbl"]] = 0.0
    f = forecast_well(dead, as_of=date(2024, 4, 1), keep={"oil": restart})
    assert isinstance(f, WellForecast) and f.status == "producing"
    assert set(f.streams) == {"oil"} and "manual_only" in f.flags
    young = forecast_well(_well(8), as_of=date(2021, 8, 1), keep={"oil": restart})
    assert isinstance(young, WellForecast) and "fewer_than_12_producing_months" in young.flags
    # a LOCKED machine stream does not: a dead well stays a zero forecast
    f0 = forecast_well(_well(60), as_of=date(2025, 12, 1), streams=("oil",))
    assert isinstance(f0, WellForecast)
    kept = StreamForecast.from_json({**f0.streams["oil"].to_json(), "locked": True})
    z = forecast_well(dead, as_of=date(2024, 4, 1), keep={"oil": kept})
    assert isinstance(z, WellForecast) and z.status == "shut_in"


def test_a_manual_curve_is_only_compared_over_the_months_it_exists() -> None:
    from app.forecasting.pdp_monthly import with_tail

    m = _well(48)  # Jan 2021 .. Dec 2024
    last = float(m["oil_bbl"].iloc[-1]) / DAYS_PER_MONTH
    # anchored at the LAST reported month at that month's own rate: ratio ~1, not ~6
    at_end = manual_stream("oil", qi=last, di=0.3, b=1.0, df=0.08, anchor_month=date(2024, 12, 1))
    assert with_tail(at_end, m).tail_ratio == pytest.approx(1.0, abs=0.05)
    future = manual_stream("oil", qi=last, di=0.3, b=1.0, df=0.08, anchor_month=date(2025, 6, 1))
    assert with_tail(future, m).tail_ratio is None


# --- a borrowed decline for a well too young to fit ---------------------------


def test_cohort_suggestion_sits_on_the_wells_own_peak_and_matches_the_last_six_months() -> None:
    from app.forecasting.pdp_monthly import applied_volumes, suggest_from_cohort

    m = _well(8, level=0.7)  # follows QI x 0.7 on DI / B from Jan 2021
    s = suggest_from_cohort("oil", m, cohort_di=DI, b=B, df=DF)
    assert s is not None
    # the well IS the cohort shape: the suggestion recovers its level, on its own peak
    assert (s.anchor_month, s.months_past_peak, s.window_months) == (date(2021, 1, 1), 7, 6)
    assert s.qi == pytest.approx(QI * 0.7, rel=1e-6) and (s.di, s.b) == (DI, B)
    # a steeper cohort still reproduces the trailing six months' volume exactly
    steep = suggest_from_cohort("oil", m, cohort_di=3.0, b=1.1, df=DF)
    assert steep is not None and steep.qi > s.qi
    sf = manual_stream(
        "oil", qi=steep.qi, di=steep.di, b=steep.b, df=steep.df, anchor_month=steep.anchor_month
    )
    got = float(applied_volumes(sf, month_index(date(2021, 3, 1)), 6).sum())
    assert got == pytest.approx(float(m["oil_bbl"].iloc[-6:].sum()), rel=1e-9)


def test_cohort_suggestion_ignores_months_before_a_late_peak() -> None:
    from app.forecasting.pdp_monthly import suggest_from_cohort

    m = _well(8)
    # ramp-up: the first five months are small, the peak is the sixth month (Jun 2021)
    for col in ("oil_bbl", "rate_calday_bopd"):
        top = float(m[col].iloc[0])
        m.loc[m.index[:5], col] = top * 0.05
        m.loc[m.index[5:], col] = [top * f for f in (1.0, 0.85, 0.75)]
    s = suggest_from_cohort("oil", m, cohort_di=DI, b=B, df=DF)
    assert s is not None
    assert (s.anchor_month, s.months_past_peak, s.window_months) == (date(2021, 6, 1), 2, 3)
    dead = _well(8)
    dead[["gas_mcf", "rate_calday_mcfd"]] = 0.0
    assert suggest_from_cohort("gas", dead, cohort_di=DI, b=B, df=DF) is None

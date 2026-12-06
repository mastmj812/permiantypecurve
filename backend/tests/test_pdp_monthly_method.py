"""PDP forecast from public monthly production (forecasting/pdp_monthly)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest
from boxfit.cumulative import cum_modified_hyperbolic
from boxfit.well import MONTHLY_COLUMNS, prepare_monthly

from app.forecasting.pdp_monthly import (
    METHOD_ANCHORED,
    METHOD_ZERO,
    SKIP_NO_DECLINE,
    SKIP_NO_PRODUCTION,
    SKIP_SHORT,
    Skipped,
    StreamForecast,
    WellForecast,
    forecast_month_count,
    forecast_well,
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

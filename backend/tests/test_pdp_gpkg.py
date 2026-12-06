"""PDP forecasts on the v2 grid (app/pdp/gpkg): forecast months only."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.forecasting import daily
from app.pdp.export import build_well
from app.pdp.gpkg import MAX_MONTHS, _status, forecast_months, next_month


def test_month_one_is_the_first_full_month_after_the_last_report() -> None:
    assert next_month(date(2026, 12, 15)) == date(2027, 1, 1)
    horizon = date(2071, 3, 9)
    for through in (date(2026, 10, 31), date(2026, 10, 15), date(2026, 10, 1)):
        months = forecast_months(through, horizon)
        assert months[0] == date(2026, 11, 1)
        assert months[-1] == date(2071, 3, 1)  # through the horizon's month
        assert len(months) == 533


def test_length_is_capped_and_never_empty() -> None:
    assert len(forecast_months(date(2026, 10, 31), date(2090, 1, 1))) == MAX_MONTHS
    # a well already past its 50-yr horizon still gets one (zero) month
    assert forecast_months(date(2026, 10, 31), date(2020, 1, 1)) == [date(2026, 11, 1)]


def test_status_reads_the_shut_in_class_then_the_sellers_category() -> None:
    assert _status("shut_in", "1PDP") == "shut_in"
    assert _status("daily_fit", "2PDNP") == "pdnp"
    assert _status("daily_fit", "1PDP") == "producing"
    assert _status(None, None) == "producing"


def test_the_grid_carries_no_seller_actuals() -> None:
    """A stream with NO forecast row is zero on the v2 grid even though
    the seller reported volumes right up to the last day: nothing before
    month 1 can leak in, and month 1 is forecast only."""
    days = pd.date_range("2026-01-01", "2026-10-15", freq="D")
    raw = pd.DataFrame(
        {
            "prod_date": days.date,
            "oil_bbl": np.full(len(days), 500.0),
            "gas_mcf": np.full(len(days), 1500.0),
            "water_bbl": np.full(len(days), 900.0),
            "choke": np.nan,
            "tbg_psi": np.nan,
            "csg_psi": np.nan,
        }
    )
    params = {"qi": 400.0, "Di": 0.6, "b": 1.0, "Df": 0.08}
    oil = SimpleNamespace(
        params=params,
        anchor_date=date(2026, 1, 1),
        uptime_factor=0.9,
        method="daily_fit",
        locked=True,
        review_flags=[],
        diagnostics={"first_prod": "2026-01-01", "horizon_years": 50.0},
    )
    months = forecast_months(date(2026, 10, 15), date(2075, 12, 31))
    well = build_well("4232912345", "TEST 1H", {"oil": oil}, raw, months)  # type: ignore[dict-item]
    assert well.methods == {"oil": "daily_fit", "gas": "none", "water": "none"}
    assert sum(well.volumes["gas"]) == 0.0 and sum(well.volumes["water"]) == 0.0
    nov = pd.date_range("2026-11-01", "2026-11-30", freq="D")
    expect = float(np.sum(daily.model_rate(params, date(2026, 1, 1), nov)) * 0.9)
    assert well.volumes["oil"][0] == expect
    # declining on a per-day basis (December has a day more than November)
    assert 0 < well.volumes["oil"][1] / 31 < well.volumes["oil"][0] / 30 < 500.0

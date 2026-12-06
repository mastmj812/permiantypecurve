"""Monthly PDP run service + its place in the v2 export (DB-free)."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from app.exports.blueox_gpkg_context import read_well_interests
from app.forecasting import pdp_monthly as method
from app.pdp import gpkg as pdp_gpkg
from app.pdp import monthly
from app.pdp.export import PdpExportError
from tests.test_pdp_monthly_method import _well

_DEAL = SimpleNamespace(id=uuid.uuid4(), name="Summit", pdp_config=None)
# api10, name, operator, basin, bench, county, tvd, lateral, lon, lat, wkt
_HDR = (
    "4232912345",
    "UNIVERSITY 7 1H",
    "Pioneer",
    "midland",
    "WCB_1",
    "Reagan",
    8900.0,
    9800.0,
    -101.4,
    31.2,
    "LINESTRING(-101.4 31.2,-101.4 31.23)",
)


def test_land_well_interests_sum_per_well(tmp_path: Path) -> None:
    path = tmp_path / "land.gpkg"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE well_interests (api10 TEXT, int_type TEXT, wi REAL, nri REAL)")
    conn.executemany(
        "INSERT INTO well_interests VALUES (?, ?, ?, ?)",
        [
            ("4232912345", "WI", 0.25, 0.1875),
            ("4232912345", "RI", 0.0, 0.01),
            ("3001540936", "RI", None, 0.000625),
            ("", "RI", 0.0, 0.5),
        ],
    )
    conn.commit()
    conn.close()
    got = read_well_interests(path.read_bytes())
    assert got["4232912345"] == {"wi": 0.25, "nri": pytest.approx(0.1975), "rows": 2.0}
    assert got["3001540936"]["nri"] == 0.000625 and set(got) == {"4232912345", "3001540936"}
    empty = tmp_path / "none.gpkg"
    sqlite3.connect(empty).execute("CREATE TABLE units (unit_id TEXT)").connection.commit()
    assert read_well_interests(empty.read_bytes()) == {}


def test_texas_wells_get_no_water() -> None:
    assert monthly.allowed_streams("4232912345") == ("oil", "gas")
    assert monthly.allowed_streams("3001540936") == ("oil", "gas", "water")


def _review(api10: str, status: str, rate: float | None, nri: float, **kw: Any) -> dict[str, Any]:
    return {
        "api10": api10,
        "status": status,
        "skip_reason": kw.get("skip"),
        "oil_rate": rate,
        "net_oil_rate": (rate or 0.0) * nri,
        "nri": nri,
        "oil_anchor": kw.get("anchor"),
        "flags": kw.get("flags", []),
        "data_through": kw.get("through"),
    }


def test_summary_counts_net_rate_and_skip_reasons() -> None:
    rows = [
        _review(
            "1",
            "producing",
            200.0,
            0.10,
            anchor=0.6,
            flags=["oil:anchor_low", "gas:anchor_high"],
            through="2026-09",
        ),
        _review(
            "2", "producing", 100.0, 0.01, anchor=1.0, flags=["gas:anchor_low"], through="2026-10"
        ),
        _review("3", "shut_in", 0.0, 0.05),
        _review("4", "skipped", None, 0.2, skip=monthly.SKIP_DUC),
        _review("5", "skipped", None, 0.2, skip=monthly.SKIP_DUC),
    ]
    s = monthly.summarize(rows)
    assert (s["n_wells"], s["n_forecast"]) == (5, 3)
    assert s["by_status"] == {"producing": 2, "shut_in": 1, "skipped": 2}
    assert s["skip_reasons"] == {monthly.SKIP_DUC: 2}
    assert s["net_oil_rate"] == pytest.approx(21.0) and s["gross_oil_rate"] == 300.0
    assert s["n_anchor_flagged"] == 1 and s["data_through"] == "2026-10"
    assert s["top100_net_share"] == 1.0


def _monthly_row(api10: str, status: str = "producing") -> SimpleNamespace:
    f = method.forecast_well(_well(60), as_of=date(2025, 12, 1), streams=("oil", "gas"))
    assert isinstance(f, method.WellForecast)
    return SimpleNamespace(
        api10=api10,
        status=status,
        data_through=f.data_through,
        first_prod=f.first_prod,
        streams={s: sf.to_json() for s, sf in f.streams.items()},
        created_at=datetime(2026, 12, 5, tzinfo=UTC),
        skip_reason=None,
    )


def _session(daily: list[Any], monthly_rows: list[Any], headers: list[Any]) -> MagicMock:
    s = MagicMock()
    results = [daily, monthly_rows]

    def _execute(_stmt: Any) -> MagicMock:
        r = MagicMock()
        if results:
            r.scalars.return_value = results.pop(0)
        r.all.return_value = headers
        return r

    s.execute.side_effect = _execute
    return s


def test_monthly_wells_fill_the_block_as_forecast_only_months() -> None:
    rows = [_monthly_row("4232912345"), SimpleNamespace(api10="4232999999", status="skipped")]
    block = pdp_gpkg.assemble_block(_session([], rows, [_HDR]), _DEAL, {})  # type: ignore[arg-type]
    (w,) = block.wells
    assert (w.volume_source, w.downtime_applied, w.status) == ("public_monthly", True, "producing")
    assert (w.data_through_month, w.forecast_start_month) == ("2025-12", "2026-01")
    assert len(w.oil_bbl) == 541 and w.water_bbl is None  # Jan 2026 .. Jan 2071; Texas: no water
    assert w.oil_bbl[0] > w.oil_bbl[12] > w.oil_bbl[120] > 0
    assert (w.basin, w.bench, w.state, w.operator) == ("midland", "WCB_1", "TX", "Pioneer")
    m = dict(block.manifest)
    assert m["pdp_forecast_wells"] == "1" and m["pdp_monthly_wells"] == "1"
    assert m["pdp_monthly_interest_wells_not_forecast"] == "1"
    assert "trailing 6 reported months" in m["pdp_monthly_method"]
    assert "pdp_daily_wells" not in m


def test_a_deal_with_no_forecast_of_either_kind_refuses() -> None:
    with pytest.raises(PdpExportError, match="no PDP forecasts"):
        pdp_gpkg.assemble_block(_session([], [], []), _DEAL, {})  # type: ignore[arg-type]


def test_a_daily_forecast_well_wins_over_its_monthly_row() -> None:
    daily_well = SimpleNamespace(api10="4232912345")
    with patch.object(
        pdp_gpkg, "_daily_wells", return_value=([daily_well], [("pdp_daily_wells", 1)])
    ):
        block = pdp_gpkg.assemble_block(
            _session([object()], [_monthly_row("4232912345")], [_HDR]),
            _DEAL,
            {},  # type: ignore[arg-type]
        )
    assert block.wells == (daily_well,)
    assert dict(block.manifest) == {"pdp_forecast_wells": "1", "pdp_daily_wells": "1"}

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
        "excluded": kw.get("excluded", False),
        "signed": kw.get("signed", False),
        "manual": kw.get("manual", False),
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
        excluded=False,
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


# --- review state -----------------------------------------------------------


def test_excluded_wells_stay_out_of_the_block_and_the_manifest_says_so() -> None:
    kept, out, signed = (_monthly_row(a) for a in ("4232912345", "4232912346", "4232912347"))
    out.excluded = True
    for raw in signed.streams.values():
        raw["locked"] = True
    signed.streams["oil"]["method"] = method.METHOD_MANUAL
    hdrs = [(a, *_HDR[1:]) for a in ("4232912345", "4232912346", "4232912347")]
    block = pdp_gpkg.assemble_block(_session([], [kept, out, signed], hdrs), _DEAL, {})  # type: ignore[arg-type]
    assert [w.api10 for w in block.wells] == ["4232912345", "4232912347"]
    m = dict(block.manifest)
    assert m["pdp_monthly_wells"] == "2"
    assert m["pdp_monthly_review_status"].startswith("1 of 2 wells signed off by the engineer; 1 ")
    assert "1 forecast wells left out" in m["pdp_monthly_review_status"]


def test_an_unreviewed_run_keeps_the_plain_review_status() -> None:
    block = pdp_gpkg.assemble_block(_session([], [_monthly_row("4232912345")], [_HDR]), _DEAL, {})  # type: ignore[arg-type]
    assert dict(block.manifest)["pdp_monthly_review_status"] == (
        "machine forecast, not reviewed per well"
    )


def test_a_rerun_keeps_only_manual_and_locked_streams() -> None:
    row = _monthly_row("4232912345")
    assert monthly._kept(row) == {} and not monthly.well_signed(row)  # type: ignore[arg-type]
    row.streams["oil"]["locked"] = True
    row.streams["gas"] = method.manual_stream(
        "gas", qi=300.0, di=0.3, b=1.0, df=0.08, anchor_month=date(2025, 12, 1)
    ).to_json()
    kept = monthly._kept(row)  # type: ignore[arg-type]
    assert set(kept) == {"oil", "gas"} and kept["oil"].locked
    assert kept["gas"].method == method.METHOD_MANUAL and not monthly.well_signed(row)  # type: ignore[arg-type]
    assert monthly._kept(None) == {}


def test_a_manual_curve_far_off_the_trailing_rate_is_flagged() -> None:
    sf = method.manual_stream("oil", qi=1.0, di=0.3, b=1.0, df=0.08, anchor_month=date(2025, 1, 1))
    off = method.with_tail(sf, _well(60))
    assert off.tail_ratio is not None and off.tail_ratio > method.ANCHOR_HIGH
    assert monthly.stream_flags(off) == ["manual_off_trailing"]
    f = method.forecast_well(_well(60), as_of=date(2025, 12, 1), streams=("oil",))
    assert isinstance(f, method.WellForecast)
    assert monthly.stream_flags(f.streams["oil"]) == []


def test_apply_writes_streams_remaining_and_stream_prefixed_flags() -> None:
    f = method.forecast_well(_well(60), as_of=date(2025, 12, 1), streams=("oil", "gas"))
    assert isinstance(f, method.WellForecast)
    row = SimpleNamespace(streams=None, remaining=None, flags=None, status="skipped")
    monthly._apply(row, f)  # type: ignore[arg-type]
    assert row.status == "producing" and row.skip_reason is None
    assert set(row.streams) == {"oil", "gas"} and row.remaining["oil"] > 0
    monthly._apply(row, method.Skipped("why"))  # type: ignore[arg-type]
    assert (row.status, row.skip_reason, row.streams, row.remaining) == ("skipped", "why", {}, {})


def test_effective_decline_is_the_first_year_arps_drop() -> None:
    assert monthly.effective_decline(1.6, 1.0) == pytest.approx(1 - 1 / 2.6)
    assert monthly.effective_decline(0.2, 0.0) == pytest.approx(0.1813, abs=1e-4)
    assert monthly.effective_decline(None, 1.0) is None


def test_chart_draws_a_machine_fit_from_the_trailing_window_and_a_manual_from_its_anchor() -> None:
    frame = _well(60)  # Jan 2021 .. Dec 2025
    row = _monthly_row("4232912345")
    with (
        patch.object(monthly, "_row", return_value=row),
        patch.object(monthly, "_monthly_frames", return_value={"4232912345": frame}),
    ):
        fit = monthly.stream_series(MagicMock(), _DEAL, "4232912345", "oil", 5.0)  # type: ignore[arg-type]
        row.streams["oil"] = method.manual_stream(
            "oil", qi=50.0, di=0.2, b=1.0, df=0.08, anchor_month=date(2024, 1, 1)
        ).to_json()
        manual = monthly.stream_series(MagicMock(), _DEAL, "4232912345", "oil", 5.0)  # type: ignore[arg-type]
    assert fit["window"] == {"start": "2025-07-01", "end": "2025-12-01"}
    # scaled model: the 6 window months + 60 forecast months; unscaled fit: the whole history
    assert fit["model"][0]["d"] == "2025-07-01" and len(fit["model"]) == 66
    assert fit["fit"][0]["d"] == "2021-01-01" and len(fit["fit"]) == 60
    assert manual["model"][0]["d"] == "2024-01-01" and manual["fit"] == []
    assert manual["model"][0]["q"] == pytest.approx(50.0, rel=0.02)

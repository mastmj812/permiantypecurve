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


def test_texas_wells_get_water_like_any_other() -> None:
    # revised 2026-12-07: a calculated water stream beats a missing one downstream
    assert monthly.allowed_streams("4232912345") == ("oil", "gas", "water")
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


# --- wells and streams with no forecast: settable by hand ----------------------


def _rows_session(rows: list[Any], names: list[Any], cums: list[Any]) -> MagicMock:
    s = MagicMock()
    answers = iter([("scalars", rows), ("all", names), ("all", cums)])

    def _execute(_stmt: Any) -> MagicMock:
        kind, value = next(answers)
        r = MagicMock()
        getattr(r, kind).return_value = value
        return r

    s.execute.side_effect = _execute
    return s


def _skipped(api10: str, reason: str, nri: float = 0.02) -> SimpleNamespace:
    return SimpleNamespace(
        api10=api10,
        status="skipped",
        skip_reason=reason,
        data_through=None,
        first_prod=None,
        streams={},
        remaining={},
        flags=[],
        nri=nri,
        wi=0.0,
        excluded=False,
    )


def test_young_wells_and_missing_streams_get_settable_placeholder_rows() -> None:
    young, duc = _skipped("3001512345", method.SKIP_SHORT), _skipped("3001599999", monthly.SKIP_DUC)
    full = _monthly_row("3001500001")  # oil + gas forecast, water produced but not forecast
    full.remaining, full.flags, full.nri, full.wi = {"oil": 1.0, "gas": 1.0}, [], 0.01, 0.0
    names = [
        ("3001512345", "W5", "Op", "BS2_S", "measured"),
        ("3001500001", "W1", "Op", "BS2_S", "calculated"),
    ]
    cums = [("3001512345", 5e4, 9e4, 0.0), ("3001500001", 3e5, 9e5, 6e5)]
    frames = {"3001512345": _well(8), "3001500001": _well(60)}
    with patch.object(monthly, "_monthly_frames", return_value=frames):
        out = monthly.stream_rows(_rows_session([young, duc, full], names, cums), _DEAL)  # type: ignore[arg-type]
    by = {(r["api10"], r["stream"]): r for r in out}
    # the DUC is not on the screen; the young well shows oil + gas (it has no water volume)
    assert {k for k in by if k[0] == "3001512345"} == {("3001512345", "oil"), ("3001512345", "gas")}
    assert not any(k[0] == "3001599999" for k in by)
    y = by[("3001512345", "oil")]
    assert (y["method"], y["review_flags"], y["well_status"]) == (
        "none",
        ["not_forecast"],
        "skipped",
    )
    assert y["skip_reason"] == method.SKIP_SHORT and y["data_through"] == "2021-08-01"
    assert y["trailing_rate"] > 0 and y["net_oil_rate"] == pytest.approx(y["trailing_rate"] * 0.02)
    assert (y["remaining"], y["locked"], y["eur"]) == (0.0, False, 5e4)
    # a forecast well keeps its rows and gains a placeholder for the stream it lacks
    assert by[("3001500001", "oil")]["method"] == "monthly_fit"
    assert by[("3001500001", "water")]["method"] == "none"
    assert by[("3001500001", "oil")]["water_source"] == "calculated"
    assert by[("3001512345", "oil")]["water_source"] == "measured"
    # permits / DUCs stay off the screen; a young producer is settable
    assert monthly.manual_eligible(young) and not monthly.manual_eligible(duc)  # type: ignore[arg-type]


def test_a_placeholder_chart_is_the_reported_points_alone() -> None:
    row = _skipped("3001512345", method.SKIP_SHORT)
    with (
        patch.object(monthly, "_row", return_value=row),
        patch.object(monthly, "_monthly_frames", return_value={"3001512345": _well(8)}),
    ):
        got = monthly.stream_series(MagicMock(), _DEAL, "3001512345", "oil", 5.0)  # type: ignore[arg-type]
    assert (got["method"], got["model"], got["fit"]) == ("none", [], [])
    assert len(got["actual"]) == 8 and got["data_through"] == "2021-08-01"


def test_reverting_the_last_manual_stream_returns_the_well_to_its_skip() -> None:
    frame = _well(8)
    manual = method.manual_stream(
        "oil", qi=400.0, di=1.2, b=1.0, df=0.08, anchor_month=date(2021, 8, 1)
    )
    hdr = ("3001512345", "ACTIVE", "delaware", "delaware", "BS2_S")
    row = _skipped("3001512345", method.SKIP_SHORT)
    monthly._apply(
        row, monthly._forecast_one("3001512345", hdr, frame, date(2021, 8, 1), {"oil": manual})
    )  # type: ignore[arg-type]
    assert row.status == "producing" and set(row.streams) == {"oil"} and row.remaining["oil"] > 0
    assert "manual_only" in row.flags and row.data_through == date(2021, 8, 1)
    monthly._apply(row, monthly._forecast_one("3001512345", hdr, frame, date(2021, 8, 1), {}))  # type: ignore[arg-type]
    assert (row.status, row.skip_reason, row.streams) == ("skipped", method.SKIP_SHORT, {})
    assert row.data_through is None and monthly.manual_eligible(row)  # type: ignore[arg-type]


def test_offset_suggestion_borrows_di_and_b_and_stores_nothing() -> None:
    row = _skipped("3001512345", method.SKIP_SHORT)
    donors = {
        "di_median": 2.0,
        "di_p25": 1.5,
        "di_p75": 2.6,
        "n": 12,
        "n_candidates": 15,
        "n_autofit_now": 0,
        "radius_mi": 5.0,
        "benches": ["BS2_S"],
        "by_bench": {"BS2_S": 12},
        "api10s": ["x"],
        "autofit_api10s": [],
    }
    hdr = {"3001512345": ("3001512345", "ACTIVE", "delaware", "delaware", "BS2_S")}
    session = MagicMock()
    with (
        patch.object(monthly, "_row", return_value=row),
        patch.object(monthly, "_headers", return_value=hdr),
        patch.object(monthly, "_monthly_frames", return_value={"3001512345": _well(8)}),
        patch("app.pdp.service.cohort_donors", return_value=donors) as cd,
    ):
        got = monthly.suggest_manual(session, _DEAL, "3001512345", "oil")  # type: ignore[arg-type]
        cd.return_value = None
        with pytest.raises(monthly.PdpMonthlyError, match="fewer than 5 same-bench"):
            monthly.suggest_manual(session, _DEAL, "3001512345", "gas")  # type: ignore[arg-type]
    assert got["Di"] == 2.0 and got["anchor_date"] == "2021-01-01" and got["qi"] > 0
    assert got["effective_decline"] == pytest.approx(monthly.effective_decline(2.0, got["b"]))
    b = got["basis"]
    assert (b["kind"], b["n"], b["radius_mi"], b["months_past_peak"]) == ("cohort_di", 12, 5.0, 7)
    assert "api10s" not in b and b["b_source"] in ("bench", "subbasin", "default")
    assert b["di_at_bound"] is False
    assert row.streams == {} and row.status == "skipped"  # a suggestion changes nothing
    # applied, the basis rides on the stream
    sf = method.manual_stream(
        "oil", qi=got["qi"], di=2.0, b=got["b"], df=0.08, anchor_month=date(2021, 1, 1), basis=b
    )
    assert method.StreamForecast.from_json(sf.to_json()).basis == b


def test_manifest_water_basis_counts_measured_against_calculated_wells() -> None:
    f = method.forecast_well(_well(60), as_of=date(2025, 12, 1))  # oil, gas AND water
    assert isinstance(f, method.WellForecast) and f.streams["water"].forecasts
    tx, nm, dry = (_monthly_row(a) for a in ("4232912345", "3001512345", "4232912399"))
    for r in (tx, nm):
        r.streams = {s: sf.to_json() for s, sf in f.streams.items()}
    session = MagicMock()
    session.execute.return_value.all.return_value = [
        ("4232912345", "calculated"),
        ("3001512345", "measured"),
    ]
    text = pdp_gpkg._monthly_water_basis(session, [tx, nm, dry])  # type: ignore[list-item]
    assert "every well that has it" in text and "vendor calculation" in text
    assert "Wells with a water forecast: 2 of 3 (1 measured, 1 calculated)" in text
    assert "the other 1 have NULL water" in text
    # nothing with water: no query, no split
    none = pdp_gpkg._monthly_water_basis(MagicMock(), [dry])  # type: ignore[list-item]
    assert "Wells with a water forecast: 0 of 1;" in none


def test_a_texas_well_with_water_writes_its_water_volumes() -> None:
    f = method.forecast_well(_well(60), as_of=date(2025, 12, 1))
    assert isinstance(f, method.WellForecast)
    row = _monthly_row("4232912345")
    row.streams = {s: sf.to_json() for s, sf in f.streams.items()}
    block = pdp_gpkg.assemble_block(_session([], [row], [_HDR]), _DEAL, {})  # type: ignore[arg-type]
    (w,) = block.wells
    assert w.state == "TX" and w.water_bbl is not None and w.water_bbl[0] > w.water_bbl[24] > 0


# --- DUCs: a type curve, not a decline ------------------------------------------


def _duc_row(api10: str, assignment: dict[str, Any] | None = None) -> SimpleNamespace:
    row = _skipped(api10, monthly.SKIP_DUC)
    row.duc = assignment
    return row


def test_assigning_and_clearing_a_duc_curve() -> None:
    duc, producer = _duc_row("4232955555"), _monthly_row("4232912345")
    session = MagicMock()
    session.get.side_effect = lambda _m, key: {"4232955555": duc, "4232912345": producer}.get(
        key[1]
    )
    got = monthly.set_duc(
        session,
        _DEAL,  # type: ignore[arg-type]
        "4232955555",
        zone_name="WCB_1_S",
        producing_lateral_ft=10_150.0,
        drilled_lateral_ft=10_400.0,
        til_month="2027-03",
    )
    assert (
        got
        == duc.duc
        == {
            "zone_name": "WCB_1_S",
            "producing_lateral_ft": 10_150.0,
            "drilled_lateral_ft": 10_400.0,
            "til_month": "2027-03",
        }
    )
    with pytest.raises(monthly.PdpMonthlyError, match="needs drilled_lateral_ft > 0"):
        monthly.set_duc(session, _DEAL, "4232955555", zone_name="X", producing_lateral_ft=1.0)  # type: ignore[arg-type]
    with pytest.raises(monthly.PdpMonthlyError, match="is not a DUC"):
        monthly.set_duc(session, _DEAL, "4232912345", zone_name="X")  # type: ignore[arg-type]
    assert monthly.set_duc(session, _DEAL, "4232955555", zone_name=None) is None  # type: ignore[arg-type]
    assert duc.duc is None


def test_assigned_ducs_ride_the_block_as_curve_keyed_rows() -> None:
    assignment = {
        "zone_name": "WCB_1_S",
        "producing_lateral_ft": 10_150.0,
        "drilled_lateral_ft": 10_400.0,
        "til_month": None,
    }
    producer = _monthly_row("4232912345")
    ducs = [
        _duc_row("4232955555", assignment),
        _duc_row("4232955556"),  # no curve yet
        _duc_row("4232955557", {**assignment, "til_month": "2027-03"}),
    ]
    ducs[2].excluded = True  # left out by the engineer
    hdrs = [(a, *_HDR[1:]) for a in ("4232912345", "4232955555")]
    s = MagicMock()
    calls = {"n": 0}

    def _execute(_stmt: Any) -> MagicMock:
        # first query = the daily forecasts (none); every later row query = the monthly table
        calls["n"] += 1
        r = MagicMock()
        r.scalars.return_value = [] if calls["n"] == 1 else [producer, *ducs]
        r.all.return_value = hdrs
        return r

    s.execute.side_effect = _execute
    block = pdp_gpkg.assemble_block(
        s,
        _DEAL,  # type: ignore[arg-type]
        {},
        export_month="2026-12",
        duc_units={"4232955555": "U-0000058226"},
    )
    assert [(w.api10, w.status) for w in block.wells] == [
        ("4232912345", "producing"),
        ("4232955555", "duc"),
    ]
    d = block.wells[1]
    assert (d.curve_id, d.til_month, d.forecast_start_month) == ("WCB_1_S", None, "2026-12")
    assert (d.producing_lateral_ft, d.drilled_lateral_ft) == (10_150.0, 10_400.0)
    assert (list(d.oil_bbl), list(d.gas_mcf), d.water_bbl, d.data_through_month) == (
        [],
        [],
        None,
        None,
    )
    assert d.unit_id == "U-0000058226" and d.downtime_applied is False
    m = dict(block.manifest)
    assert m["pdp_forecast_wells"] == "1"  # DUCs are counted apart
    assert (m["pdp_duc_wells"], m["pdp_duc_wells_without_curve"]) == ("1", "2")
    assert m["pdp_duc_curves"] == "WCB_1_S x1" and "no monthly volumes" in m["pdp_duc_basis"]


def test_a_rerun_carries_the_duc_assignment() -> None:
    assert monthly.is_duc(_duc_row("4232955555"))  # type: ignore[arg-type]
    assert not monthly.is_duc(_skipped("4232955556", method.SKIP_SHORT))  # type: ignore[arg-type]

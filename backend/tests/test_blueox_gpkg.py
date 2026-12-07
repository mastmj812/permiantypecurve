"""Contract tests for the Blue Ox engineering drop v2 (``<Deal>_eng.gpkg``).

Pure-builder tests (no DB, no GDAL): build ``BlueOxExportData`` + a
``GpkgContext``, write the GeoPackage, and read it back with ``sqlite3``
and shapely. They pin what the receiving validator (``eng_drop_v2.py``,
schema 2.0.0) gates on — table and column names, 1-based month indices,
EUR ties, locations-are-never-PDP, ``(unit_id, plan_id)`` frames — and
the GeoPackage plumbing a GDAL reader needs.
"""

from __future__ import annotations

import sqlite3
import struct
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import shapely

from app.exports.blueox import (
    BlueOxContractError,
    DsuMetaRow,
    InventoryRow,
    NoviComparisonZone,
)
from app.exports.blueox_gpkg import (
    SCHEMA_VERSION,
    ContextWellMeta,
    GpkgContext,
    PdpBlock,
    PdpForecastWell,
    UnitKey,
    ZoneKey,
    blueox_gpkg_filename,
    build_blueox_gpkg,
)
from tests.test_blueox_export import _MONTHS, _data, _zone

DSU_A = "summit/plan_10363"
DSU_B = "summit/plan_58226"
LONG_NAME = "WCA_1_214648MEWBOURNEOIL_NORTH_HALF"  # 35 chars: past the Excel tab cap


def _single(name: str, dsu: str, x: float) -> InventoryRow:
    return InventoryRow(
        producing_lateral_ft=10_000.0,
        drilled_lateral_ft=10_000.0,
        well_name=name,
        category="PUD",
        dsu_id=dsu,
        bench="WCA_1",
        landing_tvd_ft=9_800.0,
        gunbarrel_offset_ft=x,
        lateral_azimuth_deg=179.2,
        heel_a_lon=-103.50 + x / 1e6,
        heel_a_lat=32.55,
        toe_a_lon=-103.50 + x / 1e6,
        toe_a_lat=32.52,
    )


def _uturn(name: str, dsu: str) -> InventoryRow:
    return replace(
        _single(name, dsu, 0.0),
        producing_lateral_ft=8_000.0,
        drilled_lateral_ft=9_900.0,
        gunbarrel_offset_b_ft=1_200.0,
        heel_b_lon=-101.40,
        heel_b_lat=31.12,
        toe_b_lon=-101.40,
        toe_b_lat=31.15,
    )


def _pdp(api: str, dsu: str) -> InventoryRow:
    return replace(_single(api, dsu, 2_100.0), category="PDP", bench="BS2_S")


def _fixture() -> tuple[Any, GpkgContext]:
    za = replace(
        _zone(LONG_NAME, ("4200000001", "4200000002"), ("P10", "P90")),
        inventory=[
            _single("A-01", DSU_A, -600.0),
            _single("A-02", DSU_A, 600.0),
            _pdp("3002541359", DSU_A),
        ],
        water_basis="ratio_vs_cum_oil: test",
        analog_headers=(
            "api10",
            "Wellname",
            "Operator",
            "Formation",
            "Lateral Length",
            "Oil EUR",
            "Gas EUR",
            "wellstick_wkt",
        ),
        analog_rows=[
            (
                "4200000001",
                "QUESO STATE #007H",
                "ConocoPhillips",
                "AVA_1",
                9800.0,
                490_000.0,
                980_000.0,
                "LINESTRING(-103.6 32.2,-103.6 32.1,-103.6 32.0)",
            ),
            ("4200000002", "QUESO STATE #008H", "ConocoPhillips", "AVA_1", 0.0, 100.0, None, None),
        ],
        scenario_scope=(DSU_A,),
    )
    zb = replace(
        _zone("WCB_1_REAGAN", ("4200000003",), ("P10", "P90")),
        inventory=[_uturn("B-01", DSU_B)],
    )
    data = replace(
        _data(zones=[za, zb], codename="Summit"),
        dsu_meta=(
            DsuMetaRow(DSU_A, 179.2, -103.53, 32.53),
            DsuMetaRow(DSU_B, 89.1, -101.41, 31.13),
        ),
        pdp_context_rows=(("WDFD", replace(_pdp("3002541360", DSU_A), bench="WDFD")),),
        novi_comparison=(
            _novi(LONG_NAME, n=5),
            _novi("WCB_1_REAGAN", n=0),
        ),
        novi_intel_vintage="2026-09-30",
    )
    ctx = GpkgContext(
        zone_keys={
            LONG_NAME: ZoneKey("delaware", "WCA_1"),
            "WCB_1_REAGAN": ZoneKey("midland", "WCB_1"),
        },
        unit_keys={
            DSU_A: UnitKey("U-0000010363", "delaware", "plan_10363"),
            DSU_B: UnitKey("U-0000058226", "midland"),
        },
        context_wells={
            "3002541359": ContextWellMeta("STATE 1H", "Devon", "2019-06-01", -103.51, 32.56),
        },
    )
    return data, ctx


def _novi(zone: str, n: int) -> NoviComparisonZone:
    series = tuple(100.0 - i for i in range(_MONTHS)) if n else ()
    return NoviComparisonZone(
        zone_name=zone, n_sticks=n, n_self=0, n_neighborhood=n, n_pud=n, n_res=0, n_wells_no_set=0,
        radius_m=1609.0, lateral_tol=0.25, intel_vintage="2026-09-30", low_n=n < 3,
        stale_vintage=False, tc_risked=False, oil_bbl=series, gas_mcf=series, water_bbl=series,
    )  # fmt: skip


def _open(tmp_path: Path, data: Any, ctx: GpkgContext) -> sqlite3.Connection:
    path = tmp_path / blueox_gpkg_filename(data.codename)
    path.write_bytes(build_blueox_gpkg(data, ctx))
    return sqlite3.connect(path)


def _geom(blob: bytes) -> Any:
    magic, version, flags, srs = struct.unpack("<2sBBi", blob[:8])
    assert (magic, version, flags, srs) == (b"GP", 0, 3, 4326)
    return shapely.from_wkb(blob[40:])


def test_filename_and_geopackage_plumbing(tmp_path: Path) -> None:
    data, ctx = _fixture()
    assert blueox_gpkg_filename("Summit") == "Summit_eng.gpkg"
    con = _open(tmp_path, data, ctx)
    assert con.execute("PRAGMA application_id").fetchone()[0] == 0x47504B47
    kinds = dict(con.execute("SELECT table_name, data_type FROM gpkg_contents"))
    assert {k for k, v in kinds.items() if v == "features"} == {"locations", "context_wells"}
    assert {k for k, v in kinds.items() if v == "attributes"} == {
        "manifest", "curve_catalog", "curve_monthly", "analogs", "analog_monthly", "dsu_meta",
        "novi_comparison", "novi_comparison_meta", "pdp_forecast_catalog", "pdp_forecast_monthly",
    }  # fmt: skip
    assert con.execute("SELECT srs_id FROM gpkg_geometry_columns").fetchall() == [(4326,), (4326,)]
    assert con.execute("SELECT count(*) FROM gpkg_spatial_ref_sys").fetchone()[0] == 3
    # the PDP tables exist and are empty: no PDP well is valued by this drop
    assert con.execute("SELECT count(*) FROM pdp_forecast_catalog").fetchone()[0] == 0


def test_manifest_keys(tmp_path: Path) -> None:
    data, ctx = _fixture()
    kv = dict(_open(tmp_path, data, ctx).execute("SELECT key, value FROM manifest"))
    assert kv["schema_version"] == SCHEMA_VERSION == "2.0.0"
    assert (kv["percentile_orientation"], kv["gas_basis"]) == ("ascending", "wellhead_unshrunk")
    assert (kv["ngl_basis"], kv["risking"]) == ("derived_by_blue_ox_via_yield", "unrisked")
    assert (kv["curve_months"], kv["export_date"]) == (str(_MONTHS), "2026-07-20")
    assert kv[f"zone_scenario_scope[{LONG_NAME}]"] == DSU_A
    assert "context_wells" in kv["inventory_category_basis"]
    assert (
        kv["novi_selection_radius_m"] == "1609"
        and kv["novi_rate_to_volume_days"] == "30"
        and kv["novi_intel_vintage"] == "2026-09-30"
    )


def test_curves_are_one_based_tie_and_keep_ascending_percentiles(tmp_path: Path) -> None:
    data, ctx = _fixture()
    con = _open(tmp_path, data, ctx)
    cat = con.execute(
        "SELECT curve_id, basin, bench, default_reserve_category, water_basis, eur_oil_bbl, eur_gas_mcf"
        " FROM curve_catalog ORDER BY rowid"
    ).fetchall()
    assert [r[:3] for r in cat] == [
        (LONG_NAME, "delaware", "WCA_1"),
        ("WCB_1_REAGAN", "midland", "WCB_1"),
    ]
    assert cat[0][4] == "ratio_vs_cum_oil: test" and cat[1][4] == "arps_water_fit"
    for curve_id, *_rest, eur_oil, eur_gas in cat:
        lo, hi, n, s_oil, s_gas, ngl, p10, p90, p25 = con.execute(
            "SELECT min(month_idx), max(month_idx), count(*), sum(oil_bbl), sum(gas_mcf),"
            " sum(abs(ngl_bbl)) + sum(abs(ngl_bbl_p10)) + sum(abs(ngl_bbl_p90)),"
            " sum(oil_bbl_p10), sum(oil_bbl_p90), count(oil_bbl_p25)"
            " FROM curve_monthly WHERE curve_id = ?",
            (curve_id,),
        ).fetchone()
        assert (lo, hi, n) == (1, _MONTHS, _MONTHS)  # 1-based, contiguous
        assert s_oil == pytest.approx(eur_oil) and s_gas == pytest.approx(eur_gas)
        assert ngl == 0.0 and p10 < s_oil < p90  # ascending: p10 is the low case
        assert p25 == 0  # an undelivered level is NULL, never zero
    arps = con.execute("SELECT arps_json FROM curve_catalog LIMIT 1").fetchone()[0]
    assert '"di_convention": "nominal_annual"' in arps and '"level": "P10"' in arps


def test_locations_are_planned_sticks_keyed_to_land_units(tmp_path: Path) -> None:
    data, ctx = _fixture()
    con = _open(tmp_path, data, ctx)
    rows = con.execute(
        "SELECT location_id, unit_id, plan_id, well_name, basin, bench, curve_id, reserve_category,"
        " gunbarrel_offset_b_ft, surface_lon, geom FROM locations ORDER BY fid"
    ).fetchall()
    assert [r[:4] for r in rows] == [
        ("loc_00001", "U-0000010363", "plan_10363", "A-01"),
        ("loc_00002", "U-0000010363", "plan_10363", "A-02"),
        ("loc_00003", "U-0000058226", "default", "B-01"),
    ]
    assert {r[7] for r in rows} == {"PUD"}  # an existing producer is never a location
    assert rows[2][4:7] == ("midland", "WCB_1", "WCB_1_REAGAN")  # bench = the curve's bench
    single, uturn = _geom(rows[0][10]), _geom(rows[2][10])
    assert single.geom_type == "LineString" and len(single.coords) == 2
    assert uturn.geom_type == "MultiLineString" and len(uturn.geoms) == 2  # both legs draw
    assert rows[0][8] is None and rows[2][8] == 1_200.0
    types = dict(con.execute("SELECT name, type FROM pragma_table_info('locations')"))
    assert types["surface_lon"] == types["gunbarrel_offset_b_ft"] == types["toe_b_lat"] == "REAL"


def test_context_wells_carry_existing_producers_with_warehouse_headers(tmp_path: Path) -> None:
    data, ctx = _fixture()
    rows = (
        _open(tmp_path, data, ctx)
        .execute(
            "SELECT api10, unit_id, well_name, operator, basin, bench, first_prod_date, surface_lon,"
            " producing_lateral_ft FROM context_wells ORDER BY fid"
        )
        .fetchall()
    )
    assert rows[0] == ("3002541359", "U-0000010363", "STATE 1H", "Devon", "delaware", "BS2_S",
                       "2019-06-01", -103.51, 10_000.0)  # fmt: skip
    # no warehouse header -> the api10 stands in for the name, the rest stay NULL (never 'EXISTING')
    assert rows[1][:7] == (
        "3002541360",
        "U-0000010363",
        "3002541360",
        None,
        "delaware",
        "WDFD",
        None,
    )


def test_frames_analogs_history_and_novi(tmp_path: Path) -> None:
    data, ctx = _fixture()
    con = _open(tmp_path, data, ctx)
    assert con.execute("SELECT * FROM dsu_meta ORDER BY unit_id").fetchall() == [
        ("U-0000010363", "plan_10363", 179.2, -103.53, 32.53, 89.2),  # sign rule v2: + = E
        ("U-0000058226", "default", 89.1, -101.41, 31.13, 359.1),  # + = N
    ]
    assert con.execute("SELECT curve_id, api10, lateral_ft FROM analogs ORDER BY rowid").fetchall()[0] == (
        LONG_NAME, "4200000001", 9800.0,
    )  # fmt: skip
    assert con.execute(
        "SELECT well_name, operator, formation, oil_eur_bbl, oil_eur_per_ft, gas_eur_per_ft, wellstick_wkt IS NOT NULL"
        " FROM analogs WHERE curve_id = ? ORDER BY api10",
        (LONG_NAME,),
    ).fetchall() == [
        ("QUESO STATE #007H", "ConocoPhillips", "AVA_1", 490_000.0, 50.0, 100.0, 1),
        (
            "QUESO STATE #008H",
            "ConocoPhillips",
            "AVA_1",
            100.0,
            None,
            None,
            0,
        ),  # no lateral -> no per-ft
    ]
    n_hist, n_wells = con.execute(
        "SELECT count(*), count(DISTINCT api10) FROM analog_monthly"
    ).fetchone()
    assert (n_hist, n_wells) == (9, 3)
    assert con.execute("SELECT prod_month, days_on FROM analog_monthly LIMIT 1").fetchone() == (
        "2025-01",
        30.0,
    )
    assert con.execute("SELECT curve_id, n_sticks, low_n_flag FROM novi_comparison_meta ORDER BY rowid").fetchall() == [
        (LONG_NAME, 5, 0), ("WCB_1_REAGAN", 0, 1),
    ]  # fmt: skip
    assert con.execute("SELECT min(month_idx), max(month_idx), count(water_bbl) FROM novi_comparison").fetchone() == (
        1, _MONTHS, _MONTHS,
    )  # fmt: skip


def test_keying_gaps_refuse_the_file() -> None:
    data, ctx = _fixture()
    with pytest.raises(BlueOxContractError, match="no \\(basin, bench\\) key"):
        build_blueox_gpkg(data, replace(ctx, zone_keys={LONG_NAME: ZoneKey("delaware", "WCA_1")}))
    with pytest.raises(BlueOxContractError, match="maps to no Land unit_id"):
        build_blueox_gpkg(data, replace(ctx, unit_keys={DSU_A: ctx.unit_keys[DSU_A]}))
    with pytest.raises(BlueOxContractError, match="must be one of"):
        build_blueox_gpkg(
            data, replace(ctx, zone_keys={**ctx.zone_keys, LONG_NAME: ZoneKey("cbp", "WCA_1")})
        )
    # a Midland curve on a Delaware unit
    swapped = {**ctx.unit_keys, DSU_B: UnitKey("U-0000058226", "delaware")}
    with pytest.raises(BlueOxContractError, match="the zone's curve is midland"):
        build_blueox_gpkg(data, replace(ctx, unit_keys=swapped))
    # two of our DSUs on one Land unit need distinct plan ids
    same = {**ctx.unit_keys, DSU_B: UnitKey("U-0000010363", "midland", "plan_10363")}
    with pytest.raises(BlueOxContractError, match="give each plan of a unit its own plan_id"):
        build_blueox_gpkg(data, replace(ctx, unit_keys=same))


def test_row_level_refusals() -> None:
    data, ctx = _fixture()

    def with_inventory(inv: list[InventoryRow]) -> Any:
        return replace(data, zones=[replace(data.zones[0], inventory=inv), data.zones[1]])

    base = list(data.zones[0].inventory)
    with pytest.raises(BlueOxContractError, match="api10 must be 10 digits"):
        build_blueox_gpkg(with_inventory([*base[:2], replace(base[2], well_name="STATE 1H")]), ctx)
    with pytest.raises(BlueOxContractError, match="duplicate well_name"):
        build_blueox_gpkg(
            with_inventory([base[0], replace(base[1], well_name="A-01"), base[2]]), ctx
        )
    with pytest.raises(BlueOxContractError, match="has no well_name"):
        build_blueox_gpkg(with_inventory([replace(base[0], well_name=None), *base[1:]]), ctx)
    with pytest.raises(BlueOxContractError, match="deal type curves only"):
        build_blueox_gpkg(replace(data, source_system="BOX basin_curve run 36"), ctx)


def test_v1_gates_still_apply_and_the_tab_cap_is_gone() -> None:
    data, ctx = _fixture()
    assert len(LONG_NAME) > 26  # built above without complaint
    bad = dict(data.zones[0].volumes)
    bad["P10"] = {k: [v * 3 for v in vs] for k, vs in bad["P10"].items()}  # p10 above the base
    with pytest.raises(BlueOxContractError, match="not strictly ascending"):
        build_blueox_gpkg(
            replace(data, zones=[replace(data.zones[0], volumes=bad), data.zones[1]]), ctx
        )


# ---------------- valued PDP forecasts ----------------


def _pdp_well(api10: str, **over: Any) -> PdpForecastWell:
    base: dict[str, Any] = {
        "api10": api10,
        "well_name": "SHERIDAN 27A UNIT 73H",
        "operator": "Diamondback",
        "basin": "midland",
        "bench": "WCA_1",
        "forecast_start_month": "2026-11",
        "oil_bbl": (3000.0, 2900.5, 2801.25),
        "gas_mcf": (9000.0, 8800.0, 8600.0),
        "water_bbl": (6000.0, 5900.0, 5800.0),
        "status": "producing",
        "data_through_month": "2026-10",
        "volume_source": "seller_daily",
        "downtime_applied": True,
        "unit_id": "U-0000058226",
        "state": "TX",
        "producing_lateral_ft": 10_150.0,
    }
    base.update(over)
    return PdpForecastWell(**base)


def test_pdp_tables_are_empty_unless_a_block_is_given(tmp_path: Path) -> None:
    data, ctx = _fixture()
    conn = _open(tmp_path, data, ctx)
    assert conn.execute("SELECT count(*) FROM pdp_forecast_catalog").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM pdp_forecast_monthly").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM manifest WHERE key LIKE 'pdp%'").fetchone()[0] == 0


def test_pdp_forecasts_are_forecast_only_months_that_tie(tmp_path: Path) -> None:
    data, ctx = _fixture()
    block = PdpBlock(
        wells=(
            _pdp_well(
                "4232912346",
                water_bbl=None,
                status="shut_in",
                unit_id=None,
                oil_bbl=(0.0,),
                gas_mcf=(0.0,),
            ),
            _pdp_well("4232912345"),
        ),
        manifest=(("pdp_forecast_wells", "2"), ("pdp_review_status", "5 of 5 well-streams locked")),
    )
    path = tmp_path / "pdp.gpkg"
    path.write_bytes(build_blueox_gpkg(data, ctx, block))
    conn = sqlite3.connect(path)
    cat = conn.execute(
        "SELECT api10, forecast_start_month, eur_oil_bbl, eur_gas_mcf, status, data_through_month,"
        " volume_source, downtime_applied, curve_id, unit_id FROM pdp_forecast_catalog ORDER BY 1"
    ).fetchall()
    assert cat[0] == (
        "4232912345",
        "2026-11",
        8701.75,
        26400.0,
        "producing",
        "2026-10",
        "seller_daily",
        1,
        None,
        "U-0000058226",
    )
    assert cat[1][:5] == ("4232912346", "2026-11", 0.0, 0.0, "shut_in") and cat[1][9] is None
    rows = conn.execute(
        "SELECT month_idx, oil_bbl, gas_mcf, ngl_bbl, water_bbl FROM pdp_forecast_monthly"
        " WHERE api10 = '4232912345' ORDER BY 1"
    ).fetchall()
    assert rows == [
        (1, 3000.0, 9000.0, 0.0, 6000.0),
        (2, 2900.5, 8800.0, 0.0, 5900.0),
        (3, 2801.25, 8600.0, 0.0, 5800.0),
    ]
    # water not forecast -> NULL, never a zero
    assert conn.execute(
        "SELECT water_bbl FROM pdp_forecast_monthly WHERE api10 = '4232912346'"
    ).fetchall() == [(None,)]
    assert dict(conn.execute("SELECT key, value FROM manifest WHERE key LIKE 'pdp%'")) == {
        "pdp_forecast_wells": "2",
        "pdp_review_status": "5 of 5 well-streams locked",
    }


@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"api10": "42329"}, "api10 must be 10 digits"),
        ({"basin": "cbp"}, "basin 'cbp'"),
        ({"status": "drilling"}, "status 'drilling'"),
        ({"curve_id": "WCA_1_S"}, "belong to DUC rows only"),
        ({"volume_source": "novi"}, "volume_source"),
        ({"forecast_start_month": "2026-13"}, "forecast_start_month must be YYYY-MM"),
        ({"gas_mcf": (1.0,)}, "same number of months"),
        ({"oil_bbl": (1.0, -2.0, 3.0)}, "finite and >= 0"),
        ({"operator": " "}, "operator and bench are required"),
    ],
)
def test_pdp_refusals(over: dict[str, Any], msg: str) -> None:
    data, ctx = _fixture()
    with pytest.raises(BlueOxContractError, match=msg):
        build_blueox_gpkg(
            data, ctx, PdpBlock(wells=(_pdp_well(**{"api10": "4232912345", **over}),))
        )
    with pytest.raises(BlueOxContractError, match="listed twice"):
        build_blueox_gpkg(
            data, ctx, PdpBlock(wells=(_pdp_well("4232912345"), _pdp_well("4232912345")))
        )


# --- DUC rows: curve-keyed, no monthly volumes --------------------------------


def _duc_well(api10: str = "4232955555", **over: Any) -> PdpForecastWell:
    return _pdp_well(
        api10,
        **{
            "status": "duc",
            "oil_bbl": (),
            "gas_mcf": (),
            "water_bbl": None,
            "data_through_month": None,
            "downtime_applied": False,
            "volume_source": "public_monthly",
            "curve_id": "WCB_1_REAGAN",
            "til_month": "2027-03",
            "forecast_start_month": "2027-03",
            "producing_lateral_ft": 10_150.0,
            "drilled_lateral_ft": 10_400.0,
            **over,
        },
    )


def test_a_duc_row_is_keyed_to_a_curve_and_carries_no_months(tmp_path: Path) -> None:
    data, ctx = _fixture()
    path = tmp_path / "duc.gpkg"
    path.write_bytes(
        build_blueox_gpkg(data, ctx, PdpBlock(wells=(_pdp_well("4232912345"), _duc_well())))
    )
    conn = sqlite3.connect(path)
    row = conn.execute(
        "SELECT status, curve_id, til_month, eur_oil_bbl, eur_gas_mcf, producing_lateral_ft, "
        "drilled_lateral_ft, data_through_month, forecast_start_month FROM pdp_forecast_catalog "
        "WHERE api10 = '4232955555'"
    ).fetchone()
    assert row == ("duc", "WCB_1_REAGAN", "2027-03", 0.0, 0.0, 10_150.0, 10_400.0, None, "2027-03")
    assert conn.execute(
        "SELECT count(*) FROM pdp_forecast_monthly WHERE api10 = '4232955555'"
    ).fetchone() == (0,)
    assert conn.execute(
        "SELECT curve_id, til_month FROM pdp_forecast_catalog WHERE api10 = '4232912345'"
    ).fetchone() == (None, None)


@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"curve_id": "NOT_A_ZONE"}, "is not a zone of this drop"),
        ({"curve_id": None}, "is not a zone of this drop"),
        ({"curve_id": LONG_NAME}, "DUC basin 'midland' differs"),  # a delaware curve
        ({"drilled_lateral_ft": None}, "DUC needs drilled_lateral_ft > 0"),
        ({"producing_lateral_ft": 0.0}, "DUC needs producing_lateral_ft > 0"),
        ({"oil_bbl": (1.0,), "gas_mcf": (1.0,)}, "carries no monthly volumes"),
        ({"til_month": "2027-3"}, "til_month must be YYYY-MM"),
    ],
)
def test_duc_refusals(over: dict[str, Any], msg: str) -> None:
    data, ctx = _fixture()
    with pytest.raises(BlueOxContractError, match=msg):
        build_blueox_gpkg(data, ctx, PdpBlock(wells=(_duc_well(**over),)))

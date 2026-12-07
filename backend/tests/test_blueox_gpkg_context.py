"""Where the v2 drop's keys come from (exports/blueox_gpkg_context).

Pure: Land's `units` layer is a GeoPackage built here with sqlite3, the
unit outlines are shapely boxes. The Summit acceptance (17 live narvi
units against Land's 218, every match at IoU 1.000) is recorded in the
PR; these pin the rules.
"""

from __future__ import annotations

import sqlite3
import struct
from dataclasses import replace
from pathlib import Path

import pytest
import shapely
from shapely.geometry import box

from app.exports.blueox import BlueOxContractError
from app.exports.blueox_gpkg import ContextWellMeta, build_blueox_gpkg
from app.exports.blueox_gpkg_context import (
    MATCH_MIN_IOU,
    LandUnit,
    analog_api10s,
    bench_code,
    build_gpkg_context,
    context_api10s,
    match_land_units,
    read_land_units,
)
from tests.test_blueox_gpkg import DSU_A, DSU_B, LONG_NAME, _fixture

# A one-mile-wide two-mile unit and its neighbours (degrees; shapes only).
UNIT_A = box(-103.54, 32.52, -103.52, 32.55)
UNIT_B = box(-101.42, 31.12, -101.40, 31.15)


def _gp(geom: shapely.Geometry, srs: int = 4326) -> bytes:
    return b"GP" + bytes([0, 1]) + struct.pack("<i", srs) + shapely.to_wkb(geom)


def _land(tmp_path: Path, rows: list[tuple[str, str, str, bytes | None]]) -> bytes:
    path = tmp_path / "Deal_land.gpkg"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE units (unit_id TEXT, unit_label TEXT, basin TEXT, geom BLOB)")
    conn.executemany("INSERT INTO units VALUES (?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    return path.read_bytes()


def _units() -> list[LandUnit]:
    return [
        LandUnit("U-0000010363", "10363_devon", "delaware", UNIT_A),
        # the same ground diluted into a unit three times the size
        LandUnit("U-0000304627", "304627", "delaware", box(-103.54, 32.52, -103.48, 32.55)),
        LandUnit("U-0000058226", "58226", "midland", UNIT_B),
    ]


def test_land_units_are_read_without_gdal(tmp_path: Path) -> None:
    blob = _land(
        tmp_path,
        [
            ("U-0000058226", "58226", "Midland", _gp(UNIT_B)),
            ("U-0000010363", "10363_devon", "delaware", _gp(UNIT_A)),
        ],
    )
    units = read_land_units(blob)
    assert [(u.unit_id, u.unit_label, u.basin) for u in units] == [
        ("U-0000010363", "10363_devon", "delaware"),
        ("U-0000058226", "58226", "midland"),
    ]
    assert units[0].geom.equals(UNIT_A)


@pytest.mark.parametrize(
    ("rows", "msg"),
    [
        ([("U-1", "a", "cbp", _gp(UNIT_A))], "basin 'cbp'"),
        (
            [("U-1", "a", "delaware", _gp(UNIT_A)), ("U-1", "b", "delaware", _gp(UNIT_B))],
            "repeated",
        ),
        ([("U-1", "a", "delaware", _gp(UNIT_A, srs=32613))], "EPSG:4326"),
        ([("U-1", "a", "delaware", None)], "no geometry"),
        ([], "empty"),
    ],
)
def test_land_units_refusals(
    tmp_path: Path, rows: list[tuple[str, str, str, bytes | None]], msg: str
) -> None:
    with pytest.raises(BlueOxContractError, match=msg):
        read_land_units(_land(tmp_path, rows))


def test_a_portal_layout_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "portal.gpkg"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE DSU (DSU_Num TEXT, geom BLOB)")
    conn.commit()
    conn.close()
    with pytest.raises(BlueOxContractError, match="no usable `units` layer"):
        read_land_units(path.read_bytes())
    with pytest.raises(BlueOxContractError, match="not a readable GeoPackage"):
        read_land_units(b"not sqlite at all, but long enough to be read as a header" * 4)


def test_units_match_by_overlap_and_a_nested_unit_does_not_take_the_larger_one() -> None:
    matches, errors = match_land_units({DSU_A: UNIT_A, DSU_B: UNIT_B}, _units())
    assert errors == []
    assert matches[DSU_A].unit_id == "U-0000010363"  # IoU 1.0; the 3x unit scores 1/3
    assert matches[DSU_B].unit_id == "U-0000058226"


def test_a_partial_overlap_is_refused_with_the_candidates_named() -> None:
    # our unit = the west two thirds of Land's: IoU 0.67, the Summit runner-up case
    ours = box(-103.54, 32.52, -103.5267, 32.55)
    assert MATCH_MIN_IOU == 0.90
    matches, errors = match_land_units({DSU_A: ours}, _units())
    assert matches == {}
    assert len(errors) == 1
    assert "U-0000010363 (66%)" in errors[0] and "state its unit_id" in errors[0]

    matches, errors = match_land_units({DSU_A: box(0, 0, 1, 1)}, _units())
    assert "none overlap" in errors[0]


def test_a_stated_unit_id_wins_and_must_exist() -> None:
    ours = box(-103.54, 32.52, -103.5267, 32.55)
    matches, errors = match_land_units({DSU_A: ours}, _units(), {DSU_A: "U-0000304627"})
    assert errors == [] and matches[DSU_A].unit_id == "U-0000304627"
    # stated for a scenario with no outline at all
    matches, errors = match_land_units({}, _units(), {DSU_B: "U-0000058226"})
    assert errors == [] and matches[DSU_B].basin == "midland"
    matches, errors = match_land_units({DSU_A: UNIT_A}, _units(), {DSU_A: "U-9"})
    assert matches == {} and "not in Land's units layer" in errors[0]


def _build(**over: object):  # type: ignore[no-untyped-def]
    data, _ctx = _fixture()
    matches, errors = match_land_units({DSU_A: UNIT_A, DSU_B: UNIT_B}, _units())
    kw: dict[str, object] = {
        "zone_benches": {LONG_NAME: ["WCA_1", "WCA_1_b"], "WCB_1_REAGAN": ["WCB_1"]},
        "unit_matches": matches,
        "plan_ids": {DSU_A: "plan_10363", DSU_B: "plan_58226"},
        "errors": errors,
    }
    kw.update(over)
    return data, build_gpkg_context(data, **kw)  # type: ignore[arg-type]


def test_context_is_assembled_and_the_file_builds_from_it() -> None:
    meta = {"3002541359": ContextWellMeta("STATE 1H", "Devon", "2019-06-01", -103.51, 32.56)}
    data, ctx = _build(context_wells=meta)
    ua = ctx.unit_keys[DSU_A]
    assert (ua.unit_id, ua.basin, ua.plan_id) == ("U-0000010363", "delaware", "plan_10363")
    assert ctx.unit_keys[DSU_B].plan_id == "plan_58226"
    # bench: the bimodal `_b` twin is the same bench; basin: the units' own
    assert (ctx.zone_keys[LONG_NAME].basin, ctx.zone_keys[LONG_NAME].bench) == ("delaware", "WCA_1")
    assert (ctx.zone_keys["WCB_1_REAGAN"].basin, ctx.zone_keys["WCB_1_REAGAN"].bench) == (
        "midland",
        "WCB_1",
    )
    assert ctx.context_wells == meta
    assert build_blueox_gpkg(data, ctx)[:16] == b"SQLite format 3\x00"


def test_a_zone_spanning_benches_must_state_one() -> None:
    spans = {LONG_NAME: ["WCA_1", "WCA_2"], "WCB_1_REAGAN": ["WCB_1"]}
    with pytest.raises(BlueOxContractError, match="spans benches WCA_1, WCA_2"):
        _build(zone_benches=spans)
    _data, ctx = _build(zone_benches=spans, stated_benches={LONG_NAME: "WCA_2"})
    assert ctx.zone_keys[LONG_NAME].bench == "WCA_2"
    with pytest.raises(BlueOxContractError, match="no bench mapped"):
        _build(zone_benches={LONG_NAME: ["WCA_1"]})
    assert bench_code("WCA_1_b") == "WCA_1" and bench_code("WCB_2") == "WCB_2"


def test_a_stickless_zone_takes_the_majority_basin_of_its_analogs() -> None:
    data, _ctx = _fixture()
    bare = replace(
        data, zones=[replace(z, inventory=[]) for z in data.zones], dsu_meta=(), pdp_context_rows=()
    )
    kw = {
        "zone_benches": {LONG_NAME: ["WCA_1"], "WCB_1_REAGAN": ["WCB_1"]},
        "unit_matches": {},
        "plan_ids": {},
    }
    basins = {"4200000001": "delaware", "4200000002": "delaware", "4200000003": "midland"}
    ctx = build_gpkg_context(bare, analog_basins=basins, **kw)  # type: ignore[arg-type]
    assert ctx.zone_keys[LONG_NAME].basin == "delaware"
    assert ctx.zone_keys["WCB_1_REAGAN"].basin == "midland"
    # one of two with no Blue Ox basin: not a strict majority, so refused
    with pytest.raises(BlueOxContractError, match="no majority basin"):
        build_gpkg_context(
            bare,
            analog_basins={**basins, "4200000002": None},
            **kw,  # type: ignore[arg-type]
        )
    assert analog_api10s(data) == ["4200000001", "4200000002", "4200000003"]
    assert context_api10s(data) == ["3002541359", "3002541360"]


def test_gaps_are_raised_together() -> None:
    _matches, errors = match_land_units({DSU_A: box(0, 0, 1, 1)}, _units())
    with pytest.raises(BlueOxContractError) as exc:
        _build(errors=errors, plan_ids={DSU_A: "plan_10363"}, zone_benches={LONG_NAME: ["WCA_1"]})
    msg = str(exc.value)
    assert "none overlap" in msg and "no plan_id" in msg and "no bench mapped" in msg


def test_a_zone_across_two_basins_is_refused() -> None:
    data, _ctx = _fixture()
    za, zb = data.zones
    mixed = replace(data, zones=[replace(za, inventory=[*za.inventory, *zb.inventory]), zb])
    matches, _e = match_land_units({DSU_A: UNIT_A, DSU_B: UNIT_B}, _units())
    with pytest.raises(BlueOxContractError, match="one curve serves one basin"):
        build_gpkg_context(
            mixed,
            zone_benches={LONG_NAME: ["WCA_1"], "WCB_1_REAGAN": ["WCB_1"]},
            unit_matches=matches,
            plan_ids={DSU_A: "plan_10363", DSU_B: "plan_58226"},
        )


def test_a_well_goes_to_the_drop_unit_holding_most_of_its_lateral() -> None:
    from shapely.geometry import box

    from app.exports.blueox_gpkg_context import LandUnit, units_by_lateral_overlap

    outer = LandUnit("U-OUTER", "outer", "delaware", box(0, 0, 1, 2))
    nested = LandUnit("U-NESTED", "nested", "delaware", box(0, 0, 1, 1.9))
    east = LandUnit("U-EAST", "east", "delaware", box(1, 0, 2, 2))
    sticks = {
        "A": "LINESTRING(0.5 0, 0.5 2)",  # fully in OUTER, 95 % in NESTED
        "B": "LINESTRING(0.9 1, 1.3 1)",  # 25 % in OUTER, 75 % in EAST
        "C": "LINESTRING(5 5, 6 6)",  # nowhere
        "D": None,
    }
    got = units_by_lateral_overlap(sticks, [outer, nested, east])
    assert got["A"] == ("U-OUTER", 1.0) and got["B"][0] == "U-EAST" and set(got) == {"A", "B"}
    # Land's units can nest: narrowed to the drop's own units the answer is unambiguous
    only = units_by_lateral_overlap(sticks, [outer, nested, east], {"U-NESTED"})
    assert only["A"][0] == "U-NESTED" and only["A"][1] == pytest.approx(0.95) and "B" not in only

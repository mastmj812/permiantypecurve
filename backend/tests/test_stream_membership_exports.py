"""What the exports say about per-stream well membership (docs/per-stream-membership, step 4; ledger §16). DB-free.

Pins: a curve with nothing switched exports exactly as before; a switch shows in the roster, the metadata and (only
when made by hand) the drop's zone_stream_wells key; the drop never repeats a deal-intake tier for a cohort an engineer
has since edited.
"""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

from app.exports.blueox import build_blueox_workbook, water_basis_text
from app.exports.buildup import ROSTER_HEADERS_FULL, buildup_csv, write_buildup_sheet
from app.type_curves import stream_membership as sm
from tests.test_blueox_export import _data, _zone
from tests.test_buildup_scenario_columns import _tc

COHORT = ["W01", "X99"]
AT = "2026-12-28T00:00:00+00:00"


def _roster(text: str) -> list[dict[str, str]]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("api10,"))
    return list(csv.DictReader(io.StringIO("\n".join(lines[start:]))))


# ----------------------------------------------------------------------------- wording


def test_wells_text_and_reasons():
    cohort = [f"C{i}" for i in range(6)]
    mem = sm.apply_patch({}, cohort, "water", exclude=cohort[:2], code="water_gas_tied", at=AT)
    mem = sm.apply_patch(
        mem, cohort, "water", exclude=cohort[2:3], code="other", note="allocation looks off", at=AT
    )
    assert sm.wells_text(mem, cohort, "water") == "3 of 6 cohort wells"
    assert sm.wells_text(mem, cohort, "gas") is None and sm.wells_text({}, cohort, "water") is None
    mem2 = sm.apply_patch(mem, cohort, "water", add_extra=["E1", "E2"], at=AT)
    assert sm.wells_text(mem2, cohort, "water") == "3 of 6 cohort wells + 2 water-only"
    assert sm.reason_text(mem["water"]["excluded"]["C0"]) == "water tied to gas"
    assert sm.reason_text(mem["water"]["excluded"]["C2"]) == "allocation looks off"
    assert sm.reason_text({"code": "other", "note": "ratio cohort"}) == "not on the handoff's list"
    assert (
        sm.reason_text({"code": "water_calculated", "note": "flat since month 3"})
        == "vendor-calculated water: flat since month 3"
    )


def test_zone_stream_wells_text_only_for_hand_switched_curves():
    cohort = [f"C{i}" for i in range(6)]
    assert sm.zone_stream_wells_text({}, cohort, {}) is None
    handoff = sm.merge_ratio_cohorts({}, {"water": [*cohort[:3], "E1"]}, cohort, AT)
    assert (
        sm.zone_stream_wells_text(handoff, cohort, {"water": "ratio"}) is None
    )  # a handoff cohort alone: no new key
    mem = sm.apply_patch({}, cohort, "water", exclude=cohort[:2], code="water_gas_tied", at=AT)
    mem = sm.apply_patch(
        mem, cohort, "water", exclude=cohort[2:3], code="other", note="private remark", at=AT
    )
    txt = sm.zone_stream_wells_text(mem, cohort, {})
    assert txt == "water (Arps) fed by 3 of 6 cohort wells; off: 1 other, 2 water tied to gas"
    assert "private remark" not in txt  # a free-text note is counted, not repeated, in the drop
    both = sm.apply_patch(mem, cohort, "gas", exclude=cohort[5:], code="other", note="x", at=AT)
    both = sm.apply_patch(both, cohort, "water", add_extra=["E1"], at=AT)
    assert sm.zone_stream_wells_text(both, cohort, {"water": "ratio"}) == (
        "water (ratio vs cum oil) fed by 3 of 6 cohort wells + 1 water-only; off: 1 other, 2 water tied to gas"
        " | gas (Arps) fed by 5 of 6 cohort wells; off: 1 other"
    )
    edited = sm.apply_patch(
        handoff, cohort, "water", include=cohort[3:4], at=AT
    )  # a handoff list, then edited by hand
    assert "not on the handoff's list" in sm.zone_stream_wells_text(
        edited, cohort, {"water": "ratio"}
    )


def test_metadata_rows():
    cohort = [f"C{i}" for i in range(4)]
    assert sm.metadata_rows({}, cohort) == [] and sm.metadata_rows(None, cohort) == []
    mem = sm.apply_patch(
        {}, cohort, "water", exclude=["C1"], code="water_calculated", add_extra=["E9"], at=AT
    )
    assert sm.metadata_rows(mem, cohort) == [
        ("water_wells", "3 of 4 cohort wells + 1 water-only"),
        ("water_wells_list_source", "engineer"),
        ("water_wells_off", "C1 (vendor-calculated water)"),
        ("water_only_wells", "E9"),
    ]
    handoff = sm.merge_ratio_cohorts({}, {"water": cohort[:3]}, cohort, AT)
    rows = dict(sm.metadata_rows(handoff, cohort))
    assert (
        rows["water_wells_list_source"] == "deal-intake handoff"
        and rows["water_wells_off"] == "C3 (not on the handoff's list)"
    )


# ----------------------------------------------------------------------------- build-up roster


def test_roster_is_unchanged_in_its_old_columns_and_says_yes_when_nothing_is_switched():
    tc = _tc()
    tc.stream_membership = {}
    rows = _roster(buildup_csv(tc))
    assert [r["api10"] for r in rows] == ["W01", "W02", "X99"]
    assert [(r["gas_used"], r["water_used"], r["stream_switch_reason"]) for r in rows] == [
        ("yes", "yes", ""),  # W01: in the cohort
        ("", "", ""),  # W02: culled, not a cohort well
        ("yes", "yes", ""),  # X99: added outside the universe, in the cohort
    ]
    assert "water_wells" not in buildup_csv(tc)  # no header line for a curve with nothing switched


def test_roster_shows_switches_and_stream_only_wells():
    tc = _tc()
    tc.series = {"streams": {"water": {"fitted": {"mode": "ratio"}}}}
    mem = sm.apply_patch({}, COHORT, "water", exclude=["W01"], code="water_calculated", at=AT)
    tc.stream_membership = sm.apply_patch(mem, COHORT, "water", add_extra=["E77"], at=AT)
    text = buildup_csv(tc)
    assert (
        "# water_wells,1 of 2 cohort wells + 1 water-only (gas_used / water_used columns; a switch is not a cull)"
        in text
    )
    rows = {r["api10"]: r for r in _roster(text)}
    assert (
        rows["W01"]["gas_used"],
        rows["W01"]["water_used"],
        rows["W01"]["stream_switch_reason"],
    ) == ("yes", "no", "water: vendor-calculated water")
    assert rows["W01"]["disposition"] == "included"  # still a cohort well: a switch is not a cull
    assert (rows["X99"]["gas_used"], rows["X99"]["water_used"]) == ("yes", "yes")
    e = rows["E77"]
    assert e["disposition"] == "water only (outside the cohort; teaches the ratio)"
    assert (e["gas_used"], e["water_used"]) == ("no", "yes")
    wb = Workbook()
    write_buildup_sheet(wb.active, tc)
    sheet = [list(r) for r in wb.active.iter_rows(values_only=True)]
    hdr = next(i for i, r in enumerate(sheet) if r[0] == "api10")
    assert list(sheet[hdr]) == ROSTER_HEADERS_FULL and sheet[-1][0] == "E77"
    w01 = next(r for r in sheet[hdr + 1 :] if r[0] == "W01")
    assert w01[ROSTER_HEADERS_FULL.index("water_used")] == "no"


# ----------------------------------------------------------------------------- the drop


def _kv(zones: list[Any]) -> dict[str, Any]:
    wb = load_workbook(io.BytesIO(build_blueox_workbook(_data(zones=zones))))
    return {
        r[0]: r[1]
        for r in wb["manifest"].iter_rows(values_only=True)
        if r and r[0] is not None and r[1] is not None
    }


def test_drop_declares_stream_wells_only_where_set_and_is_byte_identical_otherwise():
    plain = _zone("WOLFCAMP A", ("4200000001",))
    switched = replace(
        _zone("WCA_1", ("4200000002",)),
        stream_wells="water (Arps) fed by 10 of 12 cohort wells; off: 2 water tied to gas",
    )
    kv = _kv([plain, switched])
    assert (
        kv["zone_stream_wells[WCA_1]"]
        == "water (Arps) fed by 10 of 12 cohort wells; off: 2 water tied to gas"
    )
    assert (
        "zone_stream_wells[WOLFCAMP A]" not in kv and "zone_water_basis[WCA_1]" not in kv
    )  # Arps water: basis key still absent
    assert not any(str(k).startswith("zone_stream_wells") for k in _kv([plain]))


def test_gpkg_manifest_carries_the_same_key(tmp_path: Path):
    import sqlite3

    from app.exports.blueox_gpkg import build_blueox_gpkg
    from tests.test_blueox_gpkg import _fixture

    data, ctx = _fixture()
    z0 = replace(
        data.zones[0],
        stream_wells="water (ratio vs cum oil) fed by 9 of 15 cohort wells + 4 water-only",
    )
    out = tmp_path / "x.gpkg"
    out.write_bytes(build_blueox_gpkg(replace(data, zones=[z0, *data.zones[1:]]), ctx))
    kv = dict(sqlite3.connect(out).execute("SELECT key, value FROM manifest"))
    assert (
        kv[f"zone_stream_wells[{z0.zone_name}]"]
        == "water (ratio vs cum oil) fed by 9 of 15 cohort wells + 4 water-only"
    )
    out.write_bytes(build_blueox_gpkg(data, ctx))
    assert not any(
        k.startswith("zone_stream_wells")
        for k in dict(sqlite3.connect(out).execute("SELECT key, value FROM manifest"))
    )


def test_water_basis_does_not_repeat_a_handoff_tier_for_a_cohort_edited_by_hand():
    series = {
        "streams": {
            "water": {
                "fitted": {"mode": "ratio", "ratio_cohort": {"n_wells": 13, "n_requested": 13}}
            }
        }
    }
    fs = {"dealintake": {"water": {"source": "measured", "radius_mi": 7.5, "tier": "validated"}}}
    as_handed = "ratio_vs_cum_oil: P50 water = WOR(cum oil) x this zone's P50 oil; WOR fitted on 13 measured wells, 7.5 mi; water tier VALIDATED"
    assert water_basis_text(series, fs) == as_handed  # unchanged
    assert water_basis_text(series, fs, {}) == as_handed
    assert (
        water_basis_text(
            series, fs, {"water": {"excluded": {}, "extra": {}, "source": "ratio_cohort"}}
        )
        == as_handed
    )
    edited = water_basis_text(
        series, fs, {"water": {"excluded": {}, "extra": {"E1": {}}, "source": "manual"}}
    )
    assert edited == (
        "ratio_vs_cum_oil: P50 water = WOR(cum oil) x this zone's P50 oil; "
        "WOR fitted on 13 wells chosen by the engineer; water tier not stated"
    )
    assert "VALIDATED" not in edited and "measured" not in edited and "7.5" not in edited
    assert (
        water_basis_text(
            {"streams": {"water": {"fitted": {"mode": "arps"}}}},
            fs,
            {"water": {"source": "manual"}},
        )
        is None
    )

"""Parent / child columns on the build-up roster (sheet + CSV)."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, datetime
from typing import Any

from openpyxl import Workbook

from app.db.models import AlignmentMethod, NormalizationBasis, TypeCurve
from app.exports.buildup import (
    ROSTER_HEADERS,
    ROSTER_HEADERS_FULL,
    SCENARIO_HEADERS,
    STREAM_HEADERS,
    buildup_csv,
    roster_api10s,
    write_buildup_sheet,
)
from app.type_curves.scenario_facts import ScenarioFacts, facts_from_columns


def _tc() -> TypeCurve:
    tc = TypeCurve()
    tc.id = uuid.uuid4()
    tc.name = "scenario_cols"
    # W01 in the universe, X99 added outside it.
    tc.included_api10s = ["W01", "X99"]
    tc.normalization_basis = NormalizationBasis.PER_LATERAL_FT
    tc.alignment_method = AlignmentMethod.PEAK_RAMP
    tc.series = {}
    tc.created_at = datetime(2026, 12, 18, tzinfo=UTC)
    well = {
        "name": "W",
        "operator": "OP",
        "formation": "WCA_2",
        "first_prod_date": "2021-01-01",
        "lateral_ft": 9000.0,
        "status": "PDP",
    }
    tc.provenance = {
        "version": 1,
        "aoi": {"polygons": [{"geometry": {}, "kind": "lasso", "area_sq_mi": 4.0}]},
        "formations": ["WCA_2"],
        "filter_snapshot": {},
        "selection_events": [],
        "universe": {
            "computed_at": "t",
            "well_count": 2,
            "wells": [{"api10": "W01", **well}, {"api10": "W02", **well}],
        },
        "partition": None,
        "exclusions": {},
        "post_save_removals": [],
    }
    return tc


_CONTEXT: dict[str, Any] = {
    "WCA_2": {
        "n_parent": 1,
        "n_child": 2,
        "parent_min_offset_ft": 1286,
        "parent_min_age_days": 1580,
        "parent_max_age_days": 1600,
    },
    "WCB_2": {"n_parent": 1, "n_child": 0, "parent_min_offset_ft": 300},
}


def _child() -> ScenarioFacts:
    facts = facts_from_columns(
        scenario_class="topfill",
        scenario_bench="WCA_2",
        parent_benches_below=["WCB_2"],
        parent_benches_above=[],
        child_censored=False,
        bench_context=_CONTEXT,
    )
    assert facts is not None
    return facts


def test_same_bench_facts_read_the_own_bench_entry_only() -> None:
    f = _child()
    # The WCB_2 entry is a VERTICAL parent: it must not leak into the
    # same-bench numbers.
    assert f.same_bench_parents == 1
    assert f.same_bench_parent_offset_ft == 1286.0
    assert f.same_bench_parent_age_days == 1580  # youngest parent
    assert f.same_bench_children == 2
    assert f.vertical_parents_below == ("WCB_2",)
    assert f.vertical_parents_above == ()


def test_scored_well_without_own_bench_entry_is_a_true_zero() -> None:
    f = facts_from_columns(
        scenario_class="standalone",
        scenario_bench="WCA_2",
        parent_benches_below=[],
        parent_benches_above=[],
        child_censored=True,
        bench_context={},
    )
    assert f is not None
    assert (f.same_bench_parents, f.same_bench_children) == (0, 0)
    assert f.same_bench_parent_offset_ft is None


def test_unscored_well_states_no_counts() -> None:
    # Class NULL = codev_context.scorable FALSE: the warehouse's own
    # has_same_bench_parent is NULL there, so no zero is printed.
    f = facts_from_columns(
        scenario_class=None,
        scenario_bench="WCA_2",
        parent_benches_below=None,
        parent_benches_above=None,
        child_censored=None,
        bench_context=_CONTEXT,
    )
    assert f is not None
    assert f.same_bench_parents is None
    assert f.same_bench_children is None
    assert f.same_bench_parent_offset_ft is None


def test_well_absent_from_the_scenario_view_has_no_facts() -> None:
    assert (
        facts_from_columns(
            scenario_class=None,
            scenario_bench=None,
            parent_benches_below=None,
            parent_benches_above=None,
            child_censored=None,
            bench_context=None,
        )
        is None
    )


def test_original_columns_keep_their_positions() -> None:
    assert ROSTER_HEADERS_FULL[: len(ROSTER_HEADERS)] == ROSTER_HEADERS
    n = len(ROSTER_HEADERS) + len(SCENARIO_HEADERS)
    assert ROSTER_HEADERS_FULL[len(ROSTER_HEADERS) : n] == SCENARIO_HEADERS
    # per-stream membership columns come last, after the scenario columns
    assert ROSTER_HEADERS_FULL[n:] == STREAM_HEADERS == ["gas_used", "water_used", "stream_switch_reason"]


def test_roster_api10s_covers_universe_and_outside_additions() -> None:
    assert sorted(roster_api10s(_tc())) == ["W01", "W02", "X99"]


def _csv_roster(text: str) -> list[dict[str, str]]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("api10,"))
    return list(csv.DictReader(io.StringIO("\n".join(lines[start:]))))


def test_csv_carries_the_columns_for_universe_and_outside_wells() -> None:
    text = buildup_csv(_tc(), {"W01": _child(), "X99": _child()})
    rows = {r["api10"]: r for r in _csv_roster(text)}
    assert rows["W01"]["scenario_bench"] == "WCA_2"
    assert rows["W01"]["scenario_class"] == "topfill"
    assert rows["W01"]["vertical_parents_below"] == "WCB_2"
    assert rows["W01"]["vertical_parents_above"] == ""
    assert rows["W01"]["same_bench_parents"] == "1"
    assert rows["W01"]["same_bench_parent_offset_ft"] == "1286.0"
    assert rows["W01"]["same_bench_parent_age_days"] == "1580"
    assert rows["W01"]["same_bench_children"] == "2"
    assert rows["W01"]["child_count_censored"] == "no"
    # A well added outside the AOI has no snapshot row but still gets facts.
    assert rows["X99"]["disposition"] == "added outside AOI/universe"
    assert rows["X99"]["same_bench_parents"] == "1"
    # A well the lookup did not return stays blank, never zero.
    assert rows["W02"]["same_bench_parents"] == ""
    assert rows["W02"]["scenario_class"] == ""
    assert "# parent_child_columns" in text
    assert "latest warehouse sync" in text


def test_without_a_lookup_the_columns_are_blank_and_the_header_says_so() -> None:
    text = buildup_csv(_tc())
    assert "not available in this export" in text
    for r in _csv_roster(text):
        assert all(r[h] == "" for h in SCENARIO_HEADERS)


def test_sheet_roster_header_and_values() -> None:
    ws = Workbook().active
    write_buildup_sheet(ws, _tc(), {"W01": _child()})
    rows = list(ws.iter_rows(values_only=True))
    header_idx = next(i for i, r in enumerate(rows) if r[0] == "api10")
    assert list(rows[header_idx]) == ROSTER_HEADERS_FULL
    w01 = next(r for r in rows[header_idx + 1 :] if r[0] == "W01")
    got = dict(zip(ROSTER_HEADERS_FULL, w01, strict=True))
    assert got["same_bench_parents"] == 1
    assert got["same_bench_parent_offset_ft"] == 1286.0
    assert got["child_count_censored"] == "no"

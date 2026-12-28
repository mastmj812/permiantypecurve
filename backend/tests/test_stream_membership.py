"""Per-stream well membership on a type curve (app.type_curves.stream_membership; docs/per-stream-membership). DB-free.

Pins: nothing switched = the curve as it always computed; a switch touches its own stream only; a ratio cohort round-trips;
every path that carries a curve forward (version, cohort edit, reaggregate) carries the membership by a stated rule;
stream-only wells need ratio mode; a stream is never left on fewer than 3 wells silently.
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from app.api import type_curves as api
from app.forecasting.ramp_arps import build_ramp_arps_rate
from app.type_curves import stream_membership as sm
from app.type_curves.aggregate import WellSeries

COHORT = ["4230100001", "4230100002", "4230100003", "4230100004", "4230100005"]
OUT = ["3002500001", "3002500002"]
AT = "2026-12-28T00:00:00+00:00"


# ----------------------------------------------------------------------------- the pure rules


def test_empty_means_every_cohort_well_feeds_every_stream():
    for mem in (None, {}):
        assert (
            sm.members(mem, COHORT, "water") == COHORT and sm.members(mem, COHORT, "gas") == COHORT
        )
        assert not sm.is_custom(mem, "water") and not sm.has_block(mem, "water")
    assert (
        sm.normalize(None, COHORT) == {}
        and sm.normalize({"water": {"excluded": {}, "extra": {}}}, COHORT) == {}
    )


def test_members_are_cohort_minus_excluded_plus_extras_in_order():
    mem = sm.apply_patch(
        {}, COHORT, "water", exclude=[COHORT[1], COHORT[3]], code="water_calculated", at=AT
    )
    assert sm.members(mem, COHORT, "water") == [COHORT[0], COHORT[2], COHORT[4]]
    assert sm.members(mem, COHORT, "gas") == COHORT  # the switch is per stream
    mem = sm.apply_patch(mem, COHORT, "water", add_extra=OUT, at=AT)
    assert sm.members(mem, COHORT, "water") == [COHORT[0], COHORT[2], COHORT[4], *OUT]
    assert sm.counts(mem, COHORT, "water") == {
        "n_cohort": 5,
        "n_excluded": 2,
        "n_extra": 2,
        "n_members": 5,
    }
    assert mem["water"]["excluded"][COHORT[1]] == {
        "code": "water_calculated",
        "note": None,
        "at": AT,
    }
    assert mem["water"]["source"] == "manual"


def test_oil_is_never_switched_and_shapes_are_checked():
    with pytest.raises(ValueError, match="oil decides the cohort"):
        sm.normalize({"oil": {"excluded": {COHORT[0]: {}}}}, COHORT)
    with pytest.raises(ValueError, match="oil decides the cohort"):
        sm.apply_patch({}, COHORT, "oil", exclude=[COHORT[0]])
    with pytest.raises(ValueError, match="not in the cohort"):
        sm.normalize({"water": {"excluded": {OUT[0]: {}}}}, COHORT)
    with pytest.raises(ValueError, match="is in the cohort"):
        sm.normalize({"water": {"extra": {COHORT[0]: {}}}}, COHORT)
    with pytest.raises(ValueError, match="unknown reason code"):
        sm.apply_patch({}, COHORT, "water", exclude=[COHORT[0]], code="because")
    with pytest.raises(ValueError, match="only a cohort well"):
        sm.apply_patch({}, COHORT, "water", exclude=[OUT[0]])
    with pytest.raises(ValueError, match="in the cohort already"):
        sm.apply_patch({}, COHORT, "water", add_extra=[COHORT[0]])


def test_switching_back_on_clears_the_block():
    mem = sm.apply_patch({}, COHORT, "water", exclude=[COHORT[0]], at=AT)
    assert sm.apply_patch(mem, COHORT, "water", include=[COHORT[0]]) == {}


def test_stream_only_wells_need_ratio_mode():
    mem = sm.apply_patch({}, COHORT, "water", add_extra=OUT, at=AT)
    sm.validate_modes(mem, {"water": "ratio"})
    with pytest.raises(ValueError, match="2 water-only well"):
        sm.validate_modes(mem, {})  # Arps
    gas = sm.apply_patch({}, COHORT, "gas", add_extra=OUT[:1], at=AT)
    with pytest.raises(ValueError, match="1 gas-only well"):
        sm.validate_modes(gas, {"water": "ratio"})  # the rule is per stream
    sm.validate_modes(
        sm.apply_patch({}, COHORT, "water", exclude=COHORT[:1]), {}
    )  # exclusions are fine in Arps


def test_a_ratio_cohort_translates_to_the_same_wells():
    listed = [OUT[0], COHORT[2], COHORT[0], OUT[1]]
    mem = sm.merge_ratio_cohorts({}, {"water": listed}, COHORT, AT)
    assert set(sm.members(mem, COHORT, "water")) == set(listed)
    assert (
        set(mem["water"]["excluded"]) == {COHORT[1], COHORT[3], COHORT[4]}
        and list(mem["water"]["extra"]) == OUT
    )
    assert mem["water"]["source"] == "ratio_cohort"
    # a list equal to the cohort is still a ratio cohort (the fit keeps reporting itself as one)
    same = sm.merge_ratio_cohorts({}, {"water": COHORT}, COHORT, AT)
    assert (
        sm.has_block(same, "water")
        and not sm.is_custom(same, "water")
        and sm.members(same, COHORT, "water") == COHORT
    )


def test_merge_keeps_a_matching_block_and_never_overwrites_a_manual_one():
    manual = sm.apply_patch({}, COHORT, "water", exclude=COHORT[3:], code="water_gas_tied", at=AT)
    kept = sm.merge_ratio_cohorts(manual, {"water": COHORT[:3]}, COHORT, "later")
    assert kept == manual  # same wells: the reasons survive
    with pytest.raises(ValueError, match="different wells"):
        sm.merge_ratio_cohorts(manual, {"water": COHORT[:2]}, COHORT, "later")
    old = sm.merge_ratio_cohorts({}, {"water": COHORT[:3]}, COHORT, AT)
    new = sm.merge_ratio_cohorts(
        old, {"water": COHORT[:2]}, COHORT, "later"
    )  # an explicit list replaces a ratio cohort
    assert sm.members(new, COHORT, "water") == COHORT[:2]


def test_a_ratio_cohort_block_is_dropped_when_its_stream_leaves_ratio_mode_and_a_manual_one_is_not():
    rc = sm.merge_ratio_cohorts({}, {"water": [*COHORT[:3], *OUT]}, COHORT, AT)
    assert sm.drop_ratio_cohort_blocks(rc, {"water": "ratio"}) == rc
    assert sm.drop_ratio_cohort_blocks(rc, {}) == {}
    manual = sm.apply_patch({}, COHORT, "water", exclude=COHORT[:1], add_extra=OUT, at=AT)
    assert sm.drop_ratio_cohort_blocks(manual, {}) == manual
    with pytest.raises(ValueError, match="water-only"):
        sm.validate_modes(manual, {})


def test_rebase_manual_block_follows_the_cohort():
    mem = sm.apply_patch(
        {}, COHORT, "water", exclude=COHORT[:2], add_extra=OUT, code="water_calculated", at=AT
    )
    # version / cohort edit: one excluded well removed, one extra joins the cohort, one new well
    new = [COHORT[1], COHORT[2], COHORT[3], OUT[0], "4230100009"]
    out = sm.rebase(mem, COHORT, new)
    assert list(out["water"]["excluded"]) == [COHORT[1]]  # the removed well's switch went with it
    assert list(out["water"]["extra"]) == [
        OUT[1]
    ]  # the extra now in the cohort is an ordinary member
    assert "4230100009" in sm.members(
        out, new, "water"
    )  # a well new to the cohort feeds every stream
    out["water"]["excluded"][COHORT[1]]["note"] = "edited"
    assert mem["water"]["excluded"][COHORT[1]]["note"] is None  # deep copy
    # remove then re-add: the switch is NOT restored
    without = [a for a in COHORT if a != COHORT[0]]
    readded = sm.rebase(sm.rebase(mem, COHORT, without), without, COHORT)
    assert COHORT[0] in sm.members(readded, COHORT, "water") and COHORT[1] not in sm.members(
        readded, COHORT, "water"
    )
    assert sm.rebase({}, COHORT, new) == {} and sm.rebase(None, COHORT, new) == {}


def test_rebase_ratio_cohort_block_keeps_its_well_list():
    listed = [COHORT[0], COHORT[2], *OUT]
    mem = sm.merge_ratio_cohorts({}, {"water": listed}, COHORT, AT)
    new = [COHORT[2], COHORT[3], OUT[0], "4230100009"]
    out = sm.rebase(mem, COHORT, new)
    assert set(sm.members(out, new, "water")) == set(
        listed
    )  # the new cohort well does not join the list
    assert out["water"]["source"] == "ratio_cohort" and out["water"]["extra"][OUT[1]]["at"] == AT


# ----------------------------------------------------------------------------- the migration's backfill


def _migration() -> Any:
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0041_tc_stream_membership.py"
    )
    spec = importlib.util.spec_from_file_location("mig0041", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def test_backfill_equals_the_request_translation():
    mig = _migration()
    assert mig.down_revision == "0040_tag_review_items"
    assert (
        len(mig.revision) <= 32
    )  # alembic_version.version_num is varchar(32): a longer id rolls the upgrade back
    for listed in ([OUT[0], COHORT[2], COHORT[0]], COHORT, OUT, [COHORT[4]]):
        got = mig.backfill_membership(COHORT, {"water": {"api10s": listed, "n_wells": len(listed)}})
        want = sm.merge_ratio_cohorts({}, {"water": listed}, COHORT, mig.BACKFILL_AT)
        assert got == want and set(sm.members(got, COHORT, "water")) == set(listed)
        assert sm.normalize(got, COHORT) == got  # what the migration writes is canonical
    assert (
        mig.backfill_membership(COHORT, None) == {}
        and mig.backfill_membership(COHORT, {"water": {"api10s": []}}) == {}
    )
    assert mig.backfill_membership(COHORT, {"oil": {"api10s": COHORT}}) == {}


# ----------------------------------------------------------------------------- compute


def _rates(qi: float, Di: float = 2.0, peak: int = 2) -> list[float | None]:
    return list(
        build_ramp_arps_rate(
            n_months=600, qo=qi / 2.5, qi=qi, peak_index=peak, Di=Di, b=1.0, Df=0.08
        )
    )


def _wells(ids: list[str]) -> list[WellSeries]:
    out = []
    for k, a in enumerate(ids):
        m = 1.0 + 0.15 * k
        # the last two COHORT wells carry "vendor" water: ten times the others
        water = 3000.0 * m * (10.0 if a in COHORT[3:] else 1.0)
        out.append(
            WellSeries(
                api10=a,
                lateral_ft=10000.0,
                proppant_lbs=None,
                oil_rates=_rates(900.0 * m),
                gas_rates=_rates(2500.0 * m, Di=1.5, peak=4),
                water_rates=_rates(water, Di=3.0, peak=0),
            )
        )
    return out


class _Result:
    def scalars(self) -> _Result:
        return self

    def all(self) -> list[Any]:
        return []


class _Session:
    def execute(self, *_a: Any, **_k: Any) -> _Result:
        return _Result()


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """_compute with the three DB loaders replaced by in-memory wells; records what each was asked for."""
    seen: dict[str, Any] = {"anchor_calls": [], "loader_anchors": [], "ratio": []}
    wells = {w.api10: w for w in _wells([*COHORT, *OUT])}

    def anchors(_s: Any, _tc: Any, api10s: Any) -> dict[str, int]:
        ids = list(api10s)
        seen["anchor_calls"].append(ids)
        return {
            "oil": 2,
            "gas": 4,
            "water": len(ids),
        }  # water's anchor depends on WHO is asked about

    def forecast(_s: Any, _tc: Any, api10s: Any, **kw: Any) -> list[WellSeries]:
        seen["loader_anchors"].append(("forecast", copy.deepcopy(kw.get("ramp_anchors"))))
        return [wells[a] for a in api10s]

    def observed(_s: Any, api10s: Any, **kw: Any) -> list[WellSeries]:
        seen["loader_anchors"].append(("observed", copy.deepcopy(kw.get("ramp_anchors"))))
        return [
            WellSeries(
                api10=w.api10,
                lateral_ft=w.lateral_ft,
                proppant_lbs=None,
                oil_rates=w.oil_rates[:36],
                gas_rates=w.gas_rates[:36],
                water_rates=w.water_rates[:36],
            )
            for w in (wells[a] for a in api10s)
        ]

    def ratio(_s: Any, _tc: Any, api10s: list[str], stream_name: str, **_k: Any) -> dict[str, Any]:
        seen["ratio"].append((stream_name, list(api10s)))
        if len(api10s) < 3:
            raise HTTPException(
                status_code=422,
                detail=f"ratio cohort for {stream_name}: {len(api10s)} wells; need >= 3",
            )
        return {
            "mode": "ratio",
            "ratio_cohort": {"n_wells": len(api10s), "n_requested": len(api10s)},
            "eur_per_unit": 1.0,
        }

    monkeypatch.setattr(api, "cohort_ramp_anchors", anchors)
    monkeypatch.setattr(api, "load_wells_with_forecast", forecast)
    monkeypatch.setattr(api, "load_well_series", observed)
    monkeypatch.setattr(api, "_ratio_on_cohort", ratio)
    return seen


def _compute(**kw: Any) -> dict[str, Any]:
    return api._compute(
        _Session(), list(COHORT), basis="per_lateral_ft", alignment="peak_ramp", n_months=None, **kw
    )  # type: ignore[arg-type]


def test_nothing_switched_computes_exactly_as_before(stack: dict[str, Any]):
    base = _compute()
    assert _compute(stream_membership={}) == base and _compute(stream_membership=None) == base
    assert "stream_members" not in base and "ratio_cohorts" not in base
    assert (
        stack["anchor_calls"] == [COHORT] * 3
    )  # one anchor pass over the cohort per compute, no extra


def test_a_water_switch_changes_water_only(stack: dict[str, Any]):
    base = _compute()
    mem = sm.apply_patch({}, COHORT, "water", exclude=COHORT[3:], code="water_calculated", at=AT)
    out = _compute(stream_membership=mem)
    for s in ("oil", "gas"):
        assert (
            out["streams"][s] == base["streams"][s]
            and out["observed_streams"][s] == base["observed_streams"][s]
        )
    w0, w1 = base["streams"]["water"], out["streams"]["water"]
    # the two wells with 10x water are gone from water: the mean rate falls by more than half, the P50 (a median) by less
    assert w1["mean"][12] < 0.5 * w0["mean"][12]
    assert w1["p50"][12] < w0["p50"][12]
    assert w1["fitted"]["eur_per_unit"] < w0["fitted"]["eur_per_unit"]
    assert (
        max(out["observed_streams"]["water"]["well_count"]) == 3
        and max(base["observed_streams"]["water"]["well_count"]) == 5
    )
    assert max(out["observed_streams"]["oil"]["well_count"]) == 5  # the wells still feed oil
    assert out["n_wells"] == base["n_wells"] == 5
    assert out["stream_members"] == {
        "water": {"n_cohort": 5, "n_excluded": 2, "n_extra": 0, "n_members": 3}
    }


def test_a_switched_stream_is_anchored_on_its_own_members_and_both_loaders_get_the_same_anchors(
    stack: dict[str, Any],
):
    mem = sm.apply_patch({}, COHORT, "water", exclude=COHORT[3:], at=AT)
    _compute(stream_membership=mem)
    assert stack["anchor_calls"] == [COHORT, COHORT[:3]]  # the cohort, then water's own members
    (k1, a1), (k2, a2) = stack["loader_anchors"]
    assert (k1, k2) == ("forecast", "observed") and a1 == a2 == {"oil": 2, "gas": 4, "water": 3}


def test_fewer_than_three_wells_on_an_arps_stream_is_refused(stack: dict[str, Any]):
    mem = sm.apply_patch({}, COHORT, "water", exclude=COHORT[2:], at=AT)
    with pytest.raises(HTTPException) as e:
        _compute(stream_membership=mem)
    assert e.value.status_code == 422 and "water: 2 of 5 cohort wells feed it" in e.value.detail


def test_ratio_stream_with_its_own_wells_is_fitted_on_exactly_those_wells(stack: dict[str, Any]):
    mem = sm.apply_patch({}, COHORT, "water", exclude=COHORT[3:], add_extra=OUT, at=AT)
    base = _compute()
    out = _compute(stream_modes={"water": "ratio"}, stream_membership=mem)
    assert stack["ratio"] == [("water", [*COHORT[:3], *OUT])]
    assert out["ratio_cohorts"] == {"water": {"api10s": [*COHORT[:3], *OUT], "n_wells": 5}}
    assert out["streams"]["water"]["fitted"]["mode"] == "ratio"
    # a ratio stream's bands stay the curve cohort's, as for a saved ratio cohort; oil and gas untouched
    for k in ("p10", "p50", "p90", "mean"):
        assert out["streams"]["water"][k] == base["streams"]["water"][k]
    assert (
        out["streams"]["oil"] == base["streams"]["oil"]
        and out["streams"]["gas"] == base["streams"]["gas"]
    )
    assert stack["anchor_calls"][-1] == COHORT  # no per-stream anchor pass for a ratio stream


def test_a_ratio_cohort_request_reaches_the_fit_as_the_same_wells(stack: dict[str, Any]):
    listed = [COHORT[0], COHORT[2], COHORT[4], OUT[1]]
    mem = api._membership_or_400(None, {"water": listed}, list(COHORT), {"water": "ratio"})
    out = _compute(stream_modes={"water": "ratio"}, stream_membership=mem)
    assert (
        set(stack["ratio"][0][1]) == set(listed) and out["ratio_cohorts"]["water"]["n_wells"] == 4
    )
    same = api._membership_or_400(None, {"water": list(COHORT)}, list(COHORT), {"water": "ratio"})
    _compute(stream_modes={"water": "ratio"}, stream_membership=same)
    assert stack["ratio"][-1] == (
        "water",
        COHORT,
    )  # a list equal to the cohort is still fitted as a ratio cohort


def test_a_ratio_stream_left_with_no_wells_is_refused_not_fitted_on_the_cohort(
    stack: dict[str, Any],
):
    mem = sm.apply_patch({}, COHORT, "water", exclude=COHORT, at=AT)
    with pytest.raises(HTTPException) as e:
        _compute(stream_modes={"water": "ratio"}, stream_membership=mem)
    assert e.value.status_code == 422 and stack["ratio"] == [("water", [])]


def test_request_checks_surface_as_400():
    with pytest.raises(HTTPException) as e:
        api._membership_or_400({"water": {"extra": {OUT[0]: {}}}}, None, list(COHORT), {})
    assert e.value.status_code == 400 and "water-only" in e.value.detail
    with pytest.raises(HTTPException) as e:
        api._membership_or_400({"oil": {"excluded": {COHORT[0]: {}}}}, None, list(COHORT), {})
    assert e.value.status_code == 400


# ----------------------------------------------------------------------------- carried forward, never dropped


def _tc(membership: dict[str, Any], series: dict[str, Any] | None = None) -> Any:
    tc = api.TypeCurve()
    tc.included_api10s = list(COHORT)
    tc.stream_membership = membership
    tc.series = series or {}
    return tc


def test_reaggregate_reads_the_stored_membership_and_rechecks_it():
    mem = sm.apply_patch({}, COHORT, "water", exclude=COHORT[:1], at=AT)
    assert api._reaggregate_membership(_tc(mem), list(COHORT)) == mem
    extra = sm.apply_patch({}, COHORT, "water", add_extra=OUT, at=AT)
    ratio_series = {"streams": {"water": {"fitted": {"mode": "ratio"}}}}
    assert api._reaggregate_membership(_tc(extra, ratio_series), list(COHORT)) == extra
    with pytest.raises(HTTPException) as e:
        api._reaggregate_membership(
            _tc(extra), list(COHORT)
        )  # saved as Arps water, with water-only wells
    assert e.value.status_code == 400 and "cannot re-aggregate" in e.value.detail


def test_a_curve_that_missed_the_backfill_still_reads_its_saved_ratio_cohort():
    series = {"ratio_cohorts": {"water": {"api10s": [COHORT[0], COHORT[1], OUT[0]], "n_wells": 3}}}
    mem = api._stored_membership(_tc({}, series))
    assert (
        set(sm.members(mem, COHORT, "water")) == {COHORT[0], COHORT[1], OUT[0]}
        and mem["water"]["source"] == "ratio_cohort"
    )
    manual = sm.apply_patch({}, COHORT, "water", exclude=COHORT[:1], at=AT)
    assert (
        api._stored_membership(_tc(manual, series)) == manual
    )  # the column wins where it has the stream


def test_the_row_and_the_patch_model_expose_membership():
    assert (
        "stream_membership" in api.TypeCurveRow.model_fields
        and "stream_membership" in api.SaveRequest.model_fields
    )
    assert "stream_membership" in api.ComputeRequest.model_fields
    assert (
        api.WorkspaceWell.model_fields["water_used"].default is True
        and api.WorkspaceWell.model_fields["gas_used"].default is True
    )
    with pytest.raises(ValueError):
        api.StreamMembershipPatch(stream="oil", exclude=[COHORT[0]])
    assert api.StreamMembershipPatch(stream="water").code == "other"


# ----------------------------------------------------------------------------- stream-only wells listing


def test_stream_only_rows_follow_the_membership_and_carry_headers_and_distance():
    from types import SimpleNamespace

    mem = sm.apply_patch({}, COHORT, "water", add_extra=OUT, at=AT)
    mem = sm.apply_patch(mem, COHORT, "gas", add_extra=[OUT[1]], at=AT)
    known = {
        OUT[0]: SimpleNamespace(
            name="STATE 1H",
            operator="Op",
            formation="WCA_1",
            county="Lea",
            first_prod_date=None,
            lateral_ft=9800,
            water_source="measured",
            wor_total_24=3.2,
        )
    }
    rows = api.stream_only_rows(mem, known, {OUT[0]: 12.5})
    assert [(r.stream, r.api10) for r in rows] == [
        ("gas", OUT[1]),
        ("water", OUT[0]),
        ("water", OUT[1]),
    ]
    w0 = rows[1]
    assert (
        w0.well_name,
        w0.well_water_source,
        w0.well_wor_total_24,
        w0.distance_mi,
        w0.added_at,
        w0.known,
    ) == ("STATE 1H", "measured", 3.2, 12.5, AT, True)
    assert (
        rows[2].known is False and rows[2].distance_mi is None
    )  # not in the local wells table: stated, not hidden
    assert api.stream_only_rows({}, {}, {}) == []
    flagged = api.stream_only_rows(mem, known, {}, {OUT[0]})
    assert [r.has_forecast for r in flagged] == [
        False,
        True,
        False,
    ]  # gas OUT[1], water OUT[0], water OUT[1]
    assert all(r.has_forecast for r in rows)  # not asked: not flagged


def test_distance_query_is_bound_parameters_and_geography():
    q = " ".join(str(api._STREAM_ONLY_DISTANCE_SQL).split())
    assert "ANY(:cohort)" in q and "ANY(:extras)" in q and "::geography" in q and "/ 1609.344" in q

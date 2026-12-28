"""Type-well build-up sheet + CSV — the partner-facing deliverable.

Pure writers over ``compute_buildup`` (no DB, no HTTP): everything
comes from the TypeCurve row itself, so the deal workbook stays
callable with ``session=None`` and the per-curve zip needs no extra
queries. Layout follows the house metadata-sheet conventions (bold
two-column header block, blank-row section separators).

Sheet sections:
  1. header block — curve identity, formations, AOI, universe as-of,
     stated cull criteria (or the degraded/no-AOI note)
  2. waterfall — stage | description | wells culled | wells remaining,
     closed by "+ added outside AOI" and the reconciled final count
  3. per-well roster grouped by disposition (included first, culls in
     stage order), with reason code + note on the coded stages, then the
     parent / child columns (``SCENARIO_HEADERS``)

The parent / child columns are the one part that does not come from the
TypeCurve row: the caller passes ``scenario`` (api10 -> ScenarioFacts,
``type_curves.scenario_facts.load_scenario_facts``). The writers stay
pure. Without it the columns are blank and the header says so.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from typing import Any

from app.db.models import TypeCurve
from app.type_curves import stream_membership as sm
from app.type_curves.buildup import (
    STAGE_DESCRIPTIONS,
    Buildup,
    BuildupRow,
    compute_buildup,
    reason_label,
)
from app.type_curves.scenario_facts import ScenarioFacts
from app.wells_api.filters import SPACING_SENTINEL_FT

ROSTER_HEADERS = [
    "api10",
    "well_name",
    "operator",
    "first_prod_date",
    "lateral_ft",
    "spacing_ft",
    "formation",
    "disposition",
    "reason_code",
    "reason",
    "note",
]

# Parent / child at the well's own first production (curated.dev_scenario,
# sql/50). Appended AFTER the original columns so their positions hold.
# Vertical = another bench (parent midpoint <= 660 ft, |dTVD| <= 1,000 ft).
# Same bench = the co-extent rule (1,320 ft, >= 30 % lateral overlap);
# parent online > 180 d earlier, child > 180 d later.
SCENARIO_HEADERS = [
    "scenario_bench",
    "scenario_class",
    "vertical_parents_below",
    "vertical_parents_above",
    "same_bench_parents",
    "same_bench_parent_offset_ft",
    "same_bench_parent_age_days",
    "same_bench_children",
    "child_count_censored",
]
# Per-stream membership (app/type_curves/stream_membership.py): whether each
# cohort well feeds the curve's gas / water, and why not. Appended after the
# scenario columns so every earlier position holds. Blank on culled rows.
STREAM_HEADERS = ["gas_used", "water_used", "stream_switch_reason"]
ROSTER_HEADERS_FULL = ROSTER_HEADERS + SCENARIO_HEADERS + STREAM_HEADERS

SCENARIO_NOTE_LIVE = (
    "at each well's own first production, from curated.dev_scenario as of "
    "the latest warehouse sync (not the universe snapshot). scenario_bench "
    "= the depth-corrected bench the well was scored on (can differ from "
    "formation). Vertical = another bench, parent midpoint <= 660 ft and "
    "|dTVD| <= 1,000 ft. Same bench = same scenario_bench, within 1,320 ft "
    "with >= 30 % lateral overlap; parent online > 180 d earlier, child "
    "> 180 d later; offset = closest parent's lateral midpoint; age = "
    "youngest parent's days online. Blank = well not scored. "
    "child_count_censored = yes: too young to have a child yet"
)
SCENARIO_NOTE_ABSENT = "not available in this export (no well lookup supplied)"

ScenarioMap = Mapping[str, ScenarioFacts]

# Roster group order: the survivors first, then culls in stage order.
_DISPOSITION_ORDER = ["included"] + [k for k, _ in STAGE_DESCRIPTIONS]


def _sorted_roster(b: Buildup) -> list[BuildupRow]:
    rank = {k: i for i, k in enumerate(_DISPOSITION_ORDER)}
    return sorted(b.rows, key=lambda r: (rank.get(r.disposition, 99), r.api10))


def _yes_no(v: bool | None) -> str | None:
    return None if v is None else ("yes" if v else "no")


def _scenario_values(f: ScenarioFacts | None) -> list[Any]:
    if f is None:
        return [None] * len(SCENARIO_HEADERS)
    return [
        f.scenario_bench,
        f.scenario_class,
        "; ".join(f.vertical_parents_below) or None,
        "; ".join(f.vertical_parents_above) or None,
        f.same_bench_parents,
        f.same_bench_parent_offset_ft,
        f.same_bench_parent_age_days,
        f.same_bench_children,
        _yes_no(f.child_censored),
    ]


def _out_of_universe_values(
    api10: str, scenario: ScenarioMap | None, membership: Mapping[str, Any] | None = None
) -> list[Any]:
    row: list[Any] = [None] * len(ROSTER_HEADERS)
    row[0] = api10
    row[ROSTER_HEADERS.index("disposition")] = "added outside AOI/universe"
    return [
        *row,
        *_scenario_values((scenario or {}).get(api10)),
        *sm.roster_cells(membership, api10, in_cohort=True),
    ]


def _stream_only_values(api10: str, streams: list[str]) -> list[Any]:
    """A well outside the cohort that feeds one stream only: not a cull and not a cohort well."""
    row: list[Any] = [None] * len(ROSTER_HEADERS_FULL)
    row[0] = api10
    row[ROSTER_HEADERS.index("disposition")] = (
        f"{' + '.join(streams)} only (outside the cohort; teaches the ratio)"
    )
    for st in sm.STREAMS:
        row[ROSTER_HEADERS_FULL.index(f"{st}_used")] = "yes" if st in streams else "no"
    return row


def _stream_only_rows(tc: TypeCurve) -> list[list[Any]]:
    mem = tc.stream_membership or {}
    by_well: dict[str, list[str]] = {}
    for st in sm.STREAMS:
        for a in sm.extras(mem, st):
            by_well.setdefault(a, []).append(st)
    return [_stream_only_values(a, sts) for a, sts in by_well.items()]


def _roster_values(
    r: BuildupRow,
    scenario: ScenarioMap | None = None,
    membership: Mapping[str, Any] | None = None,
) -> list[Any]:
    disposition = r.annotation if r.annotation else r.disposition
    # Class disclosure: 2800.0 is Novi's no-neighbor cap, not a measured
    # distance, and NULL is "absent from WellSpacing" rather than zero.
    # Name both classes — a blank cell reads as a data gap in the export.
    spacing: Any = r.lateral_closer_xy_ft
    if spacing == SPACING_SENTINEL_FT:
        spacing = "no neighbor (2800 cap)"
    elif spacing is None:
        spacing = "no spacing data"
    return [
        r.api10,
        r.name,
        r.operator,
        r.first_prod_date,
        r.lateral_ft,
        spacing,
        r.formation,
        disposition,
        r.reason_code,
        reason_label(r.reason_code),
        r.note,
        *_scenario_values((scenario or {}).get(r.api10)),
        *sm.roster_cells(membership, r.api10, in_cohort=r.disposition == "included"),
    ]


def _header_block(
    tc: TypeCurve, b: Buildup, scenario: ScenarioMap | None = None
) -> list[tuple[str, Any]]:
    lines: list[tuple[str, Any]] = [
        ("curve_name", tc.name),
        ("curve_id", str(tc.id)),
        ("created_at", tc.created_at.isoformat() if tc.created_at else ""),
    ]
    if b.header is not None:
        h = b.header
        lines.append(("formations", ", ".join(h.formations) or "(none)"))
        aoi = f"{h.aoi_polygon_count}"
        if h.aoi_total_area_sq_mi is not None:
            aoi += f" (total {h.aoi_total_area_sq_mi} sq mi)"
        lines.append(("aoi_polygons", aoi))
        if h.universe_computed_at:
            lines.append(
                (
                    "universe_computed_at",
                    f"{h.universe_computed_at} "
                    "(as-of snapshot; later warehouse syncs not reflected)",
                )
            )
        lines.append(
            (
                "starting_universe",
                f"{h.universe_count} wells (formation + AOI only)",
            )
        )
        lines.extend(h.criteria)
        if h.cutoff_months is not None:
            lines.append(
                (
                    "forecast_cutoff",
                    f"{h.cutoff_months} months post-peak minimum history",
                )
            )
    lines.append(
        (
            "parent_child_columns",
            SCENARIO_NOTE_LIVE if scenario is not None else SCENARIO_NOTE_ABSENT,
        )
    )
    mem = tc.stream_membership or {}
    included = list(tc.included_api10s or [])
    for stream in sm.STREAMS:
        txt = sm.wells_text(mem, included, stream)
        if txt is not None:
            lines.append((f"{stream}_wells", f"{txt} (gas_used / water_used columns; a switch is not a cull)"))
    for note in b.notes:
        lines.append(("note", note))
    return lines


def _waterfall_rows(b: Buildup) -> list[list[Any]]:
    rows: list[list[Any]] = [
        [
            "universe",
            "Formation wells inside AOI",
            None,
            b.header.universe_count if b.header else 0,
        ],
    ]
    for w in b.waterfall:
        rows.append([w.stage, w.description, w.culled, w.remaining])
    rows.append(
        [
            "added_outside_aoi",
            "Add-wells / pasted list (outside universe)",
            None,
            f"+{len(b.out_of_universe_included)}",
        ]
    )
    rows.append(["final_cohort", "Final type-curve cohort", None, b.included_count])
    return rows


def roster_api10s(tc: TypeCurve) -> list[str]:
    """Every api10 the roster prints: what the caller looks up for the
    parent / child columns."""
    b = compute_buildup(tc)
    return [r.api10 for r in b.rows] + list(b.out_of_universe_included)


def write_buildup_sheet(ws: Any, tc: TypeCurve, scenario: ScenarioMap | None = None) -> None:
    """Render the build-up sheet onto an openpyxl worksheet."""
    from openpyxl.styles import Font

    bold = Font(bold=True)
    b = compute_buildup(tc)

    def append_bold(values: list[Any]) -> None:
        ws.append(values)
        for col_idx in range(1, len(values) + 1):
            ws.cell(row=ws.max_row, column=col_idx).font = bold

    # -- section 1: header block ------------------------------------
    append_bold(["field", "value"])
    for key, value in _header_block(tc, b, scenario):
        ws.append([key, value])
    ws.append([])

    # -- section 2: waterfall ----------------------------------------
    if b.waterfall:
        append_bold(["stage", "description", "wells_culled", "wells_remaining"])
        for row in _waterfall_rows(b):
            ws.append(row)
        ws.append([])

    # -- section 3: roster -------------------------------------------
    append_bold(ROSTER_HEADERS_FULL)
    mem = tc.stream_membership or {}
    for r in _sorted_roster(b):
        ws.append(_roster_values(r, scenario, mem))
    for api10 in b.out_of_universe_included:
        ws.append(_out_of_universe_values(api10, scenario, mem))
    for row in _stream_only_rows(tc):
        ws.append(row)

    ws.column_dimensions["A"].width = 20
    ws.column_dimensions["B"].width = 42
    for letter in ("C", "D", "E", "F", "G"):
        ws.column_dimensions[letter].width = 16
    for letter in ("H", "I", "J"):
        ws.column_dimensions[letter].width = 24
    for letter in ("L", "M", "N", "O", "P", "Q", "R", "S", "T"):
        ws.column_dimensions[letter].width = 22


def buildup_csv(tc: TypeCurve, scenario: ScenarioMap | None = None) -> str:
    """CSV twin of the sheet for the per-curve zip: `#`-prefixed header
    and waterfall comment blocks, then the roster table."""
    b = compute_buildup(tc)
    buf = io.StringIO()
    w = csv.writer(buf)

    for key, value in _header_block(tc, b, scenario):
        w.writerow([f"# {key}", value])
    if b.waterfall:
        w.writerow(["# stage", "description", "wells_culled", "wells_remaining"])
        for row in _waterfall_rows(b):
            w.writerow([f"# {row[0]}", *row[1:]])

    w.writerow(ROSTER_HEADERS_FULL)
    mem = tc.stream_membership or {}
    for r in _sorted_roster(b):
        w.writerow(_roster_values(r, scenario, mem))
    for api10 in b.out_of_universe_included:
        w.writerow(_out_of_universe_values(api10, scenario, mem))
    for row in _stream_only_rows(tc):
        w.writerow(row)
    return buf.getvalue()


def funnel_tables(tc: TypeCurve) -> tuple[bool, list[list[str]], list[tuple[str, str]]]:
    """The waterfall + header criteria as display strings, for the deal
    dossier's funnel slide — the same rows the xlsx buildup sheet writes.
    Returns (degraded, waterfall rows [stage, description, culled,
    remaining], criteria lines). Degraded = provenance not captured (old
    save): the caller says so instead of fabricating a funnel."""
    b = compute_buildup(tc)
    if b.degraded:
        return True, [], []

    def cell(v: Any) -> str:
        if v is None:
            return "—"
        if isinstance(v, int | float):
            return f"{v:,.0f}"
        return str(v)

    rows = [[cell(c) for c in r] for r in _waterfall_rows(b)]
    skip = {"curve_name", "curve_id", "created_at"}
    criteria = [(str(k), cell(v)) for k, v in _header_block(tc, b) if k not in skip]
    return False, rows, criteria

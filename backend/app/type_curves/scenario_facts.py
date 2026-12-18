"""Parent / child facts for the build-up roster.

The build-up export states, per well, what was already producing around
it when it came on (``curated.dev_scenario``, sql/50, synced verbatim onto
``wells``). anduin never reclassifies: every value here is a passthrough
of the synced row, read at EXPORT time.

Why live and not from the universe snapshot: the snapshot keeps only what
the scenario cull stage needs (class, bench, other-bench parent facts).
It has no same-bench facts, and wells added outside the AOI have no
snapshot row at all. The facts describe the well at its own first
production, so a later warehouse sync restates them only when the
warehouse itself revised a neighbour. The export says which read it is.

Same-bench facts come from the well's own-bench entry of
``scenario_bench_context`` (house co-extent rule: 1,320 ft and >= 30 %
lateral overlap; parent = online > 180 d earlier, child = > 180 d later).
The vertical class and parent benches are the 660 ft / 1,000 ft rule of
sql/50. Two different rules, two groups of columns.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Well

# Stay far below the 65,535 bind-parameter cap on the IN list.
_CHUNK = 5_000


@dataclass(frozen=True)
class ScenarioFacts:
    """One well's development scenario, as synced from the warehouse."""

    # TVD-corrected bench the warehouse scored the well on. "Same bench"
    # below means THIS bench, which can differ from the roster's formation.
    scenario_bench: str | None
    scenario_class: str | None
    vertical_parents_below: tuple[str, ...]
    vertical_parents_above: tuple[str, ...]
    same_bench_parents: int | None
    same_bench_parent_offset_ft: float | None
    same_bench_parent_age_days: int | None
    same_bench_children: int | None
    child_censored: bool | None


def _int(v: Any) -> int | None:
    return int(v) if v is not None else None


def _float(v: Any) -> float | None:
    return float(v) if v is not None else None


def facts_from_columns(
    *,
    scenario_class: str | None,
    scenario_bench: str | None,
    parent_benches_below: list[str] | None,
    parent_benches_above: list[str] | None,
    child_censored: bool | None,
    bench_context: dict[str, Any] | None,
) -> ScenarioFacts | None:
    """Pure mapping from the synced columns. ``None`` = the well is not in
    ``curated.dev_scenario`` (no production or no stick), so the roster
    leaves its cells blank instead of printing zeros."""
    if scenario_bench is None and scenario_class is None and bench_context is None:
        return None
    own: dict[str, Any] = {}
    if scenario_bench is not None and isinstance(bench_context, dict):
        entry = bench_context.get(scenario_bench)
        if isinstance(entry, dict):
            own = entry
    # Same-bench counts follow the warehouse's own flag: stated only for a
    # scored well (class not NULL). There, no own-bench entry means no
    # same-bench neighbour under the co-extent rule, a true zero.
    scored = scenario_class is not None
    parents = (_int(own.get("n_parent")) or 0) if scored else None
    children = (_int(own.get("n_child")) or 0) if scored else None
    return ScenarioFacts(
        scenario_bench=scenario_bench,
        scenario_class=scenario_class,
        vertical_parents_below=tuple(parent_benches_below or ()),
        vertical_parents_above=tuple(parent_benches_above or ()),
        same_bench_parents=parents,
        same_bench_parent_offset_ft=_float(own.get("parent_min_offset_ft")) if scored else None,
        same_bench_parent_age_days=_int(own.get("parent_min_age_days")) if scored else None,
        same_bench_children=children,
        child_censored=child_censored,
    )


def load_scenario_facts(session: Session, api10s: Iterable[str]) -> dict[str, ScenarioFacts]:
    """Current synced facts for the given wells, keyed by api10. Wells that
    are absent from ``wells`` or from the scenario view are left out."""
    wanted = sorted({str(a) for a in api10s})
    out: dict[str, ScenarioFacts] = {}
    for i in range(0, len(wanted), _CHUNK):
        rows = session.execute(
            select(
                Well.api10,
                Well.scenario_class,
                Well.scenario_bench,
                Well.parent_benches_below,
                Well.parent_benches_above,
                Well.child_censored,
                Well.scenario_bench_context,
            ).where(Well.api10.in_(wanted[i : i + _CHUNK]))
        ).all()
        for r in rows:
            facts = facts_from_columns(
                scenario_class=r.scenario_class,
                scenario_bench=r.scenario_bench,
                parent_benches_below=r.parent_benches_below,
                parent_benches_above=r.parent_benches_above,
                child_censored=r.child_censored,
                bench_context=r.scenario_bench_context,
            )
            if facts is not None:
                out[str(r.api10)] = facts
    return out

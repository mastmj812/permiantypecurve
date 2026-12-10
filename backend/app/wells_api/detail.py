"""Per-well detail + filter facets.

GET  /api/wells/{api10}                 → full attributes + geometry as GeoJSON
GET  /api/wells/filters/operators?q=    → type-ahead for the operator multi-select
GET  /api/wells/filters/facets          → formation + status counts for the left rail
GET  /api/wells/wellsticks?api10s=...   → GeoJSON FeatureCollection for the review-tab map
POST /api/wells/context                 → unfiltered neighbors of a staged set (gun-barrel)
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import ColumnElement, func, select
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from app.db.models import Well, WellStatus
from app.db.session import get_session
from app.wells_api.filters import (
    SCENARIO_CLASS_VALUES,
    SCENARIO_NO_DATA,
    FilterSpec,
    parse_filter_query,
)

router = APIRouter(prefix="/wells", tags=["wells"])


class WellDetail(BaseModel):
    api10: str
    operator: str | None
    formation: str | None
    formation_blueox: str | None = None
    basin_blueox: str | None = None
    first_prod_date: date | None
    vintage_year: int | None
    lateral_ft: float | None
    proppant_lbs: float | None
    fluid_bbl: float | None
    tvd_ft: float | None
    county: str | None
    basin: str | None
    status: WellStatus
    sh_lat: float | None
    sh_lon: float | None
    bh_lat: float | None
    bh_lon: float | None
    # Water-stream provenance (wells.water_source / wells.wor_cv, synced
    # from curated.water_data_quality). 'calculated' = vendor formula
    # (static WOR x oil), not measurement. FLAG ONLY.
    water_source: str | None = None
    wor_cv: float | None = None
    last_synced_at: datetime | None


class WellDetailLite(BaseModel):
    """Lightweight bundle for the gun-barrel inspect modal AND for
    synthesizing stub Review-table rows for short-history wells that
    don't yet have a forecast (pending cohort transfer).

    Originally just the fields the gun-barrel renderer + tooltip
    needed (sh/bh coords, TVD, lateral_ft, formation, first_prod_date).
    Extended with vintage_year / county / novi_oil_eur so the Review
    table can render unfit wells with the same column set as fit
    wells — additive change, existing callers ignore the new keys.
    """

    api10: str
    name: str | None
    formation: str | None
    formation_blueox: str | None = None
    basin_blueox: str | None = None
    operator: str | None
    lateral_ft: float | None
    # Total proppant (lbs) — lets stub Review rows carry the same PPF
    # column as forecast-joined rows.
    proppant_lbs: float | None = None
    tvd_ft: float | None
    # Depth for the gun-barrel. lat_tvd_p50_ft = median survey TVD along
    # the lateral (the depth the warehouse tag rule judges on); tvd_ft is
    # the vendor header. depth_basis says how far to trust the plotted
    # depth: survey / header / header_round100 / planned (see depth_basis()).
    lat_tvd_p50_ft: float | None = None
    depth_basis: str | None = None
    directional_survey_is_planned: bool | None = None
    formation_blueox_source: str | None = None
    sh_lat: float | None
    sh_lon: float | None
    bh_lat: float | None
    bh_lon: float | None
    first_prod_date: date | None
    vintage_year: int | None = None
    county: str | None = None
    novi_oil_eur: float | None = None
    # Water-provenance flag — lets the Review tab's synthesized stub
    # rows (short-history wells with no forecast yet) badge the water
    # stream with the same field the forecast join carries.
    water_source: str | None = None
    # Development scenario at first production (wells.scenario_*, synced
    # from engineering_db curated.dev_scenario). The gun-barrel tooltip
    # and parent-context rings read these. dTVD = neighbor minus subject
    # (ft; negative = shallower). Class is parent-side (not censored).
    scenario_class: str | None = None
    scenario_bench: str | None = None
    parent_benches_below: list[str] | None = None
    parent_benches_above: list[str] | None = None
    nearest_parent_below_dtvd_ft: float | None = None
    nearest_parent_above_dtvd_ft: float | None = None
    nearest_parent_offset_ft: float | None = None
    youngest_parent_age_days: int | None = None
    oldest_parent_age_days: int | None = None
    shielded_below: bool | None = None
    shielded_above: bool | None = None
    has_same_bench_parent: bool | None = None


@router.get("/wellsticks")
def wellsticks_geojson(
    api10s: str = Query(..., description="CSV of api10s to fetch wellsticks for"),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Return wellstick LineStrings as a GeoJSON FeatureCollection.

    Used by the Review-tab map to show only the wells currently being
    reviewed, colored by EUR/ft (the join happens client-side against
    the forecasts list the page already has in state). Skips wells
    whose wellstick is null (surveys not yet synced) — they just don't
    appear on the map; their row still shows in the table.

    The api10s list is bounded by the same 500-well cap as the
    forecast workflow, so we don't worry about query-string overflow.
    """
    ids = [a.strip() for a in api10s.split(",") if a.strip()]
    if not ids:
        return {"type": "FeatureCollection", "features": []}
    rows = session.execute(
        select(
            Well.api10,
            Well.formation,
            Well.formation_blueox,
            Well.basin_blueox,
            Well.operator,
            func.ST_AsGeoJSON(Well.wellstick).label("geom"),
        ).where(Well.api10.in_(ids), Well.wellstick.is_not(None))
    ).all()
    features = [
        {
            "type": "Feature",
            "geometry": json.loads(r.geom),
            "properties": {
                "api10": r.api10,
                "formation": r.formation,
                "formation_blueox": r.formation_blueox,
                "basin_blueox": r.basin_blueox,
                "operator": r.operator,
            },
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features}


def depth_basis(
    tvd_ft: float | None, lat_tvd_p50_ft: float | None, planned: bool | None
) -> str | None:
    """How far to trust a well's plotted depth (gun-barrel markers).

    Mirrors the warehouse tag rule's evidence rule
    (engineering_db box.tag_scoreboard.evidence_depth): a planned survey is
    a pre-drill plan whatever depth it carries; a survey median is a
    measured landing; a header TVD on an exact multiple of 100 ft is
    usually a permit depth. None = no depth at all.
    """
    if tvd_ft is None and lat_tvd_p50_ft is None:
        return None
    if planned:
        return "planned"
    if lat_tvd_p50_ft is not None:
        return "survey"
    return "header_round100" if float(tvd_ft) % 100 == 0 else "header"  # type: ignore[arg-type]


# Column list + row mapping shared by /details and /context so the two
# WellDetailLite producers can't drift.
_LITE_COLUMNS = (
    Well.api10,
    Well.name,
    Well.formation,
    Well.formation_blueox,
    Well.basin_blueox,
    Well.operator,
    Well.lateral_ft,
    Well.proppant_lbs,
    Well.tvd_ft,
    Well.lat_tvd_p50_ft,
    Well.directional_survey_is_planned,
    Well.formation_blueox_source,
    func.ST_Y(Well.sh_geom).label("sh_lat"),
    func.ST_X(Well.sh_geom).label("sh_lon"),
    func.ST_Y(Well.bh_geom).label("bh_lat"),
    func.ST_X(Well.bh_geom).label("bh_lon"),
    Well.first_prod_date,
    Well.vintage_year,
    Well.county,
    Well.novi_oil_eur,
    Well.water_source,
    Well.scenario_class,
    Well.scenario_bench,
    Well.parent_benches_below,
    Well.parent_benches_above,
    Well.nearest_parent_below_dtvd_ft,
    Well.nearest_parent_above_dtvd_ft,
    Well.nearest_parent_offset_ft,
    Well.youngest_parent_age_days,
    Well.oldest_parent_age_days,
    Well.shielded_below,
    Well.shielded_above,
    Well.has_same_bench_parent,
)


def _row_to_lite(r: Any) -> WellDetailLite:
    return WellDetailLite(
        api10=r.api10,
        name=r.name,
        formation=r.formation,
        formation_blueox=r.formation_blueox,
        basin_blueox=r.basin_blueox,
        operator=r.operator,
        lateral_ft=float(r.lateral_ft) if r.lateral_ft is not None else None,
        proppant_lbs=float(r.proppant_lbs) if r.proppant_lbs is not None else None,
        tvd_ft=float(r.tvd_ft) if r.tvd_ft is not None else None,
        lat_tvd_p50_ft=float(r.lat_tvd_p50_ft) if r.lat_tvd_p50_ft is not None else None,
        depth_basis=depth_basis(r.tvd_ft, r.lat_tvd_p50_ft, r.directional_survey_is_planned),
        directional_survey_is_planned=r.directional_survey_is_planned,
        formation_blueox_source=r.formation_blueox_source,
        sh_lat=r.sh_lat,
        sh_lon=r.sh_lon,
        bh_lat=r.bh_lat,
        bh_lon=r.bh_lon,
        first_prod_date=r.first_prod_date,
        vintage_year=int(r.vintage_year) if r.vintage_year is not None else None,
        county=r.county,
        novi_oil_eur=(float(r.novi_oil_eur) if r.novi_oil_eur is not None else None),
        water_source=r.water_source,
        scenario_class=r.scenario_class,
        scenario_bench=r.scenario_bench,
        parent_benches_below=r.parent_benches_below,
        parent_benches_above=r.parent_benches_above,
        nearest_parent_below_dtvd_ft=r.nearest_parent_below_dtvd_ft,
        nearest_parent_above_dtvd_ft=r.nearest_parent_above_dtvd_ft,
        nearest_parent_offset_ft=r.nearest_parent_offset_ft,
        youngest_parent_age_days=r.youngest_parent_age_days,
        oldest_parent_age_days=r.oldest_parent_age_days,
        shielded_below=r.shielded_below,
        shielded_above=r.shielded_above,
        has_same_bench_parent=r.has_same_bench_parent,
    )


@router.get("/details", response_model=list[WellDetailLite])
def well_details(
    api10s: str = Query(..., description="CSV of api10s to fetch detail bundles for"),
    session: Session = Depends(get_session),
) -> list[WellDetailLite]:
    """Batched well-detail bundle for the gun-barrel inspect modal.

    Single query against the wells table; reuses the same ST_X/ST_Y
    lat/lon extraction pattern the single-well endpoint uses below.
    Registered before ``/{api10}`` so FastAPI matches the literal path
    instead of treating "details" as an api10 value.
    """
    ids = [a.strip() for a in api10s.split(",") if a.strip()]
    if not ids:
        return []
    rows = session.execute(select(*_LITE_COLUMNS).where(Well.api10.in_(ids))).all()
    return [_row_to_lite(r) for r in rows]


class WaterSourceCompositionRequest(BaseModel):
    """Cohort membership whose water-provenance mix we want counted.

    Bounded by the same 500-well cap as the forecast workflow plus
    headroom for over-cap saved curves; POST (not GET) because 500
    api10s overflow a comfortable query string.
    """

    api10s: list[str] = Field(min_length=0, max_length=1000)


class WaterSourceComposition(BaseModel):
    """Water-provenance counts over a cohort — "how much of the water
    fit rests on calculated data". Keys mirror wells.water_source with
    ``no_data`` for NULL / api10s not in the wells table. FLAG ONLY —
    display, never a membership rule."""

    measured: int = 0
    calculated: int = 0
    indeterminate: int = 0
    insufficient: int = 0
    no_data: int = 0
    total: int = 0


@router.post("/water-sources", response_model=WaterSourceComposition)
def water_source_composition(
    req: WaterSourceCompositionRequest, session: Session = Depends(get_session)
) -> WaterSourceComposition:
    """Count water-provenance classes over a set of api10s.

    Used by the Type Curve page (header chip when the water stream is
    up) and the TC workspace QC section, so the engineer sees at a
    glance how much of a cohort's water fit rests on vendor-calculated
    data. api10s missing from the wells table count as no_data — the
    totals always reconcile with the membership size.
    """
    # De-dupe so a repeated api10 can't double-count; total = distinct
    # membership so the chip's parts always sum to it.
    unique_ids = list(dict.fromkeys(req.api10s))
    counts = WaterSourceComposition(total=len(unique_ids))
    if not unique_ids:
        return counts
    rows = session.execute(
        select(Well.water_source, func.count())
        .where(Well.api10.in_(unique_ids))
        .group_by(Well.water_source)
    ).all()
    known_fields = {"measured", "calculated", "indeterminate", "insufficient"}
    seen = 0
    for source, n in rows:
        seen += int(n)
        if source in known_fields:
            setattr(counts, source, int(n))
        else:
            # NULL water_source, or a future class the app doesn't know
            # yet — both read as "no usable provenance signal".
            counts.no_data += int(n)
    # api10s not present in the wells table at all.
    counts.no_data += len(unique_ids) - seen
    return counts


class ContextWellsRequest(BaseModel):
    """Context query for the gun-barrel's greyed wells.

    Two modes:
      * ``polygon`` set → the DRAW FOOTPRINT: unfiltered wells whose
        stick intersects the polygon the engineer drew (a strike-through
        lasso defines exactly the section being inspected — no bleeding
        into the next lease). Preferred; ``radius_ft`` is ignored.
      * no polygon → fallback: wells within ``radius_ft`` of the staged
        sticks (click-built inspections with no draw to anchor on).
    """

    api10s: list[str] = Field(min_length=1, max_length=600)
    polygon: dict[str, Any] | None = None
    radius_ft: float = Field(default=3000, gt=0, le=15_000)
    limit: int = Field(default=300, ge=1, le=500)

    @field_validator("polygon")
    @classmethod
    def _vertex_cap(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        # Same defensive cap as the selection endpoints.
        if v is not None:
            coords = v.get("coordinates") or []
            n = sum(len(ring) for ring in coords if isinstance(ring, list))
            if n > 2000:
                raise ValueError(f"polygon has {n} vertices; max 2000")
        return v


# Rough ft-per-degree at Permian latitude (~32°N): latitude is ~364,000
# ft/deg everywhere; longitude shrinks by cos(lat). We convert the ft
# radius with the SMALLER (longitude) scale so the degree radius always
# covers the requested feet in every direction — slight N-S overshoot is
# fine for a display-only context query. Same inline trick as
# GunBarrel.tsx / the retired synthetic client.
_FT_PER_DEG_LAT = 364_000.0
_FT_PER_DEG_LON_PERMIAN = _FT_PER_DEG_LAT * math.cos(math.radians(32.0))


@router.post("/context", response_model=list[WellDetailLite])
def context_wells(
    req: ContextWellsRequest, session: Session = Depends(get_session)
) -> list[WellDetailLite]:
    """Unfiltered wells for gun-barrel context — greyed, display-only.

    Draw-footprint mode (polygon set): everything whose stick intersects
    the polygon the engineer drew, so a strike-through selection shows
    exactly the wells of that section — any formation, any status, no
    FilterSpec — and nothing from the next lease over. Radius mode is
    the fallback for click-built inspections with no draw. Context
    wells never stage, never persist, never enter provenance.
    """
    candidate = func.coalesce(Well.wellstick, Well.sh_geom)
    anchor = (
        select(func.ST_Collect(func.coalesce(Well.wellstick, Well.sh_geom)).label("g"))
        .where(Well.api10.in_(req.api10s))
        .scalar_subquery()
    )
    if req.polygon is not None:
        # Same GeoJSON→geometry construction as wells_api/selection.py.
        draw = sql_text("ST_SetSRID(ST_GeomFromGeoJSON(:ctx_poly), 4326)").bindparams(
            ctx_poly=json.dumps(req.polygon)
        )
        spatial = func.ST_Intersects(candidate, draw)
    else:
        spatial = func.ST_DWithin(candidate, anchor, req.radius_ft / _FT_PER_DEG_LON_PERMIAN)
    rows = session.execute(
        select(*_LITE_COLUMNS)
        .where(Well.api10.not_in(req.api10s), spatial)
        .order_by(func.ST_Distance(candidate, anchor))
        .limit(req.limit)
    ).all()
    return [_row_to_lite(r) for r in rows]


@router.get("/{api10}", response_model=WellDetail)
def well_detail(api10: str, session: Session = Depends(get_session)) -> WellDetail:
    # Pull lat/lon via ST_X / ST_Y so we don't ship full WKB to the client.
    row = session.execute(
        select(
            Well.api10,
            Well.operator,
            Well.formation,
            Well.formation_blueox,
            Well.basin_blueox,
            Well.first_prod_date,
            Well.vintage_year,
            Well.lateral_ft,
            Well.proppant_lbs,
            Well.fluid_bbl,
            Well.tvd_ft,
            Well.county,
            Well.basin,
            Well.status,
            func.ST_Y(Well.sh_geom).label("sh_lat"),
            func.ST_X(Well.sh_geom).label("sh_lon"),
            func.ST_Y(Well.bh_geom).label("bh_lat"),
            func.ST_X(Well.bh_geom).label("bh_lon"),
            Well.water_source,
            Well.wor_cv,
            Well.last_synced_at,
        ).where(Well.api10 == api10)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"well {api10} not found")

    return WellDetail(
        api10=row.api10,
        operator=row.operator,
        formation=row.formation,
        formation_blueox=row.formation_blueox,
        basin_blueox=row.basin_blueox,
        first_prod_date=row.first_prod_date,
        vintage_year=row.vintage_year,
        lateral_ft=row.lateral_ft,
        proppant_lbs=row.proppant_lbs,
        fluid_bbl=row.fluid_bbl,
        tvd_ft=row.tvd_ft,
        county=row.county,
        basin=row.basin,
        status=row.status,
        sh_lat=row.sh_lat,
        sh_lon=row.sh_lon,
        bh_lat=row.bh_lat,
        bh_lon=row.bh_lon,
        water_source=row.water_source,
        wor_cv=float(row.wor_cv) if row.wor_cv is not None else None,
        last_synced_at=row.last_synced_at,
    )


# ---------------- filter facets ----------------


class OperatorMatch(BaseModel):
    operator: str
    count: int


@router.get("/filters/operators", response_model=list[OperatorMatch])
def operator_typeahead(
    q: str = Query(default="", description="case-insensitive substring"),
    limit: int = Query(default=25, ge=1, le=100),
    session: Session = Depends(get_session),
) -> list[OperatorMatch]:
    stmt = (
        select(Well.operator, func.count().label("n"))
        .where(Well.operator.isnot(None))
        .group_by(Well.operator)
        .order_by(func.count().desc(), Well.operator.asc())
        .limit(limit)
    )
    if q:
        # ILIKE with leading-wildcard isn't index-friendly, but at single-
        # user scale (≤ a few hundred unique operators in the Permian) this
        # is fine. Drop in pg_trgm + gin later if needed.
        stmt = stmt.where(Well.operator.ilike(f"%{q}%"))
    rows = session.execute(stmt).all()
    return [OperatorMatch(operator=r.operator, count=r.n) for r in rows]


class FacetCount(BaseModel):
    value: str
    count: int


class FilterFacets(BaseModel):
    formations: list[FacetCount]
    statuses: list[FacetCount]
    counties: list[FacetCount]
    # Development scenario (curated.dev_scenario). scenario_classes covers
    # the five classes + 'no_data' (NULL), count computed with the class
    # selection itself excluded; scenario_benches is the TVD-corrected
    # bench universe -- also the parent-bench picker's vocabulary.
    scenario_classes: list[FacetCount] = []
    scenario_benches: list[FacetCount] = []
    lateral_ft_min: float | None
    lateral_ft_max: float | None
    first_prod_year_min: int | None
    first_prod_year_max: int | None


def _facet_clauses_excluding(spec: FilterSpec, *, exclude_attr: str) -> list[ColumnElement[bool]]:
    """Build the WHERE clauses for one facet's count.

    Standard faceted-search pattern: each facet's counts are computed
    with every filter applied EXCEPT the user's selection on that facet
    itself. Otherwise, selecting "WOLFCAMP A" would zero out every other
    formation's count and the user couldn't see "if I switch to
    WOLFCAMP B, how many wells would match?" anymore.

    Setting a tuple-valued FilterSpec field to `()` drops it from the
    WHERE chain because `to_sqlalchemy_clauses()` guards each clause on
    truthiness. That works for statuses too — replacing with `()` here
    is a deliberate override of the PDP default.
    """
    cleared: dict[str, Any] = {exclude_attr: ()}
    return replace(spec, **cleared).to_sqlalchemy_clauses()


@router.get("/filters/facets", response_model=FilterFacets)
def filter_facets(
    spec: FilterSpec = Depends(parse_filter_query),
    session: Session = Depends(get_session),
) -> FilterFacets:
    """Return counts for each facet under the current filter state.

    For the formations / statuses / counties facets, the count is computed
    with the user's selection on THAT facet excluded — so each row reads
    as "would-match if you toggled this on". Universe coverage is ensured
    by joining the per-facet counts against the global distinct-values
    set; formations that exist in the DB but match zero wells under the
    current filters appear with count=0 (the frontend renders those
    faded).

    lateral_ft / first_prod_year extremes stay global so the slider
    bounds don't jitter as the user filters.
    """
    # --- universe of values (independent of filters) ---
    # Facet universe + counts use the standardized formation_blueox codes
    # (the filter dimension; raw `formation` is retained elsewhere for display).
    all_formations: list[str] = [
        v
        for (v,) in session.execute(
            select(Well.formation_blueox).where(Well.formation_blueox.isnot(None)).distinct()
        ).all()
    ]
    all_counties: list[str] = [
        v
        for (v,) in session.execute(
            select(Well.county).where(Well.county.isnot(None)).distinct()
        ).all()
    ]
    all_statuses: list[Any] = [v for (v,) in session.execute(select(Well.status).distinct()).all()]

    def _counts_under(clauses: list[ColumnElement[bool]], col: Any) -> dict[Any, int]:
        stmt = select(col, func.count()).group_by(col)
        for c in clauses:
            stmt = stmt.where(c)
        return {r[0]: int(r[1]) for r in session.execute(stmt).all() if r[0] is not None}

    formations_count = _counts_under(
        _facet_clauses_excluding(spec, exclude_attr="formations"), Well.formation_blueox
    )
    statuses_count = _counts_under(
        _facet_clauses_excluding(spec, exclude_attr="statuses"), Well.status
    )
    counties_count = _counts_under(
        _facet_clauses_excluding(spec, exclude_attr="counties"), Well.county
    )
    # scenario_class: count NULLs too (they are the 'no_data' option).
    sc_stmt = select(Well.scenario_class, func.count()).group_by(Well.scenario_class)
    for c in _facet_clauses_excluding(spec, exclude_attr="scenario_classes"):
        sc_stmt = sc_stmt.where(c)
    sc_count = {r[0]: int(r[1]) for r in session.execute(sc_stmt).all()}
    scenario_classes_out = [
        FacetCount(value=v, count=sc_count.get(v, 0)) for v in SCENARIO_CLASS_VALUES
    ] + [FacetCount(value=SCENARIO_NO_DATA, count=sc_count.get(None, 0))]
    all_scenario_benches: list[str] = [
        v
        for (v,) in session.execute(
            select(Well.scenario_bench).where(Well.scenario_bench.isnot(None)).distinct()
        ).all()
    ]
    sb_count = _counts_under(
        _facet_clauses_excluding(spec, exclude_attr="scenario_benches"), Well.scenario_bench
    )
    scenario_benches_out = sorted(
        (FacetCount(value=v, count=sb_count.get(v, 0)) for v in all_scenario_benches),
        key=lambda f: (-f.count, f.value),
    )

    formations_out = sorted(
        (FacetCount(value=v, count=formations_count.get(v, 0)) for v in all_formations),
        key=lambda f: (-f.count, f.value),
    )
    counties_out = sorted(
        (FacetCount(value=v, count=counties_count.get(v, 0)) for v in all_counties),
        key=lambda f: (-f.count, f.value),
    )
    statuses_out = [
        FacetCount(
            value=s.value if hasattr(s, "value") else str(s),
            count=statuses_count.get(s, 0),
        )
        for s in all_statuses
        if s is not None
    ]

    extremes = session.execute(
        select(
            func.min(Well.lateral_ft),
            func.max(Well.lateral_ft),
            func.min(Well.vintage_year),
            func.max(Well.vintage_year),
        )
    ).first()

    return FilterFacets(
        formations=formations_out,
        statuses=statuses_out,
        counties=counties_out,
        scenario_classes=scenario_classes_out,
        scenario_benches=scenario_benches_out,
        lateral_ft_min=float(extremes[0]) if extremes and extremes[0] is not None else None,
        lateral_ft_max=float(extremes[1]) if extremes and extremes[1] is not None else None,
        first_prod_year_min=int(extremes[2]) if extremes and extremes[2] is not None else None,
        first_prod_year_max=int(extremes[3]) if extremes and extremes[3] is not None else None,
    )

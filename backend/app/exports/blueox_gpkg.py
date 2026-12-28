"""Blue Ox engineering drop v2 — ``<Deal>_eng.gpkg`` (one SQLite GeoPackage).

Pure module, like :mod:`app.exports.blueox`: no DB, no HTTP, no clock.
It takes the SAME :class:`~app.exports.blueox.BlueOxExportData` the v1
workbook is built from, plus a :class:`GpkgContext` carrying the three
things v2 keys on that the workbook never did, and returns the file's
bytes.

Contract: Blue Ox ``engineering_drop_contract.md`` §5 (schema 2.0.0,
agreed with S. Murray 2026-12-05). Table and column names mirror the
receiving validator (``eng_drop_v2.py``) exactly — a rename here is a
contract change, not a refactor.

What v2 changes against the workbook:

* ``curve_id`` (= our zone name) has no 26-character cap and is
  decoupled from the canonical ``(basin, bench)``; the caller states
  that pair per zone (:class:`ZoneKey`).
* ``locations`` holds ONLY planned PUD / UPSIDE sticks, each keyed to
  Land's ``unit_id`` (``U-…``) and a ``plan_id`` (alternative plans of
  one unit); the caller maps each ``dsu_id`` to them (:class:`UnitKey`).
* Existing producers carried for gunbarrel context move out of the
  inventory into ``context_wells`` — display only, never valued.
* Month indices are 1-based everywhere.
* A U-turn stick's geometry is a two-part MultiLineString (leg A, leg
  B); a single-leg stick is a LineString heel -> toe.

Conventions that do NOT change: percentile columns stay ASCENDING (the
caller has already flipped SPE -> Blue Ox via ``LEVEL_TO_SPE_KEY``),
``ngl_bbl`` is all-zero, volumes are gross wellhead for one well at the
zone's normalization basis, and the gunbarrel frame carries
``plus_offset_bearing_deg`` (sign rule v2).

The PDP forecast tables are created EMPTY: valued PDP rides a later
step. An empty catalog means "no PDP well is valued by this drop".

No GDAL / geopandas: the GeoPackage is written with ``sqlite3`` and
shapely's WKB, following OGC GeoPackage 1.2 (application id ``GPKG``,
the three mandatory ``gpkg_*`` tables, standard geometry blobs with an
XY envelope).
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import struct
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import shapely
from shapely.geometry import LineString, MultiLineString
from shapely.geometry.base import BaseGeometry

from app.exports.blueox import (
    BLUEOX_LEVEL_ORDER,
    DI_CONVENTION,
    GAS_BASIS,
    NGL_BASIS,
    NOVI_ALIGNMENT,
    NOVI_RATE_TO_VOLUME_DAYS,
    PERCENTILE_ORIENTATION,
    QI_BASIS,
    BlueOxContractError,
    BlueOxExportData,
    InventoryRow,
    ZoneData,
    _api_col_index,
    _header_index,
    _lateral_col_index,
    _num,
    _validate,
)

SCHEMA_VERSION = "2.0.0"
VALID_BASINS: frozenset[str] = frozenset({"delaware", "midland"})
DEFAULT_PLAN_ID = "default"
SRS_ID = 4326
_API10_RE = re.compile(r"^\d{10}$")
_GPKG_APPLICATION_ID = 0x47504B47  # "GPKG"
_GPKG_USER_VERSION = 10200  # GeoPackage 1.2
_PCT_COLS: tuple[str, ...] = ("p10", "p25", "p75", "p90")
# Manifest tokens that would make the receiver refuse the drop: deal
# drops carry deal type curves only (contract §5.2 `source_system`).
_REFUSED_SOURCES: tuple[str, ...] = ("intel_forecast", "basin_curve")


@dataclass(frozen=True)
class ZoneKey:
    """Canonical ``(basin, bench)`` of one zone's curve — the bench is a
    ``formation_blueox`` code present in Blue Ox's nomenclature for that
    basin. Drives D&C capex and the gunbarrel spine on the receiving
    side; the zone name itself stays free text."""

    basin: str
    bench: str


@dataclass(frozen=True)
class UnitKey:
    """Where one of our DSUs (``InventoryRow.dsu_id``) sits in Land's
    package: the canonical ``unit_id`` (``U-…``), the plan within that
    unit, and the unit's basin."""

    unit_id: str
    basin: str
    plan_id: str = DEFAULT_PLAN_ID


@dataclass(frozen=True)
class ContextWellMeta:
    """Warehouse header facts for an existing producer shown as context.
    All optional — the row is written either way."""

    well_name: str | None = None
    operator: str | None = None
    first_prod_date: str | None = None  # "YYYY-MM-DD"
    surface_lon: float | None = None
    surface_lat: float | None = None


@dataclass(frozen=True)
class GpkgContext:
    """The v2-only keys, stated by the caller — nothing here is inferred
    from a zone name or a scenario name."""

    zone_keys: Mapping[str, ZoneKey]  # zone_name -> (basin, bench)
    unit_keys: Mapping[str, UnitKey]  # dsu_id -> Land unit + plan
    context_wells: Mapping[str, ContextWellMeta] = field(default_factory=dict)  # api10 ->


# Valued-PDP statuses this writer emits. `duc` is the odd one: a drilled,
# uncompleted well has no decline to forecast, so its row carries a
# `curve_id` from this drop's curve catalog (the engineer's assignment),
# both lateral lengths and no monthly volumes — the receiver scales the
# curve and prices completion capex at its own TIL.
DUC_STATUS = "duc"
PDP_STATUSES: frozenset[str] = frozenset({"producing", "shut_in", "pdnp", "inactive", DUC_STATUS})
PDP_VOLUME_SOURCES: frozenset[str] = frozenset({"seller_daily", "public_monthly", "mixed"})
_YM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@dataclass(frozen=True)
class PdpForecastWell:
    """One valued existing producer: a catalog row + its forecast-only
    monthly volumes (gross 8/8ths wellhead, month 1 =
    ``forecast_start_month``; never historical actuals).
    ``water_bbl`` None = water not forecast. Header and stick fields are
    optional display facts.

    A ``duc`` row is curve-keyed instead: ``curve_id`` (a zone of this
    drop, same basin), both laterals > 0, optional ``til_month``, and
    EMPTY volume lists."""

    api10: str
    well_name: str
    operator: str
    basin: str
    bench: str
    forecast_start_month: str  # "YYYY-MM"
    oil_bbl: Sequence[float]
    gas_mcf: Sequence[float]
    water_bbl: Sequence[float] | None
    status: str
    data_through_month: str | None
    volume_source: str
    downtime_applied: bool
    unit_id: str | None = None
    county: str | None = None
    state: str | None = None
    landing_tvd_ft: float | None = None
    producing_lateral_ft: float | None = None
    drilled_lateral_ft: float | None = None
    gunbarrel_offset_ft: float | None = None
    gunbarrel_offset_b_ft: float | None = None
    lateral_azimuth_deg: float | None = None
    surface_lon: float | None = None
    surface_lat: float | None = None
    heel_lon: float | None = None
    heel_lat: float | None = None
    toe_lon: float | None = None
    toe_lat: float | None = None
    wellstick_wkt: str | None = None
    curve_id: str | None = None  # duc rows only
    til_month: str | None = None  # duc rows only, "YYYY-MM"


@dataclass(frozen=True)
class PdpBlock:
    """The drop's valued PDP forecasts + the manifest lines that declare
    their basis (method, uptime, review status). Empty = the two PDP
    tables are written with no rows, which the receiver reads as "no
    Engineering PDP forecast"."""

    wells: Sequence[PdpForecastWell] = ()
    manifest: Sequence[tuple[str, str]] = ()


def _validate_duc(w: PdpForecastWell, zones: Mapping[str, ZoneKey], where: str) -> list[str]:
    errors: list[str] = []
    key = zones.get(w.curve_id or "")
    if key is None:
        errors.append(f"{where}: DUC curve {w.curve_id!r} is not a zone of this drop")
    elif key.basin != w.basin:
        errors.append(f"{where}: DUC basin {w.basin!r} differs from curve {w.curve_id!r}")
    for name, v in (
        ("producing_lateral_ft", w.producing_lateral_ft),
        ("drilled_lateral_ft", w.drilled_lateral_ft),
    ):
        if v is None or not math.isfinite(float(v)) or float(v) <= 0:
            errors.append(f"{where}: DUC needs {name} > 0")
    if w.oil_bbl or w.gas_mcf or w.water_bbl:
        errors.append(f"{where}: a DUC row carries no monthly volumes (the curve stands in)")
    if w.til_month is not None and not _YM_RE.match(w.til_month):
        errors.append(f"{where}: til_month must be YYYY-MM")
    return errors


def _validate_pdp(pdp: PdpBlock, zones: Mapping[str, ZoneKey]) -> None:
    errors: list[str] = []
    seen: set[str] = set()
    for w in pdp.wells:
        where = f"pdp forecast {w.api10!r}"
        if not _API10_RE.match(w.api10):
            errors.append(f"{where}: api10 must be 10 digits")
            continue
        if w.api10 in seen:
            errors.append(f"{where}: listed twice")
        seen.add(w.api10)
        if not w.well_name.strip() or not w.operator.strip() or not w.bench.strip():
            errors.append(f"{where}: well_name, operator and bench are required")
        if w.basin not in VALID_BASINS:
            errors.append(f"{where}: basin {w.basin!r} must be one of {sorted(VALID_BASINS)}")
        if w.status not in PDP_STATUSES:
            errors.append(f"{where}: status {w.status!r} must be one of {sorted(PDP_STATUSES)}")
        if w.volume_source not in PDP_VOLUME_SOURCES:
            errors.append(f"{where}: volume_source {w.volume_source!r} is not a contract value")
        if not _YM_RE.match(w.forecast_start_month):
            errors.append(f"{where}: forecast_start_month must be YYYY-MM")
        if w.data_through_month is not None and not _YM_RE.match(w.data_through_month):
            errors.append(f"{where}: data_through_month must be YYYY-MM")
        if w.status == DUC_STATUS:
            errors.extend(_validate_duc(w, zones, where))
            continue
        if w.curve_id is not None or w.til_month is not None:
            errors.append(f"{where}: curve_id / til_month belong to DUC rows only")
        n = len(w.oil_bbl)
        if n < 1 or len(w.gas_mcf) != n or (w.water_bbl is not None and len(w.water_bbl) != n):
            errors.append(f"{where}: oil, gas and water need the same number of months (>= 1)")
            continue
        vols = [*w.oil_bbl, *w.gas_mcf, *(w.water_bbl or ())]
        if any(v is None or not math.isfinite(float(v)) or float(v) < 0 for v in vols):
            errors.append(f"{where}: monthly volumes must be finite and >= 0")
    if errors:
        raise BlueOxContractError("; ".join(errors))


def _pdp_rows(pdp: PdpBlock) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    catalog: list[tuple[Any, ...]] = []
    monthly: list[tuple[Any, ...]] = []
    for w in sorted(pdp.wells, key=lambda x: x.api10):
        oil = [float(v) for v in w.oil_bbl]
        gas = [float(v) for v in w.gas_mcf]
        water = [float(v) for v in w.water_bbl] if w.water_bbl is not None else None
        catalog.append(
            (
                w.api10,
                w.well_name,
                w.operator,
                w.basin,
                w.bench,
                w.forecast_start_month,
                # remaining EUR = the months written, so the receiver's tie is exact
                math.fsum(oil),
                math.fsum(gas),
                w.status,
                w.data_through_month,
                w.volume_source,
                int(w.downtime_applied),
                w.curve_id,  # DUC rows only
                w.til_month,  # DUC rows only
                w.unit_id,
                w.county,
                w.state,
                _f(w.landing_tvd_ft),
                _f(w.producing_lateral_ft),
                _f(w.drilled_lateral_ft),
                _f(w.gunbarrel_offset_ft),
                _f(w.gunbarrel_offset_b_ft),
                _f(w.lateral_azimuth_deg),
                _f(w.surface_lon),
                _f(w.surface_lat),
                _f(w.heel_lon),
                _f(w.heel_lat),
                _f(w.toe_lon),
                _f(w.toe_lat),
                w.wellstick_wkt,
            )
        )
        monthly.extend(
            # ngl_bbl is 0.0 on every row: Blue Ox derives NGL by its own yield
            (w.api10, i + 1, oil[i], gas[i], 0.0, water[i] if water is not None else None)
            for i in range(len(oil))
        )
    return catalog, monthly


def blueox_gpkg_filename(codename: str) -> str:
    return f"{codename}_eng.gpkg"


# ============================ validation ============================


def _context_rows(data: BlueOxExportData) -> list[tuple[str, InventoryRow]]:
    """(bench label, row) for every existing producer: the ``PDP`` rows
    of each zone's inventory (label = the row's bench, else the zone's
    canonical bench is resolved by the caller) plus the unzoned ones."""
    out: list[tuple[str, InventoryRow]] = []
    for z in data.zones:
        out.extend((z.zone_name, inv) for inv in z.inventory if inv.category == "PDP")
    out.extend((label, inv) for label, inv in data.pdp_context_rows)
    return out


def _validate_v2(data: BlueOxExportData, ctx: GpkgContext) -> None:
    errors: list[str] = []
    src = (data.source_system + " " + data.governing_export).lower()
    for token in _REFUSED_SOURCES:
        if token in src:
            errors.append(f"source names {token!r}: deal drops carry deal type curves only")
    zone_names = {z.zone_name for z in data.zones}
    for z in data.zones:
        key = ctx.zone_keys.get(z.zone_name)
        if key is None:
            errors.append(f"zone {z.zone_name!r} has no (basin, bench) key")
        elif key.basin not in VALID_BASINS or not key.bench.strip():
            errors.append(
                f"zone {z.zone_name!r}: basin {key.basin!r} must be one of "
                f"{sorted(VALID_BASINS)} and bench non-empty"
            )
    for dsu_id, unit in ctx.unit_keys.items():
        if not unit.unit_id.strip() or not unit.plan_id.strip() or unit.basin not in VALID_BASINS:
            errors.append(f"unit key for {dsu_id!r} is incomplete: {unit!r}")

    seen_names: set[tuple[str, str, str, str]] = set()
    for z in data.zones:
        key = ctx.zone_keys.get(z.zone_name)
        for inv in z.inventory:
            if inv.category == "PDP":
                continue
            where = f"zone {z.zone_name!r} location {inv.well_name!r}"
            if not inv.well_name or not inv.well_name.strip():
                errors.append(f"zone {z.zone_name!r}: a planned location has no well_name")
                continue
            uk = ctx.unit_keys.get(inv.dsu_id) if inv.dsu_id else None
            if uk is None:
                errors.append(f"{where}: dsu_id {inv.dsu_id!r} maps to no Land unit_id")
                continue
            if key is not None and key.basin in VALID_BASINS and uk.basin != key.basin:
                errors.append(
                    f"{where}: unit {uk.unit_id} is {uk.basin}, the zone's curve is {key.basin}"
                )
            name_key = (uk.unit_id, uk.plan_id, z.zone_name, inv.well_name)
            if name_key in seen_names:
                errors.append(f"{where}: duplicate well_name within unit / plan / curve")
            seen_names.add(name_key)

    seen_ctx: set[tuple[str, str]] = set()
    for label, inv in _context_rows(data):
        api = str(inv.well_name or "")
        if not _API10_RE.match(api):
            errors.append(f"context well {inv.well_name!r} ({label}): api10 must be 10 digits")
            continue
        uk = ctx.unit_keys.get(inv.dsu_id) if inv.dsu_id else None
        if uk is None:
            errors.append(f"context well {api}: dsu_id {inv.dsu_id!r} maps to no Land unit_id")
            continue
        if (api, uk.unit_id) in seen_ctx:
            errors.append(f"context well {api} appears twice in unit {uk.unit_id}")
        seen_ctx.add((api, uk.unit_id))

    seen_frames: dict[tuple[str, str], str] = {}
    for frame in data.dsu_meta:
        uk = ctx.unit_keys.get(frame.dsu_id)
        if uk is None:
            errors.append(f"dsu_meta {frame.dsu_id!r} maps to no Land unit_id")
            continue
        if frame.azimuth_deg is None or frame.origin_lon is None or frame.origin_lat is None:
            errors.append(f"dsu_meta {frame.dsu_id!r}: azimuth and origin are required")
        fk = (uk.unit_id, uk.plan_id)
        if fk in seen_frames:
            errors.append(
                f"dsu_meta {frame.dsu_id!r} and {seen_frames[fk]!r} share "
                f"({uk.unit_id}, {uk.plan_id}): give each plan of a unit its own plan_id"
            )
        seen_frames[fk] = frame.dsu_id
    if data.novi_comparison and {z.zone_name for z in data.novi_comparison} - zone_names:
        errors.append("novi_comparison names a zone that is not in the drop")
    if errors:
        raise BlueOxContractError("; ".join(errors))


# ============================ geometry ============================


def _stick(inv: InventoryRow) -> BaseGeometry | None:
    """Leg A heel -> toe as a LineString; a U-turn (leg B present) as a
    two-part MultiLineString. None when leg A has no coordinates."""
    a = (inv.heel_a_lon, inv.heel_a_lat, inv.toe_a_lon, inv.toe_a_lat)
    if any(v is None for v in a):
        return None
    leg_a = LineString([(float(a[0]), float(a[1])), (float(a[2]), float(a[3]))])  # type: ignore[arg-type]
    b = (inv.heel_b_lon, inv.heel_b_lat, inv.toe_b_lon, inv.toe_b_lat)
    if any(v is None for v in b):
        return leg_a
    leg_b = LineString([(float(b[0]), float(b[1])), (float(b[2]), float(b[3]))])  # type: ignore[arg-type]
    return MultiLineString([leg_a, leg_b])


def _gpkg_blob(geom: BaseGeometry | None) -> bytes | None:
    """Standard GeoPackage binary: ``GP`` magic, version 0, flags
    (little-endian, XY envelope), srs_id, envelope [minx, maxx, miny,
    maxy], then ISO WKB."""
    if geom is None or geom.is_empty:
        return None
    minx, miny, maxx, maxy = geom.bounds
    header = struct.pack("<2sBBi4d", b"GP", 0, 0b00000011, SRS_ID, minx, maxx, miny, maxy)
    return header + shapely.to_wkb(geom, byte_order=1, output_dimension=2)


# ============================ rows ============================


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


def _manifest_rows(data: BlueOxExportData) -> list[tuple[str, str]]:
    rows: list[tuple[str, Any]] = [
        ("schema_version", SCHEMA_VERSION),
        ("deal_codename", data.codename),
        ("export_date", data.export_date.isoformat()),
        ("source_system", data.source_system),
        ("governing_export", data.governing_export),
        ("percentile_orientation", PERCENTILE_ORIENTATION),
        ("gas_basis", GAS_BASIS),
        ("ngl_basis", NGL_BASIS),
        ("risking", data.risking),
        ("curve_months", data.curve_months),
        ("production_history_through", data.production_history_through),
        ("prepared_by", data.prepared_by),
    ]
    if data.history_exceptions:
        # the receiver splits this on commas into api10s — no trailing prose
        rows.append(("analog_history_exceptions", ",".join(data.history_exceptions)))
    rows.append(("curve_params_source", data.curve_params_source))
    if data.inventory_exclusions:
        rows.append(("inventory_benches_excluded", "; ".join(data.inventory_exclusions)))
    for z in data.zones:
        if z.scenario_scope:
            rows.append((f"zone_scenario_scope[{z.zone_name}]", "; ".join(z.scenario_scope)))
    for z in data.zones:
        if z.stream_wells:  # ledger §16: optional, only where wells were switched by hand
            rows.append((f"zone_stream_wells[{z.zone_name}]", z.stream_wells))
    rows.append(
        (
            "inventory_category_basis",
            "PUD = pdp_count_3mi >= 3; UPSIDE = pdp_count_3mi <= 2 or unscored; narvi user "
            "overrides win; existing producers are context_wells (display only, never valued)",
        )
    )
    if data.novi_comparison:
        tols = {z.lateral_tol for z in data.novi_comparison}
        tol: Any = tols.pop() if len(tols) == 1 else "per_zone_see_novi_comparison_meta"
        rows.extend(
            [
                ("novi_intel_vintage", data.novi_intel_vintage or ""),
                ("novi_selection_radius_m", data.novi_comparison[0].radius_m),
                ("novi_selection_lateral_tol", tol),
                ("novi_alignment", NOVI_ALIGNMENT),
                ("novi_rate_to_volume_days", NOVI_RATE_TO_VOLUME_DAYS),
            ]
        )
    return [(k, _text(v)) for k, v in rows]


def _text(v: Any) -> str:
    """Manifest values are text; a whole-number float prints without ``.0``
    (``1609``, as the v1 workbook's cell read)."""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _arps_json(z: ZoneData) -> str:
    order = {lv: i for i, lv in enumerate(BLUEOX_LEVEL_ORDER)}
    rows = sorted(
        z.curve_params,
        key=lambda r: (str(r.get("stream")), order.get(str(r.get("level")), 99)),
    )
    return json.dumps(
        [
            {
                "stream": r.get("stream"),
                "level": r.get("level"),
                "qi": r.get("qi"),
                "qi_units": r.get("qi_units"),
                "qi_basis": r.get("qi_basis", QI_BASIS),
                "b_factor": r.get("b_factor"),
                "di": r.get("di"),
                "di_convention": DI_CONVENTION,
                "dmin": r.get("dmin"),
                "risk_mult": r.get("risk_mult", 1.0),
                "notes": r.get("notes"),
            }
            for r in rows
        ]
    )


def _water_basis(z: ZoneData) -> str:
    if z.water_basis:
        return z.water_basis
    return "arps_water_fit" if "water" in z.volumes["P50"] else "not_forecast"


def _curve_rows(
    data: BlueOxExportData, ctx: GpkgContext
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    catalog: list[tuple[Any, ...]] = []
    monthly: list[tuple[Any, ...]] = []
    project = f"anduin:{data.codename}:{data.export_date.isoformat()}"
    for z in data.zones:
        key = ctx.zone_keys[z.zone_name]
        p50 = z.volumes["P50"]
        oil = [float(v) for v in p50["oil"]]
        gas = [float(v) for v in p50["gas"]]
        water = [float(v) for v in p50["water"]] if "water" in p50 else None
        catalog.append(
            (
                z.zone_name,
                key.basin,
                key.bench,
                z.zone_name,
                z.normalization_basis,
                z.reserve_category,
                project,
                _water_basis(z),
                sum(oil),
                sum(gas),
                _arps_json(z),
            )
        )
        levels = {lv.lower(): z.volumes[lv] for lv in data.levels}
        for i in range(data.curve_months):
            row: list[Any] = [
                z.zone_name,
                i + 1,
                oil[i],
                gas[i],
                0.0,
                None if water is None else water[i],
            ]
            for col in _PCT_COLS:
                lv = levels.get(col)
                if lv is None:
                    row.extend([None, None, None])
                else:
                    row.extend([float(lv["oil"][i]), float(lv["gas"][i]), 0.0])
            monthly.append(tuple(row))
    return catalog, monthly


_STICK_COLS: tuple[str, ...] = (
    "landing_tvd_ft",
    "producing_lateral_ft",
    "drilled_lateral_ft",
    "gunbarrel_offset_ft",
    "gunbarrel_offset_b_ft",
    "lateral_azimuth_deg",
    "surface_lon",
    "surface_lat",
    "heel_lon",
    "heel_lat",
    "toe_lon",
    "toe_lat",
    "heel_b_lon",
    "heel_b_lat",
    "toe_b_lon",
    "toe_b_lat",
)


def _stick_values(inv: InventoryRow, surface: tuple[float | None, float | None]) -> list[Any]:
    return [
        _f(inv.landing_tvd_ft),
        float(inv.producing_lateral_ft),
        float(inv.drilled_lateral_ft),
        _f(inv.gunbarrel_offset_ft),
        _f(inv.gunbarrel_offset_b_ft),
        _f(inv.lateral_azimuth_deg),
        _f(surface[0]),
        _f(surface[1]),
        _f(inv.heel_a_lon),
        _f(inv.heel_a_lat),
        _f(inv.toe_a_lon),
        _f(inv.toe_a_lat),
        _f(inv.heel_b_lon),
        _f(inv.heel_b_lat),
        _f(inv.toe_b_lon),
        _f(inv.toe_b_lat),
    ]


def _location_rows(data: BlueOxExportData, ctx: GpkgContext) -> list[tuple[Any, ...]]:
    out: list[tuple[Any, ...]] = []
    for z in data.zones:
        key = ctx.zone_keys[z.zone_name]
        for inv in z.inventory:
            if inv.category == "PDP":
                continue
            uk = ctx.unit_keys[str(inv.dsu_id)]
            out.append(
                (
                    _gpkg_blob(_stick(inv)),
                    f"loc_{len(out) + 1:05d}",
                    uk.unit_id,
                    uk.plan_id,
                    inv.well_name,
                    key.basin,
                    # the receiver requires a location's bench to equal its curve's
                    key.bench,
                    z.zone_name,
                    inv.category,
                    *_stick_values(inv, (None, None)),
                )
            )
    return out


def _context_well_rows(data: BlueOxExportData, ctx: GpkgContext) -> list[tuple[Any, ...]]:
    out: list[tuple[Any, ...]] = []
    for label, inv in _context_rows(data):
        api = str(inv.well_name)
        uk = ctx.unit_keys[str(inv.dsu_id)]
        meta = ctx.context_wells.get(api, ContextWellMeta())
        zone_key = ctx.zone_keys.get(label)
        bench = inv.bench or (zone_key.bench if zone_key else label)
        out.append(
            (
                _gpkg_blob(_stick(inv)),
                api,
                uk.unit_id,
                meta.well_name or api,
                meta.operator,
                uk.basin,
                bench,
                *_stick_values(inv, (meta.surface_lon, meta.surface_lat))[:3],
                meta.first_prod_date,
                *_stick_values(inv, (meta.surface_lon, meta.surface_lat))[3:],
            )
        )
    return out


def _analog_rows(data: BlueOxExportData) -> list[tuple[Any, ...]]:
    out: list[tuple[Any, ...]] = []
    for z in data.zones:
        h = z.analog_headers
        api_i = _api_col_index(h)
        lat_i = _lateral_col_index(h)
        idx = {
            name: _header_index(h, name)
            for name in ("wellname", "operator", "formation", "oil eur", "gas eur", "wellstick_wkt")
        }

        def cell(row: Sequence[Any], i: int | None) -> Any:
            return None if i is None or i >= len(row) else row[i]

        for row in z.analog_rows:
            lateral = _num(cell(row, lat_i))
            oil_eur = _num(cell(row, idx["oil eur"]))
            gas_eur = _num(cell(row, idx["gas eur"]))
            per_ft = lateral is not None and lateral > 0
            out.append(
                (
                    z.zone_name,
                    str(row[api_i]),
                    str(cell(row, idx["wellname"]) or ""),
                    str(cell(row, idx["operator"]) or ""),
                    str(cell(row, idx["formation"]) or ""),
                    None,  # first_prod_date: not carried on the analog table (yet)
                    lateral,
                    oil_eur,
                    gas_eur,
                    oil_eur / lateral if per_ft and oil_eur is not None else None,  # type: ignore[operator]
                    gas_eur / lateral if per_ft and gas_eur is not None else None,  # type: ignore[operator]
                    None,  # distance_mi: a per-curve analog has no single reference point
                    cell(row, idx["wellstick_wkt"]),
                )
            )
    return out


def _analog_monthly_rows(data: BlueOxExportData) -> list[tuple[Any, ...]]:
    h = [str(x).lower() for x in data.production_headers]
    i_api, i_date, i_oil, i_gas = (h.index(k) for k in ("api10", "date", "oil_bbl", "gas_mcf"))
    i_w = h.index("water_bbl") if "water_bbl" in h else None
    i_d = h.index("days_on") if "days_on" in h else None
    return [
        (
            str(r[i_api]),
            str(r[i_date]),
            float(r[i_oil]),
            float(r[i_gas]),
            None if i_w is None else _f(r[i_w]),
            None if i_d is None else _f(r[i_d]),
        )
        for r in data.production_rows
    ]


# ============================ DDL ============================

_SPATIAL_DDL = {
    "locations": (
        "location_id TEXT, unit_id TEXT, plan_id TEXT, well_name TEXT, basin TEXT, bench TEXT, "
        "curve_id TEXT, reserve_category TEXT, " + ", ".join(f"{c} REAL" for c in _STICK_COLS)
    ),
    "context_wells": (
        "api10 TEXT, unit_id TEXT, well_name TEXT, operator TEXT, basin TEXT, bench TEXT, "
        "landing_tvd_ft REAL, producing_lateral_ft REAL, drilled_lateral_ft REAL, "
        "first_prod_date TEXT, " + ", ".join(f"{c} REAL" for c in _STICK_COLS[3:])
    ),
}

_ATTRIBUTE_DDL: dict[str, str] = {
    "manifest": "key TEXT PRIMARY KEY, value TEXT NOT NULL",
    "curve_catalog": (
        "curve_id TEXT PRIMARY KEY, basin TEXT NOT NULL, bench TEXT NOT NULL, "
        "display_label TEXT NOT NULL, normalization_basis TEXT NOT NULL, "
        "default_reserve_category TEXT NOT NULL, source_project_id TEXT NOT NULL, "
        "water_basis TEXT NOT NULL, eur_oil_bbl REAL NOT NULL, eur_gas_mcf REAL NOT NULL, "
        "arps_json TEXT NOT NULL"
    ),
    "curve_monthly": (
        "curve_id TEXT NOT NULL, month_idx INTEGER NOT NULL, oil_bbl REAL NOT NULL, "
        "gas_mcf REAL NOT NULL, ngl_bbl REAL NOT NULL, water_bbl REAL, "
        + ", ".join(f"oil_bbl_{p} REAL, gas_mcf_{p} REAL, ngl_bbl_{p} REAL" for p in _PCT_COLS)
        + ", PRIMARY KEY (curve_id, month_idx)"
    ),
    "analogs": (
        "curve_id TEXT NOT NULL, api10 TEXT NOT NULL, well_name TEXT NOT NULL, "
        "operator TEXT NOT NULL, formation TEXT NOT NULL, first_prod_date TEXT, lateral_ft REAL, "
        "oil_eur_bbl REAL, gas_eur_mcf REAL, oil_eur_per_ft REAL, gas_eur_per_ft REAL, "
        "distance_mi REAL, wellstick_wkt TEXT, PRIMARY KEY (curve_id, api10)"
    ),
    "analog_monthly": (
        "api10 TEXT NOT NULL, prod_month TEXT NOT NULL, oil_bbl REAL NOT NULL, "
        "gas_mcf REAL NOT NULL, water_bbl REAL, days_on REAL, PRIMARY KEY (api10, prod_month)"
    ),
    "novi_comparison_meta": (
        "curve_id TEXT PRIMARY KEY, n_sticks INTEGER NOT NULL, n_self INTEGER NOT NULL, "
        "n_neighborhood INTEGER NOT NULL, n_pud INTEGER NOT NULL, n_res INTEGER NOT NULL, "
        "n_wells_no_set INTEGER NOT NULL, radius_m REAL NOT NULL, lateral_tol REAL NOT NULL, "
        "intel_vintage TEXT NOT NULL, low_n_flag INTEGER NOT NULL, "
        "stale_vintage_flag INTEGER NOT NULL, tc_risked INTEGER NOT NULL"
    ),
    "novi_comparison": (
        "curve_id TEXT NOT NULL, month_idx INTEGER NOT NULL, oil_bbl REAL NOT NULL, "
        "gas_mcf REAL NOT NULL, water_bbl REAL, PRIMARY KEY (curve_id, month_idx)"
    ),
    "dsu_meta": (
        "unit_id TEXT NOT NULL, plan_id TEXT NOT NULL, azimuth_deg REAL NOT NULL, "
        "origin_lon REAL NOT NULL, origin_lat REAL NOT NULL, "
        "plus_offset_bearing_deg REAL NOT NULL, PRIMARY KEY (unit_id, plan_id)"
    ),
    "pdp_forecast_catalog": (
        "api10 TEXT PRIMARY KEY, well_name TEXT NOT NULL, operator TEXT NOT NULL, "
        "basin TEXT NOT NULL, bench TEXT NOT NULL, forecast_start_month TEXT NOT NULL, "
        "eur_oil_bbl REAL NOT NULL, eur_gas_mcf REAL NOT NULL, status TEXT NOT NULL, "
        "data_through_month TEXT, volume_source TEXT NOT NULL, downtime_applied INTEGER NOT NULL, "
        "curve_id TEXT, til_month TEXT, unit_id TEXT, county TEXT, state TEXT, "
        "landing_tvd_ft REAL, producing_lateral_ft REAL, drilled_lateral_ft REAL, "
        "gunbarrel_offset_ft REAL, gunbarrel_offset_b_ft REAL, lateral_azimuth_deg REAL, "
        "surface_lon REAL, surface_lat REAL, heel_lon REAL, heel_lat REAL, toe_lon REAL, "
        "toe_lat REAL, wellstick_wkt TEXT"
    ),
    "pdp_forecast_monthly": (
        "api10 TEXT NOT NULL, month_idx INTEGER NOT NULL, oil_bbl REAL NOT NULL, "
        "gas_mcf REAL NOT NULL, ngl_bbl REAL NOT NULL, water_bbl REAL, "
        "PRIMARY KEY (api10, month_idx)"
    ),
}

_GPKG_CORE_DDL = (
    "CREATE TABLE gpkg_spatial_ref_sys (srs_name TEXT NOT NULL, srs_id INTEGER NOT NULL PRIMARY KEY,"
    " organization TEXT NOT NULL, organization_coordsys_id INTEGER NOT NULL,"
    " definition TEXT NOT NULL, description TEXT)",
    "CREATE TABLE gpkg_contents (table_name TEXT NOT NULL PRIMARY KEY, data_type TEXT NOT NULL,"
    " identifier TEXT UNIQUE, description TEXT DEFAULT '',"
    " last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),"
    " min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER,"
    " CONSTRAINT fk_gc_r_srs_id FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id))",
    "CREATE TABLE gpkg_geometry_columns (table_name TEXT NOT NULL, column_name TEXT NOT NULL,"
    " geometry_type_name TEXT NOT NULL, srs_id INTEGER NOT NULL, z TINYINT NOT NULL,"
    " m TINYINT NOT NULL, CONSTRAINT pk_geom_cols PRIMARY KEY (table_name, column_name),"
    " CONSTRAINT fk_gc_tn FOREIGN KEY (table_name) REFERENCES gpkg_contents(table_name),"
    " CONSTRAINT fk_gc_srs FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys (srs_id))",
)
_WGS84_WKT = (
    'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,'
    'AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,'
    'AUTHORITY["EPSG","8901"]],UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],'
    'AUTHORITY["EPSG","4326"]]'
)
_SRS_ROWS = (
    (
        "Undefined Cartesian SRS",
        -1,
        "NONE",
        -1,
        "undefined",
        "undefined Cartesian coordinate reference system",
    ),
    (
        "Undefined geographic SRS",
        0,
        "NONE",
        0,
        "undefined",
        "undefined geographic coordinate reference system",
    ),
    (
        "WGS 84 geodetic",
        SRS_ID,
        "EPSG",
        SRS_ID,
        _WGS84_WKT,
        "longitude/latitude coordinates in decimal degrees on the WGS 84 spheroid",
    ),
)


def _insert(conn: sqlite3.Connection, table: str, rows: Sequence[tuple[Any, ...]]) -> None:
    if rows:
        marks = ", ".join("?" for _ in rows[0])
        conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)


def _write_spatial(
    conn: sqlite3.Connection, table: str, rows: Sequence[tuple[Any, ...]], stamp: str
) -> None:
    conn.execute(
        f"CREATE TABLE {table} (fid INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, geom GEOMETRY, "
        f"{_SPATIAL_DDL[table]})"
    )
    if rows:
        marks = ", ".join("?" for _ in rows[0])
        conn.executemany(f"INSERT INTO {table} VALUES (NULL, {marks})", rows)
    geoms = [shapely.from_wkb(r[0][40:]) for r in rows if r[0] is not None]
    bounds = shapely.total_bounds(geoms) if geoms else (None, None, None, None)
    conn.execute(
        "INSERT INTO gpkg_contents (table_name, data_type, identifier, description, last_change,"
        " min_x, min_y, max_x, max_y, srs_id) VALUES (?, 'features', ?, '', ?, ?, ?, ?, ?, ?)",
        (table, table, stamp, *(None if b is None else float(b) for b in bounds), SRS_ID),
    )
    conn.execute(
        "INSERT INTO gpkg_geometry_columns VALUES (?, 'geom', 'GEOMETRY', ?, 0, 0)",
        (table, SRS_ID),
    )


# ============================ entry point ============================


def build_blueox_gpkg(
    data: BlueOxExportData, ctx: GpkgContext, pdp: PdpBlock | None = None
) -> bytes:
    """Validate, then write ``<Deal>_eng.gpkg`` and return its bytes.

    Raises :class:`BlueOxContractError` on any v1 gate that still
    applies (EUR ties, complete ascending percentile triplets, lateral
    bounds, history tie-out, gunbarrel frames) or any v2 keying gap —
    never a partial file.
    """
    pdp = pdp or PdpBlock()
    _validate(data, workbook=False)
    _validate_v2(data, ctx)
    _validate_pdp(pdp, ctx.zone_keys)
    pdp_catalog, pdp_monthly = _pdp_rows(pdp)

    stamp = f"{data.export_date.isoformat()}T00:00:00.000Z"
    catalog, monthly = _curve_rows(data, ctx)
    fd, path = tempfile.mkstemp(suffix=".gpkg")
    os.close(fd)
    try:
        conn = sqlite3.connect(path)
        try:
            conn.execute(f"PRAGMA application_id = {_GPKG_APPLICATION_ID}")
            conn.execute(f"PRAGMA user_version = {_GPKG_USER_VERSION}")
            for ddl in _GPKG_CORE_DDL:
                conn.execute(ddl)
            conn.executemany(
                "INSERT INTO gpkg_spatial_ref_sys VALUES (?, ?, ?, ?, ?, ?)", _SRS_ROWS
            )
            _write_spatial(conn, "locations", _location_rows(data, ctx), stamp)
            _write_spatial(conn, "context_wells", _context_well_rows(data, ctx), stamp)
            for table, cols in _ATTRIBUTE_DDL.items():
                conn.execute(f"CREATE TABLE {table} ({cols})")
                conn.execute(
                    "INSERT INTO gpkg_contents (table_name, data_type, identifier, description,"
                    " last_change, srs_id) VALUES (?, 'attributes', ?, '', ?, NULL)",
                    (table, table, stamp),
                )
            _insert(conn, "manifest", [*_manifest_rows(data), *pdp.manifest])
            _insert(conn, "pdp_forecast_catalog", pdp_catalog)
            _insert(conn, "pdp_forecast_monthly", pdp_monthly)
            _insert(conn, "curve_catalog", catalog)
            _insert(conn, "curve_monthly", monthly)
            _insert(conn, "analogs", _analog_rows(data))
            _insert(conn, "analog_monthly", _analog_monthly_rows(data))
            for nz in data.novi_comparison:
                conn.execute(
                    "INSERT INTO novi_comparison_meta VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        nz.zone_name,
                        nz.n_sticks,
                        nz.n_self,
                        nz.n_neighborhood,
                        nz.n_pud,
                        nz.n_res,
                        nz.n_wells_no_set,
                        float(nz.radius_m),
                        float(nz.lateral_tol),
                        nz.intel_vintage or data.novi_intel_vintage or "",
                        int(nz.low_n),
                        int(nz.stale_vintage),
                        int(nz.tc_risked),
                    ),
                )
                _insert(
                    conn,
                    "novi_comparison",
                    [
                        (
                            nz.zone_name,
                            i + 1,
                            float(nz.oil_bbl[i]),
                            float(nz.gas_mcf[i]),
                            float(nz.water_bbl[i]) if nz.water_bbl else None,
                        )
                        for i in range(len(nz.oil_bbl))
                    ],
                )
            _insert(
                conn,
                "dsu_meta",
                [
                    (
                        ctx.unit_keys[f.dsu_id].unit_id,
                        ctx.unit_keys[f.dsu_id].plan_id,
                        float(f.azimuth_deg),  # type: ignore[arg-type]
                        float(f.origin_lon),  # type: ignore[arg-type]
                        float(f.origin_lat),  # type: ignore[arg-type]
                        float(f.plus_offset_bearing_deg),  # type: ignore[arg-type]
                    )
                    for f in data.dsu_meta
                ],
            )
            conn.commit()
        finally:
            conn.close()
        with open(path, "rb") as fh:
            return fh.read()
    finally:
        os.unlink(path)

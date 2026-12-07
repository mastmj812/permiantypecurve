"""Where the v2 drop's keys come from (:class:`GpkgContext`). Pure.

The v2 file (``blueox_gpkg``) keys every location to Land's canonical
``unit_id`` and every curve to a ``(basin, bench)``. Neither is stored
on our side, and neither is read off a name:

* **Unit** — Land's own ``<Deal>_land.gpkg`` is the authority. Each of
  our DSUs (one narvi scenario = one unit polygon) is matched to the
  ``units`` layer by OVERLAP (suite rule 9), measured as intersection
  over union so a unit nested inside a larger one on the same ground
  does not match the larger one. A match needs IoU >=
  :data:`MATCH_MIN_IOU`; anything less is refused with the candidates
  named, and settled by stating the ``unit_id`` on that scenario. The
  unit's basin is Land's ``units.basin``.
* **Plan** — ``plan_id`` is the narvi ``scenario_id``: alternative
  plans of one unit are separate scenarios, so the pair is unique.
* **Bench** — the zone's mapped narvi bench (``formation_blueox``, the
  wine-rack ``_b`` suffix stripped). A zone spanning several benches
  has no single canonical bench and must state one.
* **Zone basin** — the basin of the units holding the zone's rows; a
  zone with no located row falls back to the strict-majority
  ``basin_blueox`` of its analog wells.
* **Context wells** — header facts as the caller read them from the
  wells table; passed through.

Every gap is collected and raised together as ``BlueOxContractError``.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import shapely
from shapely.geometry.base import BaseGeometry

from app.exports.blueox import BlueOxContractError, BlueOxExportData, _api_col_index
from app.exports.blueox_gpkg import (
    VALID_BASINS,
    ContextWellMeta,
    GpkgContext,
    UnitKey,
    ZoneKey,
)

# Summit (17 units against Land's 218): every true match was 1.000 and
# the best wrong candidate 0.67 (a unit covering two thirds of another).
MATCH_MIN_IOU = 0.90
_ENVELOPE_BYTES = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}


@dataclass(frozen=True)
class LandUnit:
    """One row of Land's ``units`` layer."""

    unit_id: str
    unit_label: str
    basin: str
    geom: BaseGeometry


def bench_code(bench: str) -> str:
    """narvi's wine-rack bimodal suffix stripped (``WCA_1_b`` -> ``WCA_1``)."""
    return bench[:-2] if bench.endswith("_b") else bench


def _gp_geometry(blob: bytes, where: str) -> BaseGeometry:
    """Geometry of a GeoPackage binary blob (header: ``GP``, version,
    flags, srs_id, optional envelope, then WKB)."""
    if len(blob) < 8 or blob[:2] != b"GP":
        raise BlueOxContractError(f"{where}: not a GeoPackage geometry")
    flags = blob[3]
    envelope = _ENVELOPE_BYTES.get((flags >> 1) & 0x07)
    if envelope is None:
        raise BlueOxContractError(f"{where}: unknown GeoPackage envelope code")
    srs_id = int.from_bytes(blob[4:8], "little" if flags & 0x01 else "big", signed=True)
    if srs_id != 4326:
        raise BlueOxContractError(f"{where}: srs_id {srs_id}, Land's units must be EPSG:4326")
    geom = shapely.from_wkb(bytes(blob[8 + envelope :]))
    if geom is None or geom.is_empty:
        raise BlueOxContractError(f"{where}: empty geometry")
    return geom if geom.is_valid else shapely.make_valid(geom)


def read_land_units(blob: bytes) -> list[LandUnit]:
    """The ``units`` layer of a Land v2 package (``<Deal>_land.gpkg``),
    read with sqlite3 — no GDAL. Refuses a file without that layer, a
    duplicate ``unit_id``, or a basin outside the contract's two."""
    fd, path = tempfile.mkstemp(suffix=".gpkg")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        conn = sqlite3.connect(path)
        try:
            cols = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(units)")}
            missing = {"unit_id", "basin", "geom"} - cols
            if missing:
                raise BlueOxContractError(
                    "Land package has no usable `units` layer (missing "
                    + ", ".join(sorted(missing))
                    + "): the v2 drop needs Land's <Deal>_land.gpkg"
                )
            label = "unit_label" if "unit_label" in cols else "unit_id"
            rows = conn.execute(
                f"SELECT unit_id, {label}, basin, geom FROM units ORDER BY unit_id"
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise BlueOxContractError(f"Land package is not a readable GeoPackage: {exc}") from exc
        finally:
            conn.close()
    finally:
        os.unlink(path)
    units: list[LandUnit] = []
    seen: set[str] = set()
    errors: list[str] = []
    for unit_id, unit_label, basin, geom in rows:
        uid = str(unit_id or "").strip()
        b = str(basin or "").strip().lower()
        if not uid or uid in seen:
            errors.append(f"Land units: unit_id {unit_id!r} is blank or repeated")
            continue
        seen.add(uid)
        if b not in VALID_BASINS:
            errors.append(f"Land unit {uid}: basin {basin!r} is not one of {sorted(VALID_BASINS)}")
            continue
        if geom is None:
            errors.append(f"Land unit {uid}: no geometry")
            continue
        units.append(
            LandUnit(uid, str(unit_label or uid), b, _gp_geometry(bytes(geom), f"Land unit {uid}"))
        )
    if errors:
        raise BlueOxContractError("; ".join(errors))
    if not units:
        raise BlueOxContractError("Land package `units` layer is empty")
    return units


def _iou(a: BaseGeometry, b: BaseGeometry) -> float:
    """Intersection over union. In degrees, which is fine for a ratio:
    both areas stretch by the same factor across one unit."""
    if not a.intersects(b):
        return 0.0
    union = a.union(b).area
    return a.intersection(b).area / union if union > 0 else 0.0


@dataclass(frozen=True)
class UnitMatch:
    """How one of our DSUs resolved against Land's units — the review
    row. ``unit`` is None when it did not; ``problem`` then says why and
    ``candidates`` names the closest Land units with their overlap."""

    dsu_id: str
    unit: LandUnit | None
    overlap: float | None  # IoU of the outline match; None when stated / no outline
    stated: bool
    problem: str | None = None
    candidates: tuple[tuple[str, float], ...] = ()


def match_report(
    dsu_ids: Sequence[str],
    aois: Mapping[str, BaseGeometry],
    units: Sequence[LandUnit],
    stated: Mapping[str, str] | None = None,
) -> list[UnitMatch]:
    """One :class:`UnitMatch` per DSU, in the order given. A ``stated``
    unit_id wins and must exist in Land's layer; otherwise the best IoU
    of the DSU's outline must reach :data:`MATCH_MIN_IOU`."""
    by_id = {u.unit_id: u for u in units}
    out: list[UnitMatch] = []
    for dsu_id in dsu_ids:
        aoi = aois.get(dsu_id)
        scored: list[tuple[float, LandUnit]] = []
        if aoi is not None and not aoi.is_empty:
            shape = aoi if aoi.is_valid else shapely.make_valid(aoi)
            scored = sorted(
                ((_iou(shape, u.geom), u) for u in units), key=lambda t: (-t[0], t[1].unit_id)
            )
        has_aoi = aoi is not None and not aoi.is_empty
        near = tuple((u.unit_id, iou) for iou, u in scored[:3] if iou > 0)
        want = ((stated or {}).get(dsu_id) or "").strip()
        if want:
            unit = by_id.get(want)
            overlap = next((iou for iou, u in scored if u.unit_id == want), None)
            problem = (
                None
                if unit is not None
                else f"{dsu_id}: stated unit_id {want!r} is not in Land's units layer"
            )
            out.append(UnitMatch(dsu_id, unit, overlap, True, problem, near))
            continue
        if not has_aoi:
            problem = f"{dsu_id}: the scenario has no unit outline — state its unit_id"
            out.append(UnitMatch(dsu_id, None, None, False, problem))
            continue
        best_iou, best = scored[0] if scored else (0.0, None)
        if best is not None and best_iou >= MATCH_MIN_IOU:
            out.append(UnitMatch(dsu_id, best, best_iou, False, None, near))
            continue
        problem = (
            f"{dsu_id}: no Land unit matches this unit's outline "
            f"(needs {MATCH_MIN_IOU:.0%} overlap; closest: "
            + (", ".join(f"{u} ({iou:.0%})" for u, iou in near) if near else "none overlap")
            + ") — state its unit_id on the scenario"
        )
        out.append(UnitMatch(dsu_id, None, best_iou if scored else None, False, problem, near))
    return out


def match_land_units(
    aois: Mapping[str, BaseGeometry],
    units: Sequence[LandUnit],
    stated: Mapping[str, str] | None = None,
) -> tuple[dict[str, LandUnit], list[str]]:
    """Each of our DSUs (``dsu_id`` -> its unit polygon, WGS84) -> the
    Land unit it IS (:func:`match_report`). Returns the matches and one
    message per DSU left without one."""
    report = match_report(sorted(set(aois) | set(stated or {})), aois, units, stated)
    return (
        {m.dsu_id: m.unit for m in report if m.unit is not None},
        [m.problem for m in report if m.problem],
    )


def land_package_summary(blob: bytes) -> dict[str, Any]:
    """What a stored Land package holds, for display: unit count per
    basin and the package's own ``package_meta`` (codename, as-of date,
    schema version). Validates the ``units`` layer on the way
    (:func:`read_land_units`)."""
    units = read_land_units(blob)
    meta: dict[str, str] = {}
    n_well_interests: int | None = None
    fd, path = tempfile.mkstemp(suffix=".gpkg")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        conn = sqlite3.connect(path)
        try:
            tables = {
                str(r[0]).lower()
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if "package_meta" in tables:
                meta = {
                    str(k): str(v)
                    for k, v in conn.execute("SELECT key, value FROM package_meta")
                    if k is not None and v is not None
                }
            if "well_interests" in tables:
                n_well_interests = int(
                    conn.execute("SELECT count(DISTINCT api10) FROM well_interests").fetchone()[0]
                )
        except sqlite3.DatabaseError:
            meta = {}
        finally:
            conn.close()
    finally:
        os.unlink(path)
    return {
        "n_units": len(units),
        "units_by_basin": dict(sorted(Counter(u.basin for u in units).items())),
        "deal_codename": meta.get("deal_codename"),
        "as_of_date": meta.get("as_of_date"),
        "schema_version": meta.get("schema_version"),
        "n_well_interest_wells": n_well_interests,
    }


def read_well_interests(blob: bytes) -> dict[str, dict[str, float]]:
    """Land's ``well_interests`` per api10: ``{"wi": sum, "nri": sum,
    "rows": n}`` over the well's rows (one per entity / interest type).
    Empty when the package has no such table."""
    out: dict[str, dict[str, float]] = {}
    fd, path = tempfile.mkstemp(suffix=".gpkg")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        conn = sqlite3.connect(path)
        try:
            cols = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(well_interests)")}
            if "api10" not in cols:
                return {}
            wi = "wi" if "wi" in cols else "NULL"
            nri = "nri" if "nri" in cols else "NULL"
            for api10, w, n in conn.execute(f"SELECT api10, {wi}, {nri} FROM well_interests"):
                key = str(api10 or "").strip()
                if not key:
                    continue
                row = out.setdefault(key, {"wi": 0.0, "nri": 0.0, "rows": 0.0})
                row["wi"] += float(w or 0.0)
                row["nri"] += float(n or 0.0)
                row["rows"] += 1.0
        except sqlite3.DatabaseError as exc:
            raise BlueOxContractError(f"Land package is not a readable GeoPackage: {exc}") from exc
        finally:
            conn.close()
    finally:
        os.unlink(path)
    return out


def zone_bench(benches: Sequence[str], stated: str | None) -> tuple[str | None, str | None]:
    """(canonical bench, problem) of one zone, from config alone."""
    bench, why = _zone_bench("", benches, stated)
    return bench, (why.replace("zone '' ", "").replace("zone '': ", "") or None) if why else None


def _zone_bench(zone: str, benches: Sequence[str], stated: str | None) -> tuple[str | None, str]:
    if stated and stated.strip():
        return bench_code(stated.strip()), ""
    codes = sorted({bench_code(b.strip()) for b in benches if b and b.strip()})
    if len(codes) == 1:
        return codes[0], ""
    if not codes:
        return None, f"zone {zone!r}: no bench mapped — state the zone's bench"
    return None, (
        f"zone {zone!r} spans benches {', '.join(codes)}: a v2 curve carries one bench — "
        "state which"
    )


def _majority_basin(basins: Sequence[str | None]) -> str | None:
    """Strict majority over ALL analog wells; a well with no Blue Ox
    basin counts against (the terminal-decline convention)."""
    valid = [b for b in basins if b in VALID_BASINS]
    if not valid:
        return None
    basin, n = Counter(valid).most_common(1)[0]
    return basin if n * 2 > len(basins) else None


def build_gpkg_context(
    data: BlueOxExportData,
    *,
    zone_benches: Mapping[str, Sequence[str]],
    unit_matches: Mapping[str, LandUnit],
    plan_ids: Mapping[str, str],
    stated_benches: Mapping[str, str | None] | None = None,
    analog_basins: Mapping[str, str | None] | None = None,
    context_wells: Mapping[str, ContextWellMeta] | None = None,
    errors: Sequence[str] = (),
) -> GpkgContext:
    """Assemble the context for ``data``.

    ``zone_benches`` — zone name -> the narvi benches mapped to it;
    ``stated_benches`` — zone name -> an explicit canonical bench;
    ``unit_matches`` — dsu_id -> Land unit (:func:`match_land_units`);
    ``plan_ids`` — dsu_id -> narvi scenario_id;
    ``analog_basins`` — api10 -> ``basin_blueox`` of every analog well;
    ``errors`` — messages already collected (unmatched units), raised
    with whatever this finds.
    """
    problems = list(errors)
    unit_keys: dict[str, UnitKey] = {}
    for dsu_id, unit in unit_matches.items():
        plan = (plan_ids.get(dsu_id) or "").strip()
        if not plan:
            problems.append(f"{dsu_id}: no plan_id (narvi scenario_id)")
            continue
        unit_keys[dsu_id] = UnitKey(unit_id=unit.unit_id, basin=unit.basin, plan_id=plan)

    zone_keys: dict[str, ZoneKey] = {}
    for z in data.zones:
        bench, why = _zone_bench(
            z.zone_name, zone_benches.get(z.zone_name, ()), (stated_benches or {}).get(z.zone_name)
        )
        if bench is None:
            problems.append(why)
        located = sorted(
            {unit_keys[inv.dsu_id].basin for inv in z.inventory if inv.dsu_id in unit_keys}
        )
        basin: str | None
        if len(located) == 1:
            basin = located[0]
        elif len(located) > 1:
            basin = None
            problems.append(
                f"zone {z.zone_name!r} holds rows in {' and '.join(located)} units: "
                "one curve serves one basin — scope it per basin"
            )
        else:
            api_col = _api_col_index(z.analog_headers)
            basin = _majority_basin(
                [(analog_basins or {}).get(str(r[api_col])) for r in z.analog_rows]
            )
            if basin is None:
                problems.append(
                    f"zone {z.zone_name!r} has no located row and its analog wells give no "
                    "majority basin"
                )
        if bench is not None and basin is not None:
            zone_keys[z.zone_name] = ZoneKey(basin=basin, bench=bench)
    if problems:
        raise BlueOxContractError("; ".join(problems))
    return GpkgContext(
        zone_keys=zone_keys, unit_keys=unit_keys, context_wells=dict(context_wells or {})
    )


def context_api10s(data: BlueOxExportData) -> list[str]:
    """api10 of every existing producer the file will carry as context."""
    rows: list[Any] = [inv for z in data.zones for inv in z.inventory if inv.category == "PDP"]
    rows.extend(inv for _label, inv in data.pdp_context_rows)
    return sorted({str(inv.well_name) for inv in rows if inv.well_name})


def analog_api10s(data: BlueOxExportData) -> list[str]:
    """api10 of every analog well across the drop's zones."""
    return sorted(
        {str(r[_api_col_index(z.analog_headers)]) for z in data.zones for r in z.analog_rows}
    )


IN_UNIT_MIN_FRACTION = 0.30  # the suite's in-unit membership rule (>= 30 % of the lateral)


def units_by_lateral_overlap(
    wellsticks: Mapping[str, str | None],
    units: Sequence[LandUnit],
    allowed: set[str] | None = None,
) -> dict[str, tuple[str, float]]:
    """api10 -> (Land unit_id, fraction of the lateral inside it): the
    unit holding the most of each wellstick (WKT), when that is at least
    :data:`IN_UNIT_MIN_FRACTION`. ``allowed`` narrows the search to the
    drop's own units — Land's units can nest, and a well then sits fully
    inside two of them. Co-extent overlap, never distance."""
    pool = [u for u in units if allowed is None or u.unit_id in allowed]
    out: dict[str, tuple[str, float]] = {}
    for api10, text in wellsticks.items():
        if not text:
            continue
        line = shapely.from_wkt(text)
        if line.is_empty or line.length <= 0:
            continue
        best: tuple[float, str] | None = None
        for u in pool:
            if not u.geom.intersects(line):
                continue
            frac = float(u.geom.intersection(line).length / line.length)
            if best is None or (frac, u.unit_id) > best:
                best = (frac, u.unit_id)
        if best is not None and best[0] >= IN_UNIT_MIN_FRACTION:
            out[api10] = (best[1], best[0])
    return out

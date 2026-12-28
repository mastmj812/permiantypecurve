// MapLibre layer + source IDs and paint config for the wells overlay.
//
// One vector source (`wells`) is fed by /api/wells/tiles/{z}/{x}/{y}.mvt and
// produces two source-layers depending on zoom:
//   * wells_points (z 3-8) → circles colored by formation
//   * wells_lines  (z 9+)  → linestrings (single Novi-sourced wellstick)
//
// Selection highlighting is done via featureState so it updates without
// re-fetching tiles.

import type { ExpressionSpecification, LayerSpecification } from "maplibre-gl";

import { SCENARIO_COLORS } from "../api/types";
import { blueoxColorExpression } from "./formations";

export const WELLS_SOURCE_ID = "wells";
export const WELLS_POINTS_LAYER = "wells-points";
export const WELLS_LINES_SOLID_LAYER = "wells-lines-solid";
// Halo layers that paint a thicker sky-blue stroke under the regular
// wellsticks for wells in the active cohort. Filter-based — the
// MapView's cohort effect calls map.setFilter() whenever the active
// cohort changes. A separate points-zoom halo so cohort wells are
// visible at the low zooms where only circles render.
export const WELLS_POINTS_COHORT_LAYER = "wells-points-cohort";
export const WELLS_LINES_SOLID_COHORT_LAYER = "wells-lines-solid-cohort";

// Stream-only halo: wells OUTSIDE an open type curve's cohort that feed
// one of its streams only (water-only / gas-only, per-stream membership).
// Shown in the TC add-wells mode so the map says which wells feed which
// stream. Filter-based, like the cohort halo.
export const WELLS_POINTS_STREAMONLY_LAYER = "wells-points-streamonly";
export const WELLS_LINES_STREAMONLY_LAYER = "wells-lines-streamonly";
export const WATER_ONLY_HALO_COLOR = "#14b8a6"; // teal
export const GAS_ONLY_HALO_COLOR = "#f97316"; // orange

export const POINTS_MAXZOOM = 9;     // exclusive — switch to lines at 9
export const LINES_MINZOOM = 9;

// Basin-aware color: a nested MapLibre `match` (outer basin_blueox, inner
// formation_blueox code → color). `blueoxColorExpression()` returns `unknown`
// because TS can't statically prove the nested match satisfies MapLibre's
// recursive ExpressionSpecification union — MapLibre validates the JSON at
// runtime, so we assert the shape here.
const FORMATION_COLOR_EXPR: ExpressionSpecification =
  blueoxColorExpression() as ExpressionSpecification;

// Development-scenario color. MVT OMITS null properties entirely, so a
// well with no scenario has no `scenario_class` key at all — coalesce to
// "no_data" rather than testing == null. No zoom expression anywhere in
// here, so the zoom-must-be-outermost trap doesn't apply.
const SCENARIO_COLOR_EXPR: ExpressionSpecification = [
  "match",
  ["coalesce", ["get", "scenario_class"], "no_data"],
  "sandwich", SCENARIO_COLORS.sandwich,
  "topfill", SCENARIO_COLORS.topfill,
  "underfill", SCENARIO_COLORS.underfill,
  "codev_stack", SCENARIO_COLORS.codev_stack,
  "standalone", SCENARIO_COLORS.standalone,
  SCENARIO_COLORS.no_data,
];

// `feature-state.selected === true` → bright yellow halo; else the
// active color mode (formation by default, or development scenario).
export function wellsColorExpr(
  mode: "formation" | "scenario",
): ExpressionSpecification {
  return [
    "case",
    ["boolean", ["feature-state", "selected"], false],
    "#facc15",
    mode === "scenario" ? SCENARIO_COLOR_EXPR : FORMATION_COLOR_EXPR,
  ];
}

const SELECTED_COLOR_EXPR: ExpressionSpecification = wellsColorExpr("formation");

export const wellsPointsLayer: LayerSpecification = {
  id: WELLS_POINTS_LAYER,
  type: "circle",
  source: WELLS_SOURCE_ID,
  "source-layer": "wells_points",
  maxzoom: POINTS_MAXZOOM,
  paint: {
    "circle-radius": [
      "interpolate",
      ["linear"],
      ["zoom"],
      3, 1.5,
      6, 2.5,
      8, 4,
    ],
    "circle-color": SELECTED_COLOR_EXPR,
    "circle-stroke-width": [
      "case",
      ["boolean", ["feature-state", "selected"], false],
      2,
      0.5,
    ],
    "circle-stroke-color": "#111827",
    "circle-opacity": 0.9,
  },
};

export const wellsLinesSolidLayer: LayerSpecification = {
  id: WELLS_LINES_SOLID_LAYER,
  type: "line",
  source: WELLS_SOURCE_ID,
  "source-layer": "wells_lines",
  minzoom: LINES_MINZOOM,
  layout: { "line-cap": "round", "line-join": "round" },
  paint: {
    "line-color": SELECTED_COLOR_EXPR,
    "line-width": [
      "interpolate",
      ["linear"],
      ["zoom"],
      9, 1.5,
      12, 3.0,
      14, 4.5,
    ],
    "line-opacity": 0.95,
  },
};

export const WELLS_INTERACTIVE_LAYERS = [
  WELLS_POINTS_LAYER,
  WELLS_LINES_SOLID_LAYER,
];

// ---------------- cohort halo layers ----------------
// Matches the cohort-bar accent color so the bar and the map agree
// visually on "this well is in the active cohort". Exported so the
// inspect modal's gun-barrel + production overlays can halo their
// cohort-member wells with the exact same sky-blue.
export const COHORT_HALO_COLOR = "#0ea5e9";

// Filter-based: layers are always present, but their filter restricts
// rendering to features whose api10 is in the active cohort. The
// MapView's cohort effect calls map.setFilter() whenever the cohort
// changes. We picked filter-based over feature-state because the
// halo needs to be unambiguously bound to api10 membership — no
// promote-id / timing surprises.

export function cohortLineFilter(api10s: string[]): ExpressionSpecification {
  return ["in", ["get", "api10"], ["literal", api10s]];
}

export function cohortPointFilter(api10s: string[]): ExpressionSpecification {
  return ["in", ["get", "api10"], ["literal", api10s]];
}

// Halo colour for the stream-only layers: water-only teal, gas-only
// orange (a well that is both reads as water-only). A plain data
// expression — the zoom interpolation stays the outermost expression of
// the width / radius properties, untouched.
export function streamOnlyColor(waterOnly: string[]): ExpressionSpecification {
  return [
    "case",
    ["in", ["get", "api10"], ["literal", waterOnly]],
    WATER_ONLY_HALO_COLOR,
    GAS_ONLY_HALO_COLOR,
  ];
}

export const wellsPointsStreamOnlyLayer: LayerSpecification = {
  id: WELLS_POINTS_STREAMONLY_LAYER,
  type: "circle",
  source: WELLS_SOURCE_ID,
  "source-layer": "wells_points",
  maxzoom: POINTS_MAXZOOM,
  filter: cohortPointFilter([]),
  paint: {
    "circle-radius": [
      "interpolate", ["linear"], ["zoom"],
      3, 4.5,
      6, 6.5,
      8, 9.0,
    ],
    "circle-color": WATER_ONLY_HALO_COLOR,
    "circle-opacity": 0.7,
    "circle-stroke-width": 0,
  },
};

export const wellsLinesStreamOnlyLayer: LayerSpecification = {
  id: WELLS_LINES_STREAMONLY_LAYER,
  type: "line",
  source: WELLS_SOURCE_ID,
  "source-layer": "wells_lines",
  minzoom: LINES_MINZOOM,
  filter: cohortLineFilter([]),
  layout: { "line-cap": "round", "line-join": "round" },
  paint: {
    "line-color": WATER_ONLY_HALO_COLOR,
    "line-width": [
      "interpolate", ["linear"], ["zoom"],
      9, 6.0,
      12, 10.0,
      14, 14.0,
    ],
    "line-opacity": 0.85,
  },
};

export const wellsPointsCohortLayer: LayerSpecification = {
  id: WELLS_POINTS_COHORT_LAYER,
  type: "circle",
  source: WELLS_SOURCE_ID,
  "source-layer": "wells_points",
  maxzoom: POINTS_MAXZOOM,
  filter: cohortPointFilter([]),
  paint: {
    "circle-radius": [
      "interpolate", ["linear"], ["zoom"],
      3, 4.5,
      6, 6.5,
      8, 9.0,
    ],
    "circle-color": COHORT_HALO_COLOR,
    "circle-opacity": 0.6,
    "circle-stroke-width": 0,
  },
};

export const wellsLinesSolidCohortLayer: LayerSpecification = {
  id: WELLS_LINES_SOLID_COHORT_LAYER,
  type: "line",
  source: WELLS_SOURCE_ID,
  "source-layer": "wells_lines",
  minzoom: LINES_MINZOOM,
  filter: cohortLineFilter([]),
  layout: { "line-cap": "round", "line-join": "round" },
  paint: {
    "line-color": COHORT_HALO_COLOR,
    "line-width": [
      "interpolate", ["linear"], ["zoom"],
      9, 6.0,
      12, 10.0,
      14, 14.0,
    ],
    "line-opacity": 0.85,
  },
};

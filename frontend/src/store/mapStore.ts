// Single Zustand store for map state. Two top-level slices:
//   * filters       — what the tile endpoint should render
//   * selection     — which api10s the user has picked, plus the drawer summary
//
// Components read from this store; tile-source URL derives from filters via a
// selector so MapLibre re-fetches tiles automatically when filters change.

import { create } from "zustand";

import type { DealPolygonGeoJSON } from "../api/dealPolygons";
import type { NarviDealSticks } from "../api/narvi";
import type { AggregatePayload } from "../api/typeCurves";
import {
  DEFAULT_FILTER_SPEC,
  type ExclusionEntry,
  type FilterSpec,
  type LastDraw,
  type ProvenanceDraft,
  type ReasonCode,
  type SelectionSummary,
  type ParentSide,
  type ScenarioClass,
  type WaterSourceClass,
  type WellStatus,
} from "../api/types";

export type DrawMode = "off" | "lasso" | "box" | "click";
export type PageId = "map" | "review" | "type_curve" | "pdp";

export interface MapState {
  // ---- top-level nav ----
  currentPage: PageId;
  setCurrentPage: (p: PageId) => void;
  // ---- one-shot camera request ----
  // [west, south, east, north]; MapView fits to it whenever the nonce
  // changes (e.g. "Show on map" for a saved type curve).
  fitRequest: { bounds: [number, number, number, number]; nonce: number } | null;
  requestFit: (bounds: [number, number, number, number]) => void;
  // ---- PDP review tab (seller data-room daily forecasts) ----
  // Selection persists across tab switches like the rest of the nav state.
  pdpDealId: string | null;
  setPdpDealId: (id: string | null) => void;
  // Which forecasts the tab reviews: seller daily (VDR) or public
  // monthly. null = not chosen yet — the page picks from what the deal has.
  pdpSource: "daily" | "monthly" | null;
  setPdpSource: (source: "daily" | "monthly" | null) => void;
  pdpSelection: { api10: string; stream: "oil" | "gas" | "water" } | null;
  setPdpSelection: (
    sel: { api10: string; stream: "oil" | "gas" | "water" } | null,
  ) => void;
  // "How it works" panel on the PDP tab. Opens by itself until it has
  // been closed once in this browser (per-viewer convenience only).
  pdpHelpOpen: boolean;
  setPdpHelpOpen: (open: boolean) => void;
  // api10s carried across nav from map → forecast page
  forecastApi10s: string[];
  setForecastApi10s: (api10s: string[]) => void;
  // Snapshot of the EXACT well list the "Aggregate N into type curve"
  // button promised — the Review page's formation/outlier-FILTERED rows
  // minus exclusions, captured at click time. TypeCurvePage aggregates
  // this list when present. Without it, the TC page fell back to the
  // full forecastApi10s scope, silently building the curve from a
  // different (larger) well set than the button's count implied.
  // Cleared whenever a new forecast batch is set (a stale snapshot must
  // not override a fresh scope) — null means "use forecastApi10s".
  typeCurveApi10s: string[] | null;
  setTypeCurveApi10s: (api10s: string[] | null) => void;
  // Short-history cutoff (months post-peak) applied when the batch
  // autoforecast fires. Lives in the map store so the user sets it
  // BEFORE clicking Forecast — otherwise the field would only appear
  // on the destination page after the fit already started with
  // whatever value happened to be loaded. See app.forecasting.cohort.
  forecastCutoffMonths: number;
  setForecastCutoffMonths: (n: number) => void;
  // One-shot trigger: the Forecast button on the Map tab sets this to
  // true; the Review page consumes it (fires the batch) and clears it.
  // Tab navigation does NOT set it, so coming back to Review from
  // Type Curve or Map doesn't re-fire the batch.
  forecastTriggerPending: boolean;
  setForecastTriggerPending: (v: boolean) => void;
  // Partition produced by the most recent batch run. Persisted in the
  // store so the "pending transfer" badges + the cohort-transfer
  // button on Review survive tab navigation. Null when there's no
  // recent batch (fresh session) or after a successful transfer
  // cleared the short list.
  forecastPartition: {
    long: string[];
    short: string[];
    noPeak: string[];
    cutoffUsed: number;
  } | null;
  setForecastPartition: (p: MapState["forecastPartition"]) => void;
  // Same one-shot pattern as forecastTriggerPending — set by the
  // "Aggregate XX into type curve" button on Review, consumed by
  // TypeCurvePage. Plain tab nav doesn't set it, so coming back to
  // the TC tab doesn't recompute. Alignment changes ON the TC page
  // still recompute (user-driven, not nav-driven).
  typeCurveTriggerPending: boolean;
  setTypeCurveTriggerPending: (v: boolean) => void;
  // Persisted compute result so the TC tab shows the previous build
  // on nav-return instead of going blank. Cleared when the user
  // clicks Aggregate again (the next build overwrites it).
  typeCurveAgg: AggregatePayload | null;
  setTypeCurveAgg: (agg: AggregatePayload | null) => void;
  // Live fit status for the most recent batch — moved here from
  // ReviewPage local state so StrictMode's double-effect-run +
  // simulated unmount doesn't lose updates from the polling loop.
  // The polling can write to the store regardless of which mount
  // is currently rendering.
  fitStatus: "idle" | "running" | "succeeded" | "failed";
  fitStatusNote: string;
  setFitStatus: (s: MapState["fitStatus"]) => void;
  setFitStatusNote: (n: string) => void;
  // Review-tab map panel height in px, set by dragging the separator
  // above the map. Lives here so the chosen size survives tab
  // navigation. Clamping happens at the drag site.
  reviewMapHeight: number;
  setReviewMapHeight: (h: number) => void;
  // One-shot guard against the batch being kicked off twice (e.g.
  // StrictMode double-effect-run, or a click handler firing twice).
  // Set to the in-flight job_id when a batch starts; cleared when
  // the polling loop terminates. A second concurrent attempt to fire
  // a batch sees this is set and bails.
  fitJobId: string | null;
  setFitJobId: (id: string | null) => void;
  // Cohort-handoff metadata that rides alongside forecastApi10s when
  // the user clicks "Forecast" on the cohort bar. The Type Curve save
  // form pre-fills its name + deal dropdown from these when present;
  // both stay null when the user reaches Forecast via the legacy
  // lasso → "Forecast selected" right-rail flow. Cleared explicitly
  // when the user starts a new non-cohort selection.
  activeCohortName: string | null;
  activeCohortDealId: string | null;
  // Cohort id rides the handoff too so the Review page's Aggregate
  // button can pull the cohort's selection-event narrative for the
  // build-up provenance without guessing which cohort was forecast.
  activeCohortId: string | null;
  setCohortHandoff: (
    name: string | null,
    deal_id: string | null,
    cohort_id: string | null,
  ) => void;
  // Wells the engineer un-ticked on the Review page, each with a
  // build-up reason code + optional note. Stays out of any type-curve
  // aggregation (step 6) but stays in the forecasts table. Map keys
  // work like the old Set (`exclusions.has(api10)`).
  exclusions: Map<string, ExclusionEntry>;
  // One-click exclude applies the last-used code; the row's inline
  // control refines it. Sticky within the session — reviewing a pad
  // for frac hits shouldn't require re-picking the code per well.
  lastUsedReasonCode: ReasonCode;
  toggleExcluded: (api10: string) => void;
  setExclusionReason: (api10: string, code: ReasonCode, note: string) => void;
  clearExcluded: () => void;
  // Most recent lasso/box spatial select (polygon + filters + result).
  // "Add staged" consumes it to attribute staged wells to the drawn
  // AOI in the cohort's provenance events. Cleared with the selection.
  lastDraw: LastDraw | null;
  setLastDraw: (d: LastDraw | null) => void;
  // Build-up funnel snapshot assembled by the Review page's Aggregate
  // button; the type-curve save sends it to the backend. Invalidated
  // alongside typeCurveApi10s (a fresh forecast batch voids both).
  buildupDraft: ProvenanceDraft | null;
  setBuildupDraft: (d: ProvenanceDraft | null) => void;

  // ---- filters ----
  filters: FilterSpec;
  setFormations: (formations: string[]) => void;
  setOperators: (operators: string[]) => void;
  setStatuses: (statuses: WellStatus[]) => void;
  setVintageRange: (start: string | null, end: string | null) => void;
  setLateralRange: (min: number | null, max: number | null) => void;
  setSpacingRange: (min: number | null, max: number | null) => void;
  setSpacingIncludeNoNeighbor: (v: boolean) => void;
  setSpacingIncludeNoData: (v: boolean) => void;
  setWellNameContains: (v: string | null) => void;
  setApi10s: (api10s: string[]) => void;
  // Water-provenance classes to admit ([] = all — the flag-only
  // default). See FilterSpec.water_sources.
  setWaterSources: (water_sources: WaterSourceClass[]) => void;
  // Development scenario (see FilterSpec). parent_side / dTVD cap are
  // inert without a parent bench — the query builder drops them.
  setScenarioClasses: (scenario_classes: ScenarioClass[]) => void;
  setParentBenches: (parent_benches: string[]) => void;
  setParentSide: (parent_side: ParentSide) => void;
  setParentDtvdMax: (ft: number | null) => void;
  setParentAgeRange: (min: number | null, max: number | null) => void;
  resetFilters: () => void;

  // ---- map well coloring ----
  // "formation" (default, Blue Ox bench palette) or "scenario" (dev
  // scenario class; the FilterPanel section's swatches are the legend).
  wellColorMode: "formation" | "scenario";
  setWellColorMode: (m: "formation" | "scenario") => void;

  // ---- selection ----
  selectedApi10s: Set<string>;
  summary: SelectionSummary | null;
  setSelection: (api10s: string[], summary: SelectionSummary | null) => void;
  toggleApi10: (api10: string) => void;
  clearSelection: () => void;

  // ---- draw mode ----
  drawMode: DrawMode;
  setDrawMode: (mode: DrawMode) => void;

  // ---- layer toggles ----
  showBlocks: boolean;
  setShowBlocks: (v: boolean) => void;
  showSections: boolean;
  setShowSections: (v: boolean) => void;
  showWellsticks: boolean;
  setShowWellsticks: (v: boolean) => void;
  showBasementFaults: boolean;
  setShowBasementFaults: (v: boolean) => void;
  showSnfFaults: boolean;
  setShowSnfFaults: (v: boolean) => void;

  // ---- acreage polygons (uploaded shapefiles) ----
  // GeoJSON FeatureCollection cached after a fetch from
  // /api/deals/polygons.geojson. Null = not yet loaded.
  dealPolygons: DealPolygonGeoJSON | null;
  setDealPolygons: (fc: DealPolygonGeoJSON | null) => void;
  // Per-shapefile visibility. Keys are source_file names (the uploaded
  // .zip filename, or NO_SOURCE_FILE for legacy rows). Absent or true =
  // visible; the manage modal writes here and the Map tab filters
  // acreage features by it.
  dealVisibility: Record<string, boolean>;
  setDealVisibility: (sourceFile: string, visible: boolean) => void;
  // Bulk show/hide for the modal's select-all / deselect-all controls.
  setDealVisibilityAll: (sourceFiles: string[], visible: boolean) => void;

  // ---- narvi planned-stick overlay ----
  // Dashed planned sticks for a SET of narvi deal_ids, fetched from
  // /api/narvi/deal-sticks. narvi deal_ids are per-DSU (vault_dsu_*),
  // so an engineer's "deal" is many of them — bench toggles span the
  // whole selection. PDP never rides along — the map's own wells
  // layers are the PDP context.
  showNarviSticks: boolean; // master on/off
  setShowNarviSticks: (v: boolean) => void;
  narviDealIds: string[]; // selected narvi deal_ids
  setNarviDealIds: (ids: string[]) => void;
  narviSticks: NarviDealSticks | null; // fetched payload; null = not loaded
  setNarviSticks: (p: NarviDealSticks | null) => void;
  // Per-bench visibility keyed by benchKey(formation) (_b stripped).
  // Absent or true = visible.
  narviBenchVisibility: Record<string, boolean>;
  setNarviBenchVisibility: (key: string, visible: boolean) => void;

  // ---- TC add-wells mode ----
  // Set when the user lands on MapPage via the `#/type-curves/{id}/add-wells`
  // route. Replaces the cohort bar's normal "Add staged → cohort" flow
  // with an "Add N wells to TC: X" button that PATCHes the TC's
  // membership and returns to the workspace. Null in the normal map
  // flow (cohort staging) so existing UX is unaffected.
  tcAddWellsMode: {
    tcId: string;
    tcName: string;
    // Snapshot of the TC's current included_api10s — lets the panel
    // count "wells you're about to add (excluding those already in
    // the TC)" without re-fetching the TC on every selection change.
    existingApi10s: Set<string>;
    // Per-stream membership context (docs/per-stream-membership): which
    // streams are in ratio mode (only those can take stream-only wells)
    // and the wells that already feed one stream only. Drives the
    // "add as water-only" action and the map's stream-only halo.
    ratioStreams: Array<"gas" | "water">;
    streamOnly: { gas: string[]; water: string[] };
  } | null;
  setTcAddWellsMode: (
    mode: {
      tcId: string;
      tcName: string;
      existingApi10s: Set<string>;
      ratioStreams: Array<"gas" | "water">;
      streamOnly: { gas: string[]; water: string[] };
    } | null,
  ) => void;
}

const PDP_HELP_SEEN_KEY = "anduin.pdpHelpSeen";

function pdpHelpSeen(): boolean {
  try {
    return window.localStorage.getItem(PDP_HELP_SEEN_KEY) === "1";
  } catch {
    return false;
  }
}

function markPdpHelpSeen(): void {
  try {
    window.localStorage.setItem(PDP_HELP_SEEN_KEY, "1");
  } catch {
    // storage blocked (private window) — the panel just reopens next visit
  }
}

export const useMapStore = create<MapState>((set) => ({
  currentPage: "map",
  setCurrentPage: (currentPage) => set({ currentPage }),
  fitRequest: null,
  requestFit: (bounds) =>
    set((s) => ({ fitRequest: { bounds, nonce: (s.fitRequest?.nonce ?? 0) + 1 } })),
  pdpDealId: null,
  // A different deal invalidates the well/stream selection.
  setPdpDealId: (pdpDealId) =>
    set({ pdpDealId, pdpSelection: null, pdpSource: null }),
  pdpSource: null,
  setPdpSource: (pdpSource) => set({ pdpSource, pdpSelection: null }),
  pdpSelection: null,
  setPdpSelection: (pdpSelection) => set({ pdpSelection }),
  pdpHelpOpen: !pdpHelpSeen(),
  setPdpHelpOpen: (pdpHelpOpen) => {
    if (!pdpHelpOpen) markPdpHelpSeen();
    set({ pdpHelpOpen });
  },
  forecastApi10s: [],
  // A new forecast batch invalidates any Review-page aggregate
  // snapshot — otherwise a stale typeCurveApi10s from the previous
  // batch would silently override the fresh scope on the TC page.
  // The buildup draft snapshots the same funnel, so it goes with it.
  setForecastApi10s: (forecastApi10s) =>
    set({ forecastApi10s, typeCurveApi10s: null, buildupDraft: null }),
  typeCurveApi10s: null,
  setTypeCurveApi10s: (typeCurveApi10s) => set({ typeCurveApi10s }),
  forecastCutoffMonths: 6,
  setForecastCutoffMonths: (forecastCutoffMonths) =>
    set({ forecastCutoffMonths }),
  forecastTriggerPending: false,
  setForecastTriggerPending: (forecastTriggerPending) =>
    set({ forecastTriggerPending }),
  forecastPartition: null,
  setForecastPartition: (forecastPartition) => set({ forecastPartition }),
  typeCurveTriggerPending: false,
  setTypeCurveTriggerPending: (typeCurveTriggerPending) =>
    set({ typeCurveTriggerPending }),
  typeCurveAgg: null,
  setTypeCurveAgg: (typeCurveAgg) => set({ typeCurveAgg }),
  fitStatus: "idle",
  fitStatusNote: "",
  setFitStatus: (fitStatus) => set({ fitStatus }),
  setFitStatusNote: (fitStatusNote) => set({ fitStatusNote }),
  reviewMapHeight: 420,
  setReviewMapHeight: (reviewMapHeight) => set({ reviewMapHeight }),
  fitJobId: null,
  setFitJobId: (fitJobId) => set({ fitJobId }),
  activeCohortName: null,
  activeCohortDealId: null,
  activeCohortId: null,
  setCohortHandoff: (activeCohortName, activeCohortDealId, activeCohortId) =>
    set({ activeCohortName, activeCohortDealId, activeCohortId }),

  exclusions: new Map<string, ExclusionEntry>(),
  lastUsedReasonCode: "outlier_profile",
  toggleExcluded: (api10) =>
    set((s) => {
      const next = new Map(s.exclusions);
      if (next.has(api10)) next.delete(api10);
      else next.set(api10, { code: s.lastUsedReasonCode, note: "" });
      return { exclusions: next };
    }),
  setExclusionReason: (api10, code, note) =>
    set((s) => {
      const next = new Map(s.exclusions);
      next.set(api10, { code, note });
      return { exclusions: next, lastUsedReasonCode: code };
    }),
  clearExcluded: () => set({ exclusions: new Map<string, ExclusionEntry>() }),
  lastDraw: null,
  setLastDraw: (lastDraw) => set({ lastDraw }),
  buildupDraft: null,
  setBuildupDraft: (buildupDraft) => set({ buildupDraft }),

  filters: DEFAULT_FILTER_SPEC,
  setFormations: (formations) =>
    set((s) => ({ filters: { ...s.filters, formations } })),
  setOperators: (operators) =>
    set((s) => ({ filters: { ...s.filters, operators } })),
  setStatuses: (statuses) =>
    set((s) => ({ filters: { ...s.filters, statuses } })),
  setVintageRange: (start, end) =>
    set((s) => ({
      filters: { ...s.filters, first_prod_start: start, first_prod_end: end },
    })),
  setLateralRange: (min, max) =>
    set((s) => ({
      filters: { ...s.filters, lateral_min_ft: min, lateral_max_ft: max },
    })),
  setSpacingRange: (min, max) =>
    set((s) => ({
      filters: { ...s.filters, spacing_min_ft: min, spacing_max_ft: max },
    })),
  setSpacingIncludeNoNeighbor: (spacing_include_no_neighbor) =>
    set((s) => ({
      filters: { ...s.filters, spacing_include_no_neighbor },
    })),
  setSpacingIncludeNoData: (spacing_include_no_data) =>
    set((s) => ({
      filters: { ...s.filters, spacing_include_no_data },
    })),
  setWellNameContains: (well_name_contains) =>
    set((s) => ({
      filters: { ...s.filters, well_name_contains },
    })),
  setApi10s: (api10s) => set((s) => ({ filters: { ...s.filters, api10s } })),
  setWaterSources: (water_sources) =>
    set((s) => ({ filters: { ...s.filters, water_sources } })),
  setScenarioClasses: (scenario_classes) =>
    set((s) => ({ filters: { ...s.filters, scenario_classes } })),
  setParentBenches: (parent_benches) =>
    set((s) => ({ filters: { ...s.filters, parent_benches } })),
  setParentSide: (parent_side) =>
    set((s) => ({ filters: { ...s.filters, parent_side } })),
  setParentDtvdMax: (parent_dtvd_max_ft) =>
    set((s) => ({ filters: { ...s.filters, parent_dtvd_max_ft } })),
  setParentAgeRange: (parent_age_min_days, parent_age_max_days) =>
    set((s) => ({
      filters: { ...s.filters, parent_age_min_days, parent_age_max_days },
    })),
  resetFilters: () => set({ filters: DEFAULT_FILTER_SPEC }),

  wellColorMode: "formation",
  setWellColorMode: (wellColorMode) => set({ wellColorMode }),

  selectedApi10s: new Set<string>(),
  summary: null,
  setSelection: (api10s, summary) =>
    set({ selectedApi10s: new Set(api10s), summary }),
  toggleApi10: (api10) =>
    set((s) => {
      const next = new Set(s.selectedApi10s);
      if (next.has(api10)) next.delete(api10);
      else next.add(api10);
      return { selectedApi10s: next };
    }),
  clearSelection: () =>
    set({ selectedApi10s: new Set<string>(), summary: null, lastDraw: null }),

  drawMode: "off",
  setDrawMode: (drawMode) => set({ drawMode }),

  showBlocks: false,
  setShowBlocks: (showBlocks) => set({ showBlocks }),
  showSections: false,
  setShowSections: (showSections) => set({ showSections }),
  showWellsticks: true,
  setShowWellsticks: (showWellsticks) => set({ showWellsticks }),
  showBasementFaults: false,
  setShowBasementFaults: (showBasementFaults) => set({ showBasementFaults }),
  showSnfFaults: false,
  setShowSnfFaults: (showSnfFaults) => set({ showSnfFaults }),

  dealPolygons: null,
  setDealPolygons: (dealPolygons) => set({ dealPolygons }),
  dealVisibility: {},
  setDealVisibility: (sourceFile, visible) =>
    set((s) => ({
      dealVisibility: { ...s.dealVisibility, [sourceFile]: visible },
    })),
  setDealVisibilityAll: (sourceFiles, visible) =>
    set((s) => ({
      dealVisibility: {
        ...s.dealVisibility,
        ...Object.fromEntries(sourceFiles.map((f) => [f, visible])),
      },
    })),

  showNarviSticks: false,
  setShowNarviSticks: (showNarviSticks) => set({ showNarviSticks }),
  narviDealIds: [],
  // Changing the selection drops the payload (MapView refetches the new
  // set) but keeps the bench toggles — adding one more vault DSU
  // shouldn't reset a carefully-set bench view. Bench keys absent from
  // the new payload simply stop mattering.
  setNarviDealIds: (narviDealIds) => set({ narviDealIds, narviSticks: null }),
  narviSticks: null,
  setNarviSticks: (narviSticks) => set({ narviSticks }),
  narviBenchVisibility: {},
  setNarviBenchVisibility: (key, visible) =>
    set((s) => ({
      narviBenchVisibility: { ...s.narviBenchVisibility, [key]: visible },
    })),

  tcAddWellsMode: null,
  setTcAddWellsMode: (tcAddWellsMode) => set({ tcAddWellsMode }),
}));

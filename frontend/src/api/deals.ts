// Deal API client. Mirrors app/api/deals.py.
//
// A deal groups type curves so the engineer can export the whole package
// as one Excel workbook (per curve: a metadata sheet + a fitted-forecast
// sheet for oil/gas/water, out to 50 years).

import { apiFetch } from "./auth";
import type { TypeCurveSummary } from "./typeCurves";

export interface DealSummary {
  id: string;
  name: string;
  notes: string | null;
  created_at: string;
  n_curves: number;
}

export interface DealRow {
  id: string;
  name: string;
  notes: string | null;
  created_at: string;
  curves: TypeCurveSummary[];
}

export async function listDeals(): Promise<DealSummary[]> {
  const r = await apiFetch("/api/deals");
  if (!r.ok) throw new Error(`list deals failed: ${r.status}`);
  return (await r.json()) as DealSummary[];
}

export async function getDeal(id: string): Promise<DealRow> {
  const r = await apiFetch(`/api/deals/${id}`);
  if (!r.ok) throw new Error(`fetch deal failed: ${r.status}`);
  return (await r.json()) as DealRow;
}

export async function createDeal(args: {
  name: string;
  notes?: string | null;
}): Promise<DealRow> {
  const r = await apiFetch("/api/deals", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: args.name, notes: args.notes ?? null }),
  });
  if (!r.ok) {
    // 409 on duplicate name — surface the server's detail so the user
    // sees "deal name already exists" rather than a bare status code.
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`create deal failed: ${detail}`);
  }
  return (await r.json()) as DealRow;
}

export async function patchDeal(
  id: string,
  body: { name?: string; notes?: string | null },
): Promise<DealRow> {
  const r = await apiFetch(`/api/deals/${id}`, {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`patch deal failed: ${detail}`);
  }
  return (await r.json()) as DealRow;
}

export async function deleteDeal(id: string): Promise<void> {
  const r = await apiFetch(`/api/deals/${id}`, { method: "DELETE" });
  if (!r.ok && r.status !== 204) {
    throw new Error(`delete deal failed: ${r.status}`);
  }
}

// xlsx export — same blob-download trick as downloadTypeCurveExport,
// because <a download> can't attach the bearer token.
export async function downloadDealExport(
  id: string,
  filename = "deal.xlsx",
): Promise<void> {
  const r = await apiFetch(`/api/deals/${id}/export.xlsx`);
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`export deal failed: ${detail}`);
  }
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function safeDetail(r: Response): Promise<string | null> {
  try {
    const body = (await r.json()) as { detail?: string };
    return body.detail ?? null;
  } catch {
    return null;
  }
}

// ---------------- Blue Ox curve-drop config (one deal = one workbook) --------

export type BlueOxLevel = "P10" | "P25" | "P75" | "P90";
// PUD = proven undeveloped (scheduled/valued); UPSIDE = non-proven,
// carried unscheduled. Same vocabulary as the per-well handoff
// category. (Legacy "RES" is coerced to UPSIDE server-side.)
export type BlueOxCategory = "PUD" | "UPSIDE";

// One narvi scenario reference (a scenario ≈ one DSU).
export interface BlueOxScenarioRef {
  deal_id: string;
  scenario_id: string;
}

export interface BlueOxZoneSpec {
  type_curve_id: string;
  // adopted verbatim by Blue Ox as the zone identifier (<= 26 chars,
  // stable across re-drops); null defaults to the curve name server-side
  zone_name: string | null;
  reserve_category: BlueOxCategory;
  // narvi formation_blueox bench codes whose wells belong to this zone.
  // Benches must be disjoint across zones WITHIN OVERLAPPING SCENARIO
  // SCOPE — two zones may claim one bench when their scopes are disjoint.
  benches: string[];
  // Scenario scope: null/absent/[] = ALL selected scenarios (legacy
  // behavior). Otherwise the subset of narvi_selections this zone's
  // benches capture — the geographic grain for same-bench west/east
  // curve splits on wide deals.
  scenario_scope?: BlueOxScenarioRef[] | null;
  // v2 (.gpkg) only: the curve's ONE canonical bench — needed only when
  // `benches` spans more than one (map/blueoxV2.ts canonicalBench).
  bench?: string | null;
}

export interface BlueOxNarviSelection {
  deal_id: string;
  scenario_id: string;
  pinned_updated_at?: string | null; // stamped server-side on save
  // v2 (.gpkg) only: Land's unit_id (U-…) typed by hand for a unit whose
  // outline does not match Land's units layer. Normally absent.
  unit_id?: string | null;
}

export interface BlueOxConfig {
  codename: string;
  curve_months: number;
  levels: BlueOxLevel[];
  prepared_by: string;
  zones: BlueOxZoneSpec[];
  narvi_selections: BlueOxNarviSelection[];
  exclude_benches: string[];
}

export interface BlueOxScenarioStatus {
  deal_id: string;
  scenario_id: string;
  pinned_updated_at: string | null;
  current_updated_at: string | null;
  stale: boolean;
}

export interface BlueOxConfigResponse {
  config: BlueOxConfig | null;
  narvi_status: BlueOxScenarioStatus[];
}

export interface NarviBenchCount {
  formation: string | null; // formation_blueox bench code
  category: string; // PDP / PUD / UPSIDE
  n: number;
}

export interface NarviScenario {
  deal_id: string;
  scenario_id: string;
  name: string | null;
  well_type: string;
  total_wells: number | null;
  total_completed_ft: number | null;
  updated_at: string;
  // per-bench well counts by handoff class — the pre-export surface for
  // confirming zone categories and bench coverage
  breakdown: NarviBenchCount[];
}

export async function getBlueOxConfig(dealId: string): Promise<BlueOxConfigResponse> {
  const r = await apiFetch(`/api/deals/${dealId}/blueox-config`);
  if (!r.ok) throw new Error(`fetch blue ox config failed: ${r.status}`);
  return (await r.json()) as BlueOxConfigResponse;
}

export async function putBlueOxConfig(
  dealId: string,
  cfg: BlueOxConfig,
): Promise<BlueOxConfigResponse> {
  const r = await apiFetch(`/api/deals/${dealId}/blueox-config`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(cfg),
  });
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`save blue ox config failed: ${detail}`);
  }
  return (await r.json()) as BlueOxConfigResponse;
}

export async function listNarviScenarios(): Promise<NarviScenario[]> {
  const r = await apiFetch("/api/narvi/scenarios");
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`narvi scenario listing failed: ${detail}`);
  }
  return (await r.json()) as NarviScenario[];
}

// ---------------- deal dossier (working discussion deck) ----------------

export interface DossierManifest {
  scenarios: Array<{ title: string; subtitle: string }>;
  curves: Array<{ type_curve_id: string }>;
  // TC-vs-Novi comparison slides (one per zone with sticks); files
  // named n{i}_figure. Optional — older callers omit it.
  comparisons?: Array<{ title: string; subtitle: string }>;
  // Type-curve split maps, one per formation taking > 1 curve (full-width,
  // files x{i}_map), and per-zone curve support slides (z{i}_map + z{i}_zoom).
  splits?: Array<{ title: string; subtitle: string }>;
  supports?: Array<{ title: string; subtitle: string }>;
}

// ---------------- TC-vs-Novi comparison (dossier figure data) ----------------

export interface NoviComparisonZone {
  zone_name: string;
  type_curve_id: string;
  n_sticks: number;
  n_self: number;
  n_neighborhood: number;
  n_pud: number;
  n_res: number;
  n_wells_no_set: number;
  radius_m: number;
  // per-basin since 2026-07-30 (delaware 0.25 / midland 0.40)
  lateral_tol: number;
  low_n: boolean;
  stale_vintage: boolean;
  tc_risked: boolean;
  intel_vintage: string | null;
  step_days: number;
  // median Novi ML per-day rates per 1,000 ft, IP-aligned 30-day grid
  oil_rate: number[];
  gas_rate: number[];
  water_rate: number[];
  // previous-vintage overlay: the persisted drop-time stick set plotted
  // against its OWN (superseded) vintage; null/empty when every
  // contributing set was saved under the current vintage
  prev_intel_vintage: string | null;
  prev_n_sticks: number;
  prev_oil_rate: number[];
  prev_gas_rate: number[];
  prev_water_rate: number[];
}

export async function fetchNoviComparison(
  dealId: string,
): Promise<NoviComparisonZone[]> {
  const r = await apiFetch(`/api/deals/${dealId}/novi-comparison`);
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`novi comparison fetch failed: ${detail}`);
  }
  const body = (await r.json()) as { zones: NoviComparisonZone[] };
  return body.zones;
}

// ---------------- dossier zone summary (deck's opening slide) ----------------

// One planned stick routed to a zone (PDP context excluded); legs are
// [heel_lon, heel_lat, toe_lon, toe_lat] per producing leg.
export interface DossierStick {
  well_name: string;
  formation: string | null;
  category: string; // PUD | UPSIDE (handoff category)
  scenario_ref: string; // "<deal_id>/<scenario_id>"
  completed_lateral_ft: number | null;
  target_tvd_ft: number | null;
  legs_lonlat: number[][];
}

// One well that builds the zone's curve: wellstick + anduin's resolved
// per-well oil EUR/ft (override -> global, raw 50-yr, unrisked — the
// /well-stats number).
export interface DossierCohortWell {
  api10: string;
  name: string | null;
  lateral_ft: number | null;
  oil_eur_per_ft: number | null;
  coords: number[][];
}

export interface DossierStreamSummary {
  eur_per_1000ft: number | null; // risked P50, raw 50-yr
  qi_per_1000ft: number | null;
  di_nominal: number | null; // per year
  di_effective: number | null; // 1-yr secant, 0-1
  b: number | null;
  risk_mult: number;
  novi_eur_per_1000ft: number | null;
  tc_vs_novi: number | null; // TC / Novi - 1
  gap_flag: boolean;
}

export interface DossierZone {
  zone_name: string;
  type_curve_id: string;
  curve_name: string;
  reserve_category: string;
  benches: string[];
  n_sticks: number;
  n_pud: number;
  n_upside: number;
  n_scenarios: number;
  planned_lateral_ft_median: number | null;
  streams: Record<"oil" | "gas", DossierStreamSummary>;
  qc: {
    n_wells: number;
    n_overridden: number;
    at_bound: Record<string, number>;
    missing: Record<string, number>;
  };
  novi_n_sticks: number;
  novi_low_n: boolean;
  novi_stale: boolean;
  novi_error: string | null;
  flags: string[];
  // pre-formatted row, same strings as the deck's summary slide
  cells: string[];
  sticks: DossierStick[];
  cohort: DossierCohortWell[];
}

// One curve's well table (deck: before its Oil/Gas/Water slides); cells
// pre-formatted server-side, nearest the planned sticks first.
// Buildup funnel as saved (degraded = provenance not captured).
export interface DossierFunnel {
  degraded: boolean;
  rows: string[][]; // stage, description, culled, remaining
  criteria: string[][]; // [label, value]
}

export interface DossierCurveTable {
  type_curve_id: string;
  curve_name: string;
  zones: string[];
  rows: string[][];
  funnel: DossierFunnel | null;
}

export interface DossierLateralRow {
  cells: string[];
  extrapolated: boolean;
  thin: boolean;
}

export interface DossierZonesResponse {
  headers: string[];
  note: string;
  zones: DossierZone[];
  cohort_headers: string[];
  cohort_note: string;
  curve_tables: DossierCurveTable[];
  lateral_headers: string[];
  lateral_note: string;
  lateral_rows: DossierLateralRow[];
}

export async function fetchDossierZones(dealId: string): Promise<DossierZonesResponse> {
  const r = await apiFetch(`/api/deals/${dealId}/dossier-zones`);
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`dossier zone summary fetch failed: ${detail}`);
  }
  return (await r.json()) as DossierZonesResponse;
}

// POSTs the manifest + client-captured panel PNGs; file names must
// match the backend's convention (s{i}_map / s{i}_gunbarrel and
// c{i}_rate_{stream} / c{i}_cum_{stream} / c{i}_map).
export async function exportDealDossierPptx(
  dealId: string,
  manifest: DossierManifest,
  files: Record<string, Blob>,
): Promise<string> {
  const fd = new FormData();
  fd.append("manifest", JSON.stringify(manifest));
  for (const [name, blob] of Object.entries(files)) {
    fd.append(name, blob, `${name}.png`);
  }
  const r = await apiFetch(`/api/deals/${dealId}/dossier.pptx`, {
    method: "POST",
    body: fd,
  });
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`dossier export failed: ${detail}`);
  }
  const cd = r.headers.get("content-disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(cd)?.[1] ?? "deal_dossier.pptx";
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  return filename;
}

// Thrown when the export refuses because a pinned narvi scenario was
// re-saved since the config was pinned; the caller may confirm and
// retry with allowStale.
export class BlueOxStaleError extends Error {}

export async function downloadBlueOxExport(
  dealId: string,
  opts: { allowStale?: boolean } = {},
): Promise<string> {
  const qs = opts.allowStale ? "?allow_stale=true" : "";
  const r = await apiFetch(`/api/deals/${dealId}/blueox-export.xlsx${qs}`, {
    method: "POST",
  });
  if (r.status === 409) {
    throw new BlueOxStaleError((await safeDetail(r)) ?? "narvi scenarios changed");
  }
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`blue ox export failed: ${detail}`);
  }
  // filename comes from Content-Disposition (<codename>_curves_<date>.xlsx)
  const cd = r.headers.get("content-disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(cd)?.[1] ?? "blueox_curves.xlsx";
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  return filename;
}

// "Notify Blue Ox" — #eng-updates drop notice for the deal's LATEST
// logged export (backend: GET/POST /api/deals/{id}/blueox-notify).
export interface BlueOxNotifyDraft {
  configured: boolean;
  export_id: string | null;
  filename: string | null;
  exported_at: string | null;
  supersedes: string | null;
  codename: string | null;
  body: string | null;
  blocked: string | null;
}

export async function getBlueOxNotifyDraft(dealId: string): Promise<BlueOxNotifyDraft> {
  const r = await apiFetch(`/api/deals/${dealId}/blueox-notify`);
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`notify draft failed: ${detail}`);
  }
  return (await r.json()) as BlueOxNotifyDraft;
}

export async function postBlueOxNotify(
  dealId: string,
  args: { export_id: string; codename: string; body: string; filed_in_deal_folder: boolean },
): Promise<{ text: string; notified_at: string }> {
  const r = await apiFetch(`/api/deals/${dealId}/blueox-notify`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(args),
  });
  if (!r.ok) {
    const detail = (await safeDetail(r)) ?? `${r.status}`;
    throw new Error(`notify failed: ${detail}`);
  }
  return (await r.json()) as { text: string; notified_at: string };
}

// ---------------- Blue Ox v2 handoff (<Deal>_land.gpkg -> <Deal>_eng.gpkg) --

// Land's package stored on the deal (one per deal; an upload replaces it).
export interface LandPackageStatus {
  present: boolean;
  filename: string | null;
  sha256: string | null;
  uploaded_at: string | null;
  uploaded_by: string | null;
  n_units: number | null;
  units_by_basin: Record<string, number>;
  deal_codename: string | null;
  as_of_date: string | null;
  schema_version: string | null;
  n_well_interest_wells: number | null;
}

// One selected narvi scenario against Land's units layer.
export interface BlueOxUnitRow {
  deal_id: string;
  scenario_id: string;
  unit_id: string | null;
  unit_label: string | null;
  basin: string | null;
  overlap: number | null; // outline intersection-over-union, 0..1
  stated: boolean;
  problem: string | null;
  candidates: { unit_id: string; overlap: number }[];
}

// The deal's PDP-tab forecasts, as the v2 file would carry them.
export interface BlueOxPdpStatus {
  n_wells: number;
  n_streams: number;
  n_locked: number;
  data_through: string | null;
  vdr_id: string | null;
  // forecast from public monthly data (wells with no daily forecast)
  n_monthly_wells: number;
  n_monthly_skipped: number;
  monthly_data_through: string | null;
  // review state of the monthly wells (PDP tab, monthly source)
  n_monthly_signed: number;
  n_monthly_manual: number;
  n_monthly_excluded: number;
  // DUC interest wells, and how many have a type curve assigned
  n_ducs: number;
  n_ducs_assigned: number;
}

// A DUC interest well against the saved drop (GET /deals/{id}/blueox-ducs).
export interface DucAssignment {
  zone_name: string;
  producing_lateral_ft: number;
  drilled_lateral_ft: number;
  til_month: string | null;
}

export interface BlueOxDucRow {
  api10: string;
  well_name: string | null;
  operator: string | null;
  basin: string | null;
  bench: string | null;
  lateral_ft: number | null;
  tvd_ft: number | null;
  nri: number | null;
  wi: number | null;
  unit_id: string | null;
  unit_overlap: number | null;
  zones: { zone_name: string; in_unit: boolean }[];
  suggested_zone: string | null;
  planned_same_bench_in_unit: number;
  assignment: DucAssignment | null;
  problem: string | null;
}

async function ducDetail(r: Response, what: string): Promise<never> {
  let msg = `${r.status}`;
  try {
    const body = (await r.json()) as { detail?: unknown };
    if (typeof body.detail === "string") msg = body.detail;
  } catch {
    /* keep the status */
  }
  throw new Error(`${what} failed: ${msg}`);
}

export async function getBlueOxDucs(dealId: string): Promise<BlueOxDucRow[]> {
  const r = await apiFetch(`/api/deals/${dealId}/blueox-ducs`);
  if (!r.ok) return ducDetail(r, "read DUCs");
  return (await r.json()) as BlueOxDucRow[];
}

// zone_name null clears the assignment.
export async function putPdpDuc(
  dealId: string,
  api10: string,
  body:
    | { zone_name: null }
    | {
        zone_name: string;
        producing_lateral_ft: number;
        drilled_lateral_ft: number;
        til_month: string | null;
      },
): Promise<void> {
  const r = await apiFetch(`/api/deals/${dealId}/pdp/monthly/ducs/${api10}`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) return ducDetail(r, `assign DUC ${api10}`);
}

// PDP from public monthly production (deals with no seller data room).
// One row per well in Land's well_interests, largest net oil rate first.
export interface PdpMonthlyRow {
  api10: string;
  well_name: string | null;
  operator: string | null;
  basin: string | null;
  bench: string | null;
  status: "producing" | "shut_in" | "inactive" | "skipped";
  skip_reason: string | null;
  data_through: string | null;
  nri: number | null;
  wi: number | null;
  oil_rate: number | null; // trailing 6-month calendar-day rate, bbl/d gross
  net_oil_rate: number;
  oil_anchor: number | null; // reported / fitted over the trailing 6 months
  gas_anchor: number | null;
  oil_di: number | null; // NOMINAL per year
  oil_b: number | null;
  remaining_oil: number | null;
  remaining_gas: number | null;
  has_water: boolean;
  flags: string[];
}

export interface PdpMonthlySummary {
  n_wells: number;
  n_forecast: number;
  by_status: Record<string, number>;
  skip_reasons: Record<string, number>;
  net_oil_rate: number;
  gross_oil_rate: number;
  top100_net_share: number | null;
  median_oil_anchor: number | null;
  n_anchor_flagged: number;
  data_through: string | null;
}

export async function getPdpMonthly(
  dealId: string,
): Promise<{ summary: PdpMonthlySummary; rows: PdpMonthlyRow[] }> {
  const r = await apiFetch(`/api/deals/${dealId}/pdp/monthly`);
  if (!r.ok) throw new Error(`monthly PDP table failed: ${(await safeDetail(r)) ?? r.status}`);
  return (await r.json()) as { summary: PdpMonthlySummary; rows: PdpMonthlyRow[] };
}

export async function runPdpMonthly(dealId: string): Promise<void> {
  const r = await apiFetch(`/api/deals/${dealId}/pdp/monthly/run`, { method: "POST" });
  if (!r.ok) throw new Error(`monthly PDP run failed: ${(await safeDetail(r)) ?? r.status}`);
}

export interface BlueOxUnitsResponse {
  land_package: LandPackageStatus;
  pdp: BlueOxPdpStatus;
  units: BlueOxUnitRow[];
  zones: { zone_name: string | null; bench: string | null; problem: string | null }[];
  ready: boolean;
}

// The v2 keys the SAVED config resolves to (read-only review).
export async function getBlueOxUnits(dealId: string): Promise<BlueOxUnitsResponse> {
  const r = await apiFetch(`/api/deals/${dealId}/blueox-units`);
  if (!r.ok) {
    throw new Error(`unit review failed: ${(await safeDetail(r)) ?? r.status}`);
  }
  return (await r.json()) as BlueOxUnitsResponse;
}

export async function putLandPackage(dealId: string, file: File): Promise<LandPackageStatus> {
  const fd = new FormData();
  fd.append("file", file, file.name);
  const r = await apiFetch(`/api/deals/${dealId}/land-package`, { method: "PUT", body: fd });
  if (!r.ok) {
    throw new Error(`Land package refused: ${(await safeDetail(r)) ?? r.status}`);
  }
  return (await r.json()) as LandPackageStatus;
}

export async function downloadBlueOxGpkg(
  dealId: string,
  opts: { allowStale?: boolean; includePdp?: boolean } = {},
): Promise<string> {
  const params = new URLSearchParams();
  if (opts.allowStale) params.set("allow_stale", "true");
  if (opts.includePdp) params.set("include_pdp", "true");
  const qs = params.size > 0 ? `?${params.toString()}` : "";
  const r = await apiFetch(`/api/deals/${dealId}/blueox-export.gpkg${qs}`, {
    method: "POST",
  });
  if (r.status === 409) {
    throw new BlueOxStaleError((await safeDetail(r)) ?? "narvi scenarios changed");
  }
  if (!r.ok) {
    throw new Error(`blue ox .gpkg export failed: ${(await safeDetail(r)) ?? r.status}`);
  }
  const cd = r.headers.get("content-disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(cd)?.[1] ?? "deal_eng.gpkg";
  const blob = await r.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  return filename;
}

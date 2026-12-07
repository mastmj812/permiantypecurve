// Blue Ox curve-drop configuration for one deal — the assignment
// surface: one anduin deal = one Blue Ox codename = one governing
// workbook. The engineer picks the zones (type curves — cross-deal
// allowed), maps narvi benches into them, selects the narvi scenarios
// whose inventory feeds the drop, and sets the kickoff params. Save
// persists to deals.blueox_config (narvi selections are pinned
// server-side for staleness detection); Export runs the SAVED config.

import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";

import {
  type BlueOxCategory,
  type BlueOxConfig,
  type BlueOxLevel,
  type BlueOxScenarioRef,
  type BlueOxScenarioStatus,
  BlueOxStaleError,
  type BlueOxUnitsResponse,
  type DealSummary,
  type NarviScenario,
  type PdpMonthlyRow,
  type PdpMonthlySummary,
  downloadBlueOxExport,
  downloadBlueOxGpkg,
  getBlueOxConfig,
  getBlueOxUnits,
  getPdpMonthly,
  listNarviScenarios,
  putBlueOxConfig,
  putLandPackage,
  runPdpMonthly,
} from "../api/deals";
import { BlueOxDucTable } from "./BlueOxDucTable";
import { type TypeCurveSummary, listTypeCurves } from "../api/typeCurves";
import { defaultZoneName, zoneNameError } from "../api/zoneName";
import {
  danglingScopeRefs,
  dropScopeRef,
  liveScopeRefs,
  pruneZoneScopes,
} from "../map/blueoxScope";
import { canonicalBench, effectiveDecline } from "../map/blueoxV2";
import { codeRank } from "../map/formations";
import { scenarioMatches, searchTerms } from "../map/scenarioSearch";
import { BlueOxNotifyPanel } from "./BlueOxNotifyPanel";

const ALL_LEVELS: BlueOxLevel[] = ["P10", "P25", "P75", "P90"];

// Stratigraphic rank of a zone = its shallowest bench (a WCA_1+WCA_2
// zone ranks as WCA_1); zones with no benches sink to the bottom.
const zoneRank = (z: { benches: string[] }): number =>
  z.benches.length > 0
    ? Math.min(...z.benches.map(codeRank))
    : Number.MAX_SAFE_INTEGER;

// Map key for a (deal_id, scenario_id) pair. Both are dealIdFor-style
// slugs ([a-z0-9_]), so "/" cannot collide — and it matches how the
// pair is displayed everywhere else.
const pairKey = (dealId: string, scenarioId: string) => `${dealId}/${scenarioId}`;

const sameRef = (a: BlueOxScenarioRef, b: BlueOxScenarioRef) =>
  a.deal_id === b.deal_id && a.scenario_id === b.scenario_id;

// Does this zone's scope cover the scenario? Empty/absent scope = ALL
// selected scenarios (the legacy behavior). Mirrors the backend's
// routing semantics in _fetch_narvi_by_zone.
const scopeCovers = (
  scope: BlueOxScenarioRef[] | null | undefined,
  ref: BlueOxScenarioRef,
) => !scope || scope.length === 0 || scope.some((r) => sameRef(r, ref));

// "PUD WCA_1×3, WCA_2×2 · UPSIDE 3BSSD×4 · PDP×12" — what a scenario
// actually contains, so the zone categories and bench list can be
// eyeballed against it before export.
function breakdownText(s: NarviScenario): string {
  const parts: string[] = [];
  for (const cat of ["PUD", "UPSIDE"] as const) {
    const cells = s.breakdown.filter((b) => b.category === cat);
    if (cells.length > 0) {
      parts.push(
        `${cat} ${cells.map((b) => `${b.formation ?? "(no bench)"}×${b.n}`).join(", ")}`,
      );
    }
  }
  const pdp = s.breakdown
    .filter((b) => b.category === "PDP")
    .reduce((acc, b) => acc + b.n, 0);
  if (pdp > 0) parts.push(`PDP×${pdp}`);
  if (parts.length === 0) return `${s.total_wells ?? "?"} wells`;
  return parts.join(" · ");
}

function emptyConfig(dealName: string): BlueOxConfig {
  return {
    codename: dealName.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, ""),
    curve_months: 360,
    levels: [...ALL_LEVELS],
    prepared_by: "",
    zones: [],
    narvi_selections: [],
    exclude_benches: [],
  };
}

interface Props {
  deal: DealSummary;
  onClose: () => void;
}

export function BlueOxDropModal({ deal, onClose }: Props) {
  const [cfg, setCfg] = useState<BlueOxConfig | null>(null);
  const [narviStatus, setNarviStatus] = useState<BlueOxScenarioStatus[]>([]);
  const [curves, setCurves] = useState<TypeCurveSummary[]>([]);
  const [scenarios, setScenarios] = useState<NarviScenario[]>([]);
  const [scenariosLoaded, setScenariosLoaded] = useState(false);
  const [scenarioError, setScenarioError] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState<"load" | "save" | "export" | "gpkg" | "land" | "pdpm" | null>("load");
  // v2 (.gpkg) review: Land package on the deal + the Land unit each
  // SAVED selection resolves to. A warehouse round-trip, loaded apart
  // from the form; reloaded after a save and after a Land upload.
  const [v2, setV2] = useState<BlueOxUnitsResponse | null>(null);
  const [v2Error, setV2Error] = useState<string | null>(null);
  // Carry the PDP tab's forecasts as valued PDP rows. null = not chosen
  // yet: follows the default (on only when every well-stream is locked).
  const [includePdp, setIncludePdp] = useState<boolean | null>(null);
  // Monthly PDP review table (loaded on demand; null = not opened).
  const [pdpm, setPdpm] = useState<{ summary: PdpMonthlySummary; rows: PdpMonthlyRow[] } | null>(null);
  // DUC curve-assignment table (v2 section), opened on demand.
  const [ducsOpen, setDucsOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Zone index whose scenario-scope picker is expanded (null = none).
  const [scopeOpen, setScopeOpen] = useState<number | null>(null);
  // "Notify Blue Ox" panel: open flag + reload key bumped per export.
  const [notifyOpen, setNotifyOpen] = useState(false);
  const [notifyKey, setNotifyKey] = useState(0);
  // narvi scenario list filter: free text + "selected only".
  const [scenarioQuery, setScenarioQuery] = useState("");
  const [selectedOnly, setSelectedOnly] = useState(false);

  useEffect(() => {
    let alive = true;
    void (async () => {
      try {
        const [cfgResp, curveList] = await Promise.all([
          getBlueOxConfig(deal.id),
          listTypeCurves(),
        ]);
        if (!alive) return;
        setCfg(cfgResp.config ?? emptyConfig(deal.name));
        setNarviStatus(cfgResp.narvi_status);
        setCurves(curveList);
      } catch (e) {
        if (alive) setError(String(e));
      } finally {
        if (alive) setBusy(null);
      }
      // narvi listing is a warehouse round-trip — load it separately so
      // a slow/unreachable warehouse doesn't block the config form.
      try {
        const s = await listNarviScenarios();
        if (alive) {
          setScenarios(s);
          setScenariosLoaded(true);
        }
      } catch (e) {
        if (alive) setScenarioError(String(e));
      }
      try {
        const u = await getBlueOxUnits(deal.id);
        if (alive) setV2(u);
      } catch (e) {
        if (alive) setV2Error(String(e));
      }
    })();
    return () => {
      alive = false;
    };
  }, [deal.id, deal.name]);

  const staleByKey = useMemo(() => {
    const m = new Map<string, BlueOxScenarioStatus>();
    for (const s of narviStatus) m.set(pairKey(s.deal_id, s.scenario_id), s);
    return m;
  }, [narviStatus]);

  const curveById = useMemo(() => {
    const m = new Map<string, TypeCurveSummary>();
    for (const c of curves) m.set(c.id, c);
    return m;
  }, [curves]);

  if (!cfg) {
    return createPortal(
      <div className="modal-backdrop" onClick={onClose}>
        <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 980 }}>
          <header className="modal-header">
            <strong>Blue Ox drop — {deal.name}</strong>
            <button type="button" className="link-btn" onClick={onClose}>close</button>
          </header>
          <div className="modal-body">
            {error ? <div className="alert alert-error">{error}</div> : <p className="muted">loading…</p>}
          </div>
        </div>
      </div>,
      document.body,
    );
  }

  const edit = (patch: Partial<BlueOxConfig>) => {
    setCfg({ ...cfg, ...patch });
    setDirty(true);
    setNotice(null);
  };

  const reloadV2 = async () => {
    try {
      setV2(await getBlueOxUnits(deal.id));
      setV2Error(null);
    } catch (e) {
      setV2Error(String(e));
    }
  };

  const onSave = async () => {
    setBusy("save");
    setError(null);
    try {
      const resp = await putBlueOxConfig(deal.id, cfg);
      setCfg(resp.config ?? cfg);
      setNarviStatus(resp.narvi_status);
      setDirty(false);
      setNotice("config saved — narvi selections pinned");
      await reloadV2();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  const onLandFile = async (file: File) => {
    setBusy("land");
    setError(null);
    try {
      const st = await putLandPackage(deal.id, file);
      setNotice(`stored ${st.filename ?? file.name} — ${st.n_units ?? 0} Land units`);
      await reloadV2();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  const loadPdpMonthly = async () => {
    try {
      setPdpm(await getPdpMonthly(deal.id));
    } catch (e) {
      setError(String(e));
    }
  };

  const onRunPdpMonthly = async () => {
    setBusy("pdpm");
    setError(null);
    try {
      await runPdpMonthly(deal.id);
      await Promise.all([reloadV2(), loadPdpMonthly()]);
      setNotice("monthly PDP forecast run — review the table before including it");
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  const onExportGpkg = async (allowStale = false) => {
    setBusy("gpkg");
    setError(null);
    try {
      const filename = await downloadBlueOxGpkg(deal.id, { allowStale, includePdp: withPdp });
      setNotice(
        `exported ${filename} (v2${withPdp ? `, ${pdpTotal} PDP forecasts` : ", no PDP forecasts"})`
        + " — not logged for Notify; the workbook stays the governing drop",
      );
    } catch (e) {
      if (e instanceof BlueOxStaleError) {
        const go = window.confirm(
          `${e.message}\n\nExport anyway with the CURRENT narvi inventory?`,
        );
        if (go) {
          await onExportGpkg(true);
          return;
        }
      } else {
        setError(String(e));
      }
    } finally {
      setBusy(null);
    }
  };

  const onExport = async (allowStale = false) => {
    setBusy("export");
    setError(null);
    try {
      const filename = await downloadBlueOxExport(deal.id, { allowStale });
      setNotice(`exported ${filename} — file it in the Deal Folder, then Notify Blue Ox`);
      setNotifyKey((k) => k + 1);
    } catch (e) {
      if (e instanceof BlueOxStaleError) {
        const go = window.confirm(
          `${e.message}\n\nExport anyway with the CURRENT narvi inventory?`,
        );
        if (go) {
          await onExport(true);
          return;
        }
      } else {
        setError(String(e));
      }
    } finally {
      setBusy(null);
    }
  };

  const toggleLevel = (lv: BlueOxLevel) =>
    edit({
      levels: cfg.levels.includes(lv)
        ? cfg.levels.filter((x) => x !== lv)
        : [...ALL_LEVELS.filter((x) => cfg.levels.includes(x) || x === lv)],
    });

  // Default each zone's category to the declaration carried by its
  // narvi wells: majority PUD vs UPSIDE across the zone's benches in
  // the selected scenarios COVERED BY ITS SCOPE (tie -> PUD). Runs on
  // scenario/bench/scope edits only — a manual dropdown pick sticks
  // until the data changes.
  const deriveZoneCategories = (next: BlueOxConfig): BlueOxConfig => {
    const selected = scenarios.filter((s) =>
      next.narvi_selections.some(
        (x) => x.deal_id === s.deal_id && x.scenario_id === s.scenario_id,
      ),
    );
    if (selected.length === 0) return next;
    const zones = next.zones.map((z) => {
      let pud = 0;
      let upside = 0;
      for (const s of selected) {
        if (!scopeCovers(z.scenario_scope, s)) continue;
        for (const b of s.breakdown) {
          if (!b.formation || !z.benches.includes(b.formation)) continue;
          if (b.category === "PUD") pud += b.n;
          else if (b.category === "UPSIDE") upside += b.n;
        }
      }
      if (pud + upside === 0) return z; // no signal — leave as picked
      const cat: BlueOxCategory = pud >= upside ? "PUD" : "UPSIDE";
      return cat === z.reserve_category ? z : { ...z, reserve_category: cat };
    });
    return { ...next, zones };
  };

  // Planned-well count a zone captures under its current benches +
  // scope — the pre-export sanity number for a west/east split.
  const zoneWellCount = (z: BlueOxConfig["zones"][number]): number => {
    let n = 0;
    for (const s of scenarios) {
      const isSelected = cfg?.narvi_selections.some(
        (x) => x.deal_id === s.deal_id && x.scenario_id === s.scenario_id,
      );
      if (!isSelected || !scopeCovers(z.scenario_scope, s)) continue;
      for (const b of s.breakdown) {
        if (b.category === "PDP") continue;
        if (b.formation && z.benches.includes(b.formation)) n += b.n;
      }
    }
    return n;
  };

  // Pair-shaped so PHANTOM selections (pinned pairs whose narvi
  // scenario no longer exists) can be untoggled too — they have no
  // NarviScenario row to pass. Deselecting prunes the pair from zone
  // scopes; a zone left with no live ref keeps its dangling refs and
  // blocks save until re-scoped — never nulled to "all" (blueoxScope.ts).
  const toggleScenario = (s: Pick<NarviScenario, "deal_id" | "scenario_id">) => {
    const has = cfg.narvi_selections.some(
      (x) => x.deal_id === s.deal_id && x.scenario_id === s.scenario_id,
    );
    const narviSelections = has
      ? cfg.narvi_selections.filter(
          (x) => !(x.deal_id === s.deal_id && x.scenario_id === s.scenario_id),
        )
      : [...cfg.narvi_selections, { deal_id: s.deal_id, scenario_id: s.scenario_id }];
    edit(
      deriveZoneCategories({
        ...cfg,
        narvi_selections: narviSelections,
        zones: pruneZoneScopes(cfg.zones, narviSelections),
      }),
    );
  };

  // Pinned selections whose (deal_id, scenario_id) matches no current
  // narvi scenario — the scenario was deleted or re-saved under a
  // different deal. They'd otherwise be INVISIBLE (the list renders
  // only live rows) while still failing every config save with
  // "narvi scenarios not found". Rendered as red rows at the TOP of the
  // scenario list, outside its filter (RIP Harambe 2026-10-29: at the
  // bottom of the full list nobody found them), so the engineer can
  // drop them. Gated on scenariosLoaded: an
  // unloaded/unreachable list proves nothing missing.
  const phantoms = scenariosLoaded
    ? cfg.narvi_selections.filter(
        (x) =>
          !scenarios.some(
            (s) => s.deal_id === x.deal_id && s.scenario_id === x.scenario_id,
          ),
      )
    : [];

  // Live rows the list shows under the filter. Phantoms bypass it —
  // they block every save, so they always render, pinned at the top.
  const terms = searchTerms(scenarioQuery);
  const visibleScenarios = scenarios.filter(
    (s) =>
      scenarioMatches(s, terms) &&
      (!selectedOnly ||
        cfg.narvi_selections.some(
          (x) => x.deal_id === s.deal_id && x.scenario_id === s.scenario_id,
        )),
  );

  const setZone =(i: number, patch: Partial<BlueOxConfig["zones"][number]>) =>
    edit({ zones: cfg.zones.map((z, j) => (j === i ? { ...z, ...patch } : z)) });

  // Toggle one scenario in a zone's scope. An UNSCOPED zone implicitly
  // covers every selection, so unchecking a box there materializes
  // "all minus this one" (not "only this one"). A scope that grows back
  // to the full selection set — or empties — stores null (= all), so
  // the config round-trips the legacy shape. Works on the LIVE refs
  // only: a dangling-only scope starts from nothing checked (not from
  // "all"), and any explicit toggle sheds the dangling refs.
  const toggleZoneScope = (zi: number, ref: BlueOxScenarioRef) => {
    const z = cfg.zones[zi];
    if (!z) return;
    const cur: BlueOxScenarioRef[] = z.scenario_scope?.length
      ? liveScopeRefs(z, cfg.narvi_selections)
      : cfg.narvi_selections.map((s) => ({
          deal_id: s.deal_id,
          scenario_id: s.scenario_id,
        }));
    const nextScope = cur.some((r) => sameRef(r, ref))
      ? cur.filter((r) => !sameRef(r, ref))
      : [...cur, { deal_id: ref.deal_id, scenario_id: ref.scenario_id }];
    const coversAll =
      nextScope.length === cfg.narvi_selections.length || nextScope.length === 0;
    edit(
      deriveZoneCategories({
        ...cfg,
        zones: cfg.zones.map((zz, j) =>
          j === zi ? { ...zz, scenario_scope: coversAll ? null : nextScope } : zz,
        ),
      }),
    );
  };

  // Zone row order IS the workbook tab order (the backend iterates
  // zones verbatim), so reordering here is how tab order is controlled.
  // Both paths close the scope panel — it's index-keyed and would point
  // at the wrong zone after a move.
  const moveZone = (i: number, dir: -1 | 1) => {
    const j = i + dir;
    if (j < 0 || j >= cfg.zones.length) return;
    const zones = [...cfg.zones];
    const a = zones[i];
    const b = zones[j];
    if (!a || !b) return;
    zones[i] = b;
    zones[j] = a;
    setScopeOpen(null);
    edit({ zones });
  };

  const sortZonesStrat = () => {
    setScopeOpen(null);
    // stable sort: ties (same shallowest bench, or all bench-less) keep
    // their current relative order
    edit({ zones: [...cfg.zones].sort((za, zb) => zoneRank(za) - zoneRank(zb)) });
  };

  // Zone name = workbook tab name = Blue Ox's zone key: formation tag +
  // optional _SUFFIX (api/zoneName.ts). An empty field ships the
  // bench-derived suggestion (the server derives the same one on save);
  // the curve name is never the default — it carries the deal prefix.
  const benchCounts = new Map<string, number>();
  for (const z of cfg.zones) {
    for (const b of new Set(z.benches)) benchCounts.set(b, (benchCounts.get(b) ?? 0) + 1);
  }
  const zoneNames = cfg.zones.map((z) => {
    const shared = z.benches.some((b) => (benchCounts.get(b) ?? 0) > 1);
    const suggestion = defaultZoneName(
      curveById.get(z.type_curve_id)?.name ?? "", z.benches, shared,
    );
    const effective = z.zone_name ?? suggestion;
    const problem = effective === null
      ? (shared
        ? "bench shared with another zone — type the tag + suffix (e.g. WCB_2_NW)"
        : "map the zone's benches, or type its formation tag")
      : zoneNameError(effective, z.benches);
    return { suggestion, problem };
  });
  const zoneNameProblems = zoneNames.filter((n) => n.problem !== null).length;
  // Scope refs naming scenarios no longer selected (left by a deselect
  // that would have emptied the scope). The backend 422s these; block
  // save here with the reason in view.
  const zoneDangling = cfg.zones.map((z) => danglingScopeRefs(z, cfg.narvi_selections));
  const scopeProblems = zoneDangling.filter((d) => d.length > 0).length;
  const saveBlocked =
    zoneNameProblems > 0
      ? "fix the zone names marked in red first"
      : scopeProblems > 0
        ? `re-scope the ${scopeProblems === 1 ? "zone" : `${scopeProblems} zones`} marked `
          + "in red — scope names scenarios no longer selected"
        : null;

  // v2 review rows keyed by pair; the table itself iterates the CURRENT
  // selections so a typed unit id is editable before the save.
  const v2ByKey = new Map(
    (v2?.units ?? []).map((u) => [pairKey(u.deal_id, u.scenario_id), u] as const),
  );
  const land = v2?.land_package ?? null;
  const pdp = v2?.pdp ?? null;
  const pdpAllLocked = !!pdp && pdp.n_streams > 0 && pdp.n_locked === pdp.n_streams;
  const pdpTotal = (pdp?.n_wells ?? 0) + (pdp?.n_monthly_wells ?? 0);
  // Default on only for an all-locked daily set with no machine (monthly)
  // forecasts riding along; anything else is the engineer's explicit tick.
  const withPdp =
    pdpTotal > 0 && (includePdp ?? (pdpAllLocked && (pdp?.n_monthly_wells ?? 0) === 0));
  const setSelectionUnit = (dealId: string, scenarioId: string, unitId: string) =>
    edit({
      narvi_selections: cfg.narvi_selections.map((x) =>
        x.deal_id === dealId && x.scenario_id === scenarioId
          ? { ...x, unit_id: unitId.trim() || null }
          : x,
      ),
    });
  const zoneBenches = cfg.zones.map((z) => canonicalBench(z.benches, z.bench));
  const v2UnitProblems = cfg.narvi_selections.filter((x) => {
    const row = v2ByKey.get(pairKey(x.deal_id, x.scenario_id));
    return !row || row.problem !== null;
  }).length;
  const v2BenchProblems = zoneBenches.filter((b) => b.needsStated).length;
  const gpkgBlocked = dirty
    ? "save the config first — export runs the SAVED config"
    : !land?.present
      ? "store Land's <Deal>_land.gpkg on the deal first"
      : v2UnitProblems > 0
        ? `${v2UnitProblems} scenario${v2UnitProblems === 1 ? "" : "s"} without a Land unit — see the v2 package section`
        : v2BenchProblems > 0
          ? `${v2BenchProblems} zone${v2BenchProblems === 1 ? "" : "s"} spanning benches — state one bench each`
          : null;

  const setZoneBenches = (i: number, benches: string[]) =>
    edit(
      deriveZoneCategories({
        ...cfg,
        zones: cfg.zones.map((z, j) => (j === i ? { ...z, benches } : z)),
      }),
    );

  return createPortal(
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 980 }}>
        <header className="modal-header">
          <strong>Blue Ox drop — {deal.name}</strong>
          <button type="button" className="link-btn" onClick={onClose}>close</button>
        </header>
        <div className="modal-body" style={{ maxHeight: "72vh", overflowY: "auto" }}>
          {error && <div className="alert alert-error" style={{ marginBottom: 8 }}>{error}</div>}
          {notice && !error && (
            <div className="alert" style={{ marginBottom: 8 }}>{notice}</div>
          )}

          <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 12 }}>
            <label style={{ fontSize: 14 }}>
              codename{" "}
              <input value={cfg.codename} size={18}
                onChange={(e) => edit({ codename: e.target.value })} />
            </label>
            <label style={{ fontSize: 14 }}>
              curve months{" "}
              <input type="number" value={cfg.curve_months} min={12} max={600} step={12}
                style={{ width: 70 }}
                onChange={(e) => edit({ curve_months: Number(e.target.value) })} />
            </label>
            <span style={{ fontSize: 14 }}>
              levels{" "}
              {ALL_LEVELS.map((lv) => (
                <label key={lv} style={{ marginRight: 6 }}>
                  <input type="checkbox" checked={cfg.levels.includes(lv)}
                    onChange={() => toggleLevel(lv)} /> {lv}
                </label>
              ))}
            </span>
            <label style={{ fontSize: 14 }}>
              prepared by{" "}
              <input value={cfg.prepared_by} size={12}
                onChange={(e) => edit({ prepared_by: e.target.value })} />
            </label>
          </div>

          <h4 style={{ margin: "10px 0 4px" }}>
            Zones{" "}
            <button type="button" className="link-btn"
              style={{ fontWeight: 400, fontSize: 13 }}
              disabled={cfg.zones.length < 2}
              title="reorder zones shallow → deep by each zone's shallowest bench"
              onClick={sortZonesStrat}>
              sort stratigraphic
            </button>
          </h4>
          <p className="muted" style={{ margin: "0 0 6px" }}>
            Zone names ship to Blue Ox verbatim (≤26 chars, stable across re-drops).
            Curves may come from any deal. Benches = narvi formation codes mapped into
            the zone (comma-separated, e.g. WCA_1, WCA_2). Row order = tab order in
            the exported workbook (▲▼ or sort stratigraphic).
          </p>
          <table style={{ width: "100%", fontSize: 14, borderCollapse: "collapse" }}>
            <thead>
              <tr style={{ textAlign: "left" }}>
                <th />
                <th>type curve</th><th>zone name</th><th>category</th><th>benches</th>
                <th title="which selected narvi scenarios (DSUs) this zone captures — lets the same bench carry different curves in different areas">
                  scenarios
                </th>
                <th />
              </tr>
            </thead>
            <tbody>
              {cfg.zones.map((z, i) => {
                const curve = curveById.get(z.type_curve_id);
                const crossDeal = curve && curve.deal_id !== deal.id;
                return (
                  <tr key={i}>
                    <td style={{ paddingRight: 4, whiteSpace: "nowrap" }}>
                      <button type="button" className="link-btn" disabled={i === 0}
                        title="move up (tab order)" onClick={() => moveZone(i, -1)}>
                        ▲
                      </button>
                      <button type="button" className="link-btn"
                        disabled={i === cfg.zones.length - 1}
                        title="move down (tab order)" onClick={() => moveZone(i, 1)}>
                        ▼
                      </button>
                    </td>
                    <td style={{ paddingRight: 8 }}>
                      <select value={z.type_curve_id}
                        onChange={(e) => {
                          const c = curveById.get(e.target.value);
                          if (!c) return;
                          setZone(i, { type_curve_id: c.id });
                        }}>
                        {curves.map((c) => (
                          <option key={c.id} value={c.id}>{c.name}</option>
                        ))}
                      </select>
                      {crossDeal && (
                        <span className="muted" title="curve assigned to another deal — allowed"
                          style={{ marginLeft: 4, fontSize: 12 }}>
                          ↗ cross-deal
                        </span>
                      )}
                    </td>
                    <td style={{ paddingRight: 8 }}>
                      <input value={z.zone_name ?? ""} size={20} maxLength={26}
                        placeholder={zoneNames[i]?.suggestion ?? "e.g. WCB_2_NW"}
                        title="workbook tab name Blue Ox keys on: formation_blueox tag + optional _SUFFIX (WCB_2, WCB_2_NW) — never the curve name; empty = the greyed suggestion"
                        style={zoneNames[i]?.problem ? { borderColor: "#dc2626" } : undefined}
                        onChange={(e) => setZone(i, { zone_name: e.target.value || null })} />
                      {zoneNames[i]?.problem && (
                        <div style={{ color: "#dc2626", fontSize: 12, maxWidth: 260 }}>
                          {zoneNames[i]?.problem}
                        </div>
                      )}
                    </td>
                    <td style={{ paddingRight: 8 }}>
                      <select value={z.reserve_category}
                        title="defaults to the declaration on the zone's narvi wells — override sticks until benches/scenarios change"
                        onChange={(e) =>
                          setZone(i, { reserve_category: e.target.value as BlueOxCategory })}>
                        <option value="PUD">PUD</option>
                        <option value="UPSIDE">UPSIDE</option>
                      </select>
                    </td>
                    <td style={{ paddingRight: 8 }}>
                      <input value={z.benches.join(", ")} size={22}
                        placeholder="WCA_1, WCA_2"
                        onChange={(e) => setZoneBenches(
                          i,
                          e.target.value.split(",").map((b) => b.trim()).filter(Boolean),
                        )} />
                    </td>
                    <td style={{ paddingRight: 8, whiteSpace: "nowrap" }}>
                      <button
                        type="button" className="link-btn"
                        title="pick which selected scenarios this zone captures"
                        onClick={() => setScopeOpen(scopeOpen === i ? null : i)}
                      >
                        {!z.scenario_scope?.length
                          ? `all (${cfg.narvi_selections.length})`
                          : `${liveScopeRefs(z, cfg.narvi_selections).length} of ${cfg.narvi_selections.length}`}
                        {scopeOpen === i ? " ▴" : " ▾"}
                      </button>
                      <span className="muted"> · {zoneWellCount(z)}w</span>
                      {(zoneDangling[i]?.length ?? 0) > 0 && (
                        <div style={{ color: "#dc2626", fontSize: 12, whiteSpace: "normal", maxWidth: 220 }}>
                          scope names a deselected scenario — re-scope (▾) before saving
                        </div>
                      )}
                    </td>
                    <td>
                      <button type="button" className="link-btn" style={{ color: "#dc2626" }}
                        onClick={() => edit({ zones: cfg.zones.filter((_, j) => j !== i) })}>
                        remove
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {scopeOpen != null && cfg.zones[scopeOpen] && (
            <div
              style={{
                margin: "4px 0 6px", padding: "6px 8px", fontSize: 14,
                border: "1px solid var(--line, #e5e7eb)", borderRadius: 5,
              }}
            >
              <div style={{ marginBottom: 4 }}>
                <strong>
                  {cfg.zones[scopeOpen].zone_name ??
                    curveById.get(cfg.zones[scopeOpen].type_curve_id)?.name}
                </strong>
                <span className="muted"> — scenarios this zone captures.</span>{" "}
                <button
                  type="button" className="link-btn"
                  disabled={!cfg.zones[scopeOpen].scenario_scope?.length}
                  onClick={() =>
                    edit(
                      deriveZoneCategories({
                        ...cfg,
                        zones: cfg.zones.map((zz, j) =>
                          j === scopeOpen ? { ...zz, scenario_scope: null } : zz,
                        ),
                      }),
                    )
                  }
                >
                  all scenarios
                </button>
              </div>
              {cfg.narvi_selections.map((sel) => {
                const zi = scopeOpen;
                const z = cfg.zones[zi];
                if (!z) return null;
                const meta = scenarios.find(
                  (s) => s.deal_id === sel.deal_id && s.scenario_id === sel.scenario_id,
                );
                const scoped = !!z.scenario_scope?.some((r) => sameRef(r, sel));
                return (
                  <label
                    key={pairKey(sel.deal_id, sel.scenario_id)}
                    style={{ display: "block", marginBottom: 2 }}
                    title={pairKey(sel.deal_id, sel.scenario_id)}
                  >
                    <input
                      type="checkbox"
                      // unscoped zone = every box effectively on
                      checked={!z.scenario_scope?.length || scoped}
                      onChange={() => toggleZoneScope(zi, sel)}
                    />{" "}
                    {meta?.name ?? sel.scenario_id}
                  </label>
                );
              })}
              {(zoneDangling[scopeOpen] ?? []).map((ref) => {
                const zi = scopeOpen;
                const z = cfg.zones[zi];
                if (!z) return null;
                // the last ref can't be dropped alone: empty scope = "all"
                const dropped = dropScopeRef(z, ref);
                return (
                  <label
                    key={`dangling:${pairKey(ref.deal_id, ref.scenario_id)}`}
                    style={{ display: "block", marginBottom: 2 }}
                    title={dropped
                      ? "in this zone's scope but no longer a selected scenario — uncheck to drop it"
                      : "this zone's only scope ref, and no longer selected — check the scenarios this zone should capture (or 'all scenarios'); dropping it alone would widen the zone to every scenario"}
                  >
                    <input
                      type="checkbox" checked disabled={!dropped}
                      onChange={() => {
                        if (dropped) setZone(zi, { scenario_scope: dropped.scenario_scope ?? null });
                      }}
                    />{" "}
                    <b style={{ color: "#dc2626" }}>{pairKey(ref.deal_id, ref.scenario_id)}</b>
                    <span style={{ color: "#dc2626", fontWeight: 600 }}>
                      {" "}· not selected — {dropped ? "uncheck to drop it" : "re-scope this zone"}
                    </span>
                  </label>
                );
              })}
              <p className="muted" style={{ margin: "4px 0 0" }}>
                unchecking a scenario narrows this zone to the ones still
                checked; the same bench may then carry a different curve in
                another zone scoped to the other scenarios (west/east splits).
                A scenario left uncovered by every zone blocks the export.
              </p>
            </div>
          )}
          <button type="button" className="tb-btn" style={{ marginTop: 4 }}
            disabled={curves.length === 0}
            onClick={() => {
              const first = curves[0];
              if (!first) return;
              edit({
                zones: [...cfg.zones, {
                  type_curve_id: first.id,
                  zone_name: null,
                  reserve_category: "PUD",
                  benches: [],
                }],
              });
            }}>
            + add zone
          </button>

          <h4 style={{ margin: "14px 0 4px" }}>narvi scenarios</h4>
          {scenarioError && (
            <div className="alert alert-error" style={{ fontSize: 13 }}>{scenarioError}</div>
          )}
          {scenarios.length === 0 && !scenarioError && (
            <p className="muted">loading scenario list…</p>
          )}
          {scenarios.length > 0 && (
            <div style={{ display: "flex", gap: 10, alignItems: "center", margin: "0 0 6px", fontSize: 14 }}>
              <input
                type="search" value={scenarioQuery} size={28}
                placeholder="filter, e.g. ripharambe or harambe 49_50"
                onChange={(e) => setScenarioQuery(e.target.value)}
              />
              <label>
                <input type="checkbox" checked={selectedOnly}
                  onChange={(e) => setSelectedOnly(e.target.checked)} />
                {" "}selected only
              </label>
              <span className="muted">
                {visibleScenarios.length} of {scenarios.length} shown ·{" "}
                {cfg.narvi_selections.length} selected
              </span>
            </div>
          )}
          <ul style={{ listStyle: "none", padding: 0, margin: 0, fontSize: 14 }}>
            {phantoms.map((x) => (
              <li key={`${x.deal_id}/${x.scenario_id}`} style={{ marginBottom: 2 }}>
                <label
                  title="pinned in this config, but no narvi scenario has this deal/scenario id anymore (deleted, or re-saved under a different deal)">
                  <input type="checkbox" checked onChange={() => toggleScenario(x)} />
                  {" "}<b style={{ color: "#dc2626" }}>{x.deal_id}/{x.scenario_id}</b>
                  <span style={{ color: "#dc2626", fontWeight: 600 }}>
                    {" "}· not found in narvi — uncheck to drop it from this config
                  </span>
                </label>
              </li>
            ))}
            {visibleScenarios.map((s) => {
              const checked = cfg.narvi_selections.some(
                (x) => x.deal_id === s.deal_id && x.scenario_id === s.scenario_id,
              );
              const status = staleByKey.get(pairKey(s.deal_id, s.scenario_id));
              return (
                <li key={`${s.deal_id}/${s.scenario_id}`} style={{ marginBottom: 2 }}>
                  <label
                    title={`${s.deal_id}/${s.scenario_id} · saved ${s.updated_at.slice(0, 16).replace("T", " ")}`}>
                    <input type="checkbox" checked={checked} onChange={() => toggleScenario(s)} />
                    {" "}<b>{s.name ?? s.scenario_id}</b>
                    <span className="muted"> · {breakdownText(s)}</span>
                    {status?.stale && (
                      <span style={{ color: "#b45309", fontWeight: 600 }}>
                        {" "}· changed since pin — re-save config
                      </span>
                    )}
                  </label>
                </li>
              );
            })}
            {scenarios.length > 0 && visibleScenarios.length === 0 && (
              <li className="muted">no scenarios match the filter</li>
            )}
          </ul>

          <h4 style={{ margin: "14px 0 4px" }}>excluded benches</h4>
          <input value={cfg.exclude_benches.join(", ")} size={40}
            placeholder="benches whose PLANNED wells are carried in a sibling drop"
            onChange={(e) => edit({
              exclude_benches: e.target.value.split(",").map((b) => b.trim()).filter(Boolean),
            })} />

          <h4 style={{ margin: "14px 0 4px" }}>v2 package (.gpkg)</h4>
          <p className="muted" style={{ margin: "0 0 6px" }}>
            The v2 drop keys every location to Land's unit id. Store Land's
            {" "}&lt;Deal&gt;_land.gpkg once per deal; each selected scenario is then matched
            to Land's units by outline overlap (90% or more). Type a unit id only where
            the outline does not match. Matches shown are for the SAVED config.
          </p>
          {v2Error && <div className="alert alert-error" style={{ fontSize: 13 }}>{v2Error}</div>}
          <div style={{ fontSize: 14, marginBottom: 6 }}>
            {land?.present ? (
              <span>
                <b>{land.filename}</b>
                <span className="muted">
                  {" "}· {land.n_units} units (
                  {Object.entries(land.units_by_basin).map(([b, n]) => `${b} ${n}`).join(", ")})
                  {land.as_of_date ? ` · as of ${land.as_of_date}` : ""}
                  {land.uploaded_at ? ` · stored ${land.uploaded_at.slice(0, 10)}` : ""}
                </span>
              </span>
            ) : (
              <span style={{ color: "#b45309", fontWeight: 600 }}>
                {v2 ? "no Land package stored on this deal" : "loading…"}
              </span>
            )}{" "}
            <label className="link-btn" style={{ cursor: "pointer" }}>
              {land?.present ? "replace…" : "store Land package…"}
              <input type="file" accept=".gpkg" style={{ display: "none" }}
                disabled={busy !== null}
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  e.target.value = "";
                  if (f) void onLandFile(f);
                }} />
            </label>
            {busy === "land" && <span className="muted"> storing…</span>}
          </div>
          {pdp && land?.present && (
            <div style={{ fontSize: 14, marginBottom: 6 }}>
              <span title="for deals with no seller data room: the standard monthly fit per stream, scaled to the reported volume of the trailing 6 months. A portfolio method - unbiased in total, wide per well.">
                PDP from public monthly data:{" "}
                {pdp.n_monthly_wells + pdp.n_monthly_skipped > 0
                  ? `${pdp.n_monthly_wells} wells forecast, ${pdp.n_monthly_skipped} not forecast`
                    + (pdp.n_monthly_excluded > 0 ? `, ${pdp.n_monthly_excluded} excluded` : "")
                    + (pdp.monthly_data_through ? ` · data through ${pdp.monthly_data_through.slice(0, 7)}` : "")
                  : `not run (${land.n_well_interest_wells ?? 0} wells in Land's well_interests)`}
              </span>{" "}
              <button type="button" className="link-btn" disabled={busy !== null}
                title="fits every well in Land's well_interests from warehouse monthly production and REPLACES this deal's monthly PDP rows (takes a few minutes)"
                onClick={() => void onRunPdpMonthly()}>
                {busy === "pdpm" ? "running… (a few minutes)" : "run"}
              </button>
              {pdp.n_monthly_wells + pdp.n_monthly_skipped > 0 && (
                <button type="button" className="link-btn" style={{ marginLeft: 8 }}
                  onClick={() => (pdpm ? setPdpm(null) : void loadPdpMonthly())}>
                  {pdpm ? "hide table" : "review table"}
                </button>
              )}
            </div>
          )}
          {pdpm && (
            <div style={{ fontSize: 13, marginBottom: 8 }}>
              <div style={{ marginBottom: 4 }}>
                {pdpm.summary.n_forecast} of {pdpm.summary.n_wells} interest wells forecast ·
                gross {Math.round(pdpm.summary.gross_oil_rate).toLocaleString()} bbl/d ·
                net {pdpm.summary.net_oil_rate.toFixed(1)} bbl/d (trailing 6 months, calendar-day)
                {pdpm.summary.top100_net_share != null
                  && ` · top 100 = ${Math.round(pdpm.summary.top100_net_share * 100)}% of net`}
                {pdpm.summary.median_oil_anchor != null
                  && ` · median anchor ${pdpm.summary.median_oil_anchor.toFixed(2)}`}
                {" "}· {pdpm.summary.n_anchor_flagged} flagged on anchor
                <div className="muted">
                  {Object.entries(pdpm.summary.by_status).map(([k, n]) => `${k} ${n}`).join(" · ")}
                  {Object.keys(pdpm.summary.skip_reasons).length > 0 && " — not forecast: "}
                  {Object.entries(pdpm.summary.skip_reasons).map(([k, n]) => `${k} (${n})`).join("; ")}
                </div>
              </div>
              <div style={{ maxHeight: 260, overflowY: "auto", border: "1px solid var(--line, #e5e7eb)" }}>
                <table style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead>
                    <tr style={{ textAlign: "left" }}>
                      <th>well</th><th>bench</th><th>status</th><th>NRI</th>
                      <th title="trailing 6-month calendar-day oil rate, gross">oil bbl/d</th>
                      <th title="gross rate x NRI">net bbl/d</th>
                      <th title="reported / fitted volume over the trailing 6 months - the scale applied to the fit">anchor</th>
                      <th title="fitted Di, NOMINAL per year (1-yr effective in brackets), from the stream's own peak">Di</th>
                      <th title="remaining gross oil, Mbbl (raw technical, 50-yr horizon)">rem. Mbbl</th>
                      <th>flags</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pdpm.rows.slice(0, 100).map((r) => (
                      <tr key={r.api10} title={`${r.api10} · ${r.operator ?? ""}`}>
                        <td>{r.well_name ?? r.api10}</td>
                        <td>{r.bench ?? ""}</td>
                        <td>{r.status === "skipped" ? `not forecast: ${r.skip_reason ?? ""}` : r.status}</td>
                        <td>{r.nri != null ? `${(r.nri * 100).toFixed(3)}%` : ""}</td>
                        <td>{r.oil_rate != null ? Math.round(r.oil_rate) : ""}</td>
                        <td>{r.net_oil_rate > 0 ? r.net_oil_rate.toFixed(2) : ""}</td>
                        <td style={r.flags.some((f) => f.startsWith("oil:anchor_")) ? { color: "#b45309", fontWeight: 600 } : undefined}>
                          {r.oil_anchor != null ? r.oil_anchor.toFixed(2) : ""}
                        </td>
                        <td>
                          {r.oil_di != null
                            ? `${r.oil_di.toFixed(2)} (${Math.round(effectiveDecline(r.oil_di, r.oil_b ?? 1) * 100)}%)`
                            : ""}
                        </td>
                        <td>{r.remaining_oil != null ? (r.remaining_oil / 1000).toFixed(1) : ""}</td>
                        <td className="muted">{r.flags.join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="muted">
                top {Math.min(100, pdpm.rows.length)} of {pdpm.rows.length} by net oil rate
              </div>
            </div>
          )}
          {pdp && pdpTotal > 0 && (
            <label style={{ display: "block", fontSize: 14, marginBottom: 6 }}
              title="adds PDP forecasts as valued PDP rows (forecast months only). Their presence is what makes Blue Ox value those wells. A well forecast from seller daily data always wins over its monthly forecast.">
              <input type="checkbox" checked={withPdp}
                onChange={(e) => setIncludePdp(e.target.checked)} />
              {" "}include PDP forecasts — {pdpTotal} wells
              {pdp.n_ducs_assigned > 0 ? ` + ${pdp.n_ducs_assigned} DUC rows` : ""}
              {pdp.n_wells > 0 && (
                <span className={pdpAllLocked ? "muted" : undefined}
                  style={pdpAllLocked ? undefined : { color: "#b45309", fontWeight: 600 }}>
                  {" "}· {pdp.n_wells} from seller daily data ({pdp.n_locked} of {pdp.n_streams}
                  {" "}well-streams locked{pdp.data_through ? `, through ${pdp.data_through}` : ""})
                </span>
              )}
              {pdp.n_monthly_wells > 0 && (
                <span className="muted">
                  {" "}· {pdp.n_monthly_wells} from public monthly data (
                  {pdp.n_monthly_signed + pdp.n_monthly_manual + pdp.n_monthly_excluded > 0
                    ? `${pdp.n_monthly_signed} signed off, ${pdp.n_monthly_manual} with manual parameters, ${pdp.n_monthly_excluded} excluded — review them on the PDP tab`
                    : "machine forecast, not reviewed per well — review them on the PDP tab"}
                  )
                </span>
              )}
            </label>
          )}
          {pdp && pdp.n_ducs > 0 && (
            <div style={{ fontSize: 14, marginBottom: 6 }}>
              <span
                style={pdp.n_ducs_assigned < pdp.n_ducs ? { color: "#b45309", fontWeight: 600 } : undefined}
                title="A drilled, uncompleted well has no decline to forecast. It rides the v2 package as a DUC row keyed to one of this drop's curves; Blue Ox scales the curve and prices completion capex. Without a curve it is not in the file.">
                DUCs among Land's interest wells: {pdp.n_ducs_assigned} of {pdp.n_ducs} have a
                curve
              </span>{" "}
              <button type="button" className="link-btn" onClick={() => setDucsOpen((v) => !v)}>
                {ducsOpen ? "hide" : "assign curves"}
              </button>
              {ducsOpen && <BlueOxDucTable dealId={deal.id} onChanged={() => void reloadV2()} />}
            </div>
          )}
          {cfg.narvi_selections.length > 0 && (
            <table style={{ width: "100%", fontSize: 14, borderCollapse: "collapse" }}>
              <thead>
                <tr style={{ textAlign: "left" }}>
                  <th>scenario</th><th>Land unit</th><th>basin</th>
                  <th title="share of the combined outline the two polygons have in common">overlap</th>
                  <th title="type Land's unit id only when the outline does not match">unit id (typed)</th>
                </tr>
              </thead>
              <tbody>
                {cfg.narvi_selections.map((sel) => {
                  const key = pairKey(sel.deal_id, sel.scenario_id);
                  const row = v2ByKey.get(key);
                  const meta = scenarios.find(
                    (s) => s.deal_id === sel.deal_id && s.scenario_id === sel.scenario_id,
                  );
                  return (
                    <tr key={key} title={key}>
                      <td style={{ paddingRight: 8 }}>{meta?.name ?? sel.scenario_id}</td>
                      <td style={{ paddingRight: 8 }}>
                        {row?.unit_id ? (
                          <span>
                            {row.unit_id}
                            {row.unit_label && row.unit_label !== row.unit_id && (
                              <span className="muted"> · {row.unit_label}</span>
                            )}
                            {row.stated && <span className="muted"> · typed</span>}
                          </span>
                        ) : row?.problem ? (
                          <span style={{ color: "#dc2626" }}>
                            no match
                            {row.candidates.length > 0 && " — closest: "}
                            {row.candidates.map((c) => (
                              <button key={c.unit_id} type="button" className="link-btn"
                                title="use this Land unit for the scenario"
                                onClick={() => setSelectionUnit(sel.deal_id, sel.scenario_id, c.unit_id)}>
                                {c.unit_id} ({Math.round(c.overlap * 100)}%)
                              </button>
                            ))}
                          </span>
                        ) : (
                          <span className="muted">
                            {land?.present ? "save the config to match" : "—"}
                          </span>
                        )}
                      </td>
                      <td style={{ paddingRight: 8 }}>{row?.basin ?? ""}</td>
                      <td style={{ paddingRight: 8 }}>
                        {row?.overlap != null ? `${Math.round(row.overlap * 100)}%` : ""}
                      </td>
                      <td>
                        <input value={sel.unit_id ?? ""} size={14} placeholder="U-…"
                          onChange={(e) =>
                            setSelectionUnit(sel.deal_id, sel.scenario_id, e.target.value)} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {cfg.zones.some((z, i) => zoneBenches[i]?.needsStated || z.bench) && (
            <div style={{ fontSize: 14, marginTop: 6 }}>
              <div className="muted">
                A v2 curve carries one bench. These zones map several (or none) — state one each:
              </div>
              {cfg.zones.map((z, i) => {
                const cb = zoneBenches[i];
                if (!cb || !(cb.needsStated || z.bench)) return null;
                return (
                  <label key={i} style={{ display: "block", marginTop: 2 }}>
                    <b>{z.zone_name ?? zoneNames[i]?.suggestion ?? curveById.get(z.type_curve_id)?.name}</b>
                    {" "}
                    <input value={z.bench ?? ""} size={10}
                      placeholder={cb.options.join(" / ") || "bench"}
                      style={cb.needsStated ? { borderColor: "#dc2626" } : undefined}
                      onChange={(e) => setZone(i, { bench: e.target.value.trim() || null })} />
                  </label>
                );
              })}
            </div>
          )}
        </div>
        {notifyOpen && (
          <section style={{ padding: "10px 16px", borderTop: "1px solid var(--border, #e5e7eb)" }}>
            <h4 style={{ margin: "0 0 6px" }}>Notify Blue Ox (#eng-updates)</h4>
            <BlueOxNotifyPanel dealId={deal.id} refreshKey={notifyKey} />
          </section>
        )}
        <footer style={{ display: "flex", gap: 8, alignItems: "center", padding: "10px 16px", borderTop: "1px solid var(--border, #e5e7eb)" }}>
          <button type="button" className="tb-btn" disabled={busy !== null || saveBlocked !== null}
            title={saveBlocked ?? undefined}
            onClick={() => void onSave()}>
            {busy === "save" ? "saving…" : "Save config"}
          </button>
          <button type="button" className="tb-btn" disabled={busy !== null || dirty}
            title={dirty ? "save the config first — export runs the SAVED config" : "cut the governing workbook from the saved config"}
            onClick={() => void onExport()}>
            {busy === "export" ? "exporting…" : "Export drop .xlsx"}
          </button>
          <button type="button" className="tb-btn"
            disabled={busy !== null || gpkgBlocked !== null}
            title={gpkgBlocked
              ?? "cut the v2 engineering drop (<Deal>_eng.gpkg) from the saved config and the stored Land package"}
            onClick={() => void onExportGpkg()}>
            {busy === "gpkg" ? "exporting…" : "Export drop .gpkg"}
          </button>
          <button type="button" className="tb-btn" disabled={busy !== null || dirty}
            title={dirty
              ? "save the config first — the dossier renders the SAVED config"
              : "open the dossier preview (scenario maps + gunbarrels + type curves); export the .pptx from there"}
            onClick={() => window.open(`#/deals/${deal.id}/dossier`, "_blank")}>
            Dossier preview
          </button>
          <button type="button" className="tb-btn" disabled={busy !== null}
            title="post the latest export's drop notice to Blue Ox #eng-updates (after filing it in the Deal Folder)"
            onClick={() => setNotifyOpen((o) => !o)}>
            {notifyOpen ? "Hide notify" : "Notify Blue Ox…"}
          </button>
          {dirty && <span className="muted">unsaved changes</span>}
          {scopeProblems > 0 && (
            <span style={{ color: "#dc2626", fontSize: 13 }}>{saveBlocked}</span>
          )}
        </footer>
      </div>
    </div>,
    document.body,
  );
}

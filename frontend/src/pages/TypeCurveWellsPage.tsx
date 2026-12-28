// Type Curve workspace — Phase 1, read-only navigation.
//
// Opens from a saved Type Curve's library card via the "wells →" link.
// Shows the wells the TC was derived from + each well's resolved
// forecast per stream (override → global → missing fallback) so the
// engineer can QC underlying fits. Clicking a row opens the per-well
// ForecastDetailModal in read-only mode.
//
// Phase 2 will swap read-only off, add include/exclude + "add wells",
// and wire a "Re-run aggregation" button into the stale banner.

import { useEffect, useMemo, useState } from "react";

import {
  type ForecastRow,
  type Stream,
  batchForecast,
  effectiveDecline,
} from "../api/forecasts";
import {
  type MembershipStream,
  type StreamOnlyWell,
  type StreamSeries,
  type TypeCurveRow,
  type WorkspaceWell,
  fetchTypeCurve,
  fetchTypeCurveStreamOnlyWells,
  fetchTypeCurveWorkspaceWells,
  patchTypeCurveMembership,
  patchTypeCurveStreamMembership,
  reaggregateTypeCurve,
} from "../api/typeCurves";
import type { ReasonCode } from "../api/types";
import { ExclusionReasonControl } from "../components/ExclusionReasonControl";
import {
  WaterSourceBadge,
  WaterSourceCompositionChip,
} from "../components/WaterSourceBadge";
import { ForecastDetailModal } from "../forecasts/ForecastDetailModal";
import { Th, type SortDir } from "../forecasts/reviewTable";
import { fmtDi, fmtInt, fmtVol } from "../forecasts/reviewTableHelpers";
import { TypeCurveChart } from "../type_curves/TypeCurveChart";
import {
  MEMBERSHIP_STREAMS,
  countLine,
  fmtWor,
  isUsed,
  offReason,
  reasonsFor,
  streamCounts,
  wouldChange,
} from "../type_curves/streamMembership";

interface Props {
  typeCurveId: string;
  onExit: () => void;
}

type SortKey =
  | "api10"
  | "well_name"
  | "formation"
  | "operator"
  | "first_prod_date"
  | "lateral"
  | "oil_eur"
  | "oil_eur_per_ft"
  | "oil_di"
  | "gas_di"
  | "water_di"
  | "water_source"
  | "wor_total"
  | "gas_used"
  | "water_used"
  | "source";

const STREAMS: Stream[] = ["oil", "gas", "water"];

// Pull the 1-yr effective decline out of an override-or-global
// payload. Mirrors effDiFor in reviewTable.tsx but consumes the
// looser ``Record<string, unknown>`` shape the workspace endpoint
// returns (overrides may skip the server-emitted di_effective).
function diFromPayload(
  payload: Record<string, unknown> | null | undefined,
): number | null {
  if (!payload) return null;
  const params = (payload.params as Record<string, unknown> | null) ?? null;
  const diRaw = params?.Di ?? payload.di_initial;
  const bRaw = params?.b ?? payload.b;
  const di = typeof diRaw === "number" && Number.isFinite(diRaw) ? diRaw : null;
  const b = typeof bRaw === "number" && Number.isFinite(bRaw) ? bRaw : null;
  if (di == null) return null;
  return effectiveDecline(di, b);
}

function numFromPayload(
  payload: Record<string, unknown> | null | undefined,
  key: string,
): number | null {
  if (!payload) return null;
  const v = payload[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

// Build the synthetic ForecastRow array the modal expects. The
// workspace endpoint already returned a per-stream payload close to
// the ForecastRow shape — this projects it into the exact interface.
function buildModalForecasts(row: WorkspaceWell): ForecastRow[] {
  const out: ForecastRow[] = [];
  for (const stream of STREAMS) {
    const slot = row[stream];
    const p = slot.payload;
    if (!p) continue;
    const params = (p.params as Record<string, number>) ?? {};
    const di = numFromPayload(p, "di_initial");
    const b = numFromPayload(p, "b");
    out.push({
      id: (p.id as string) ?? `${row.api10}-${stream}-virtual`,
      api10: row.api10,
      stream,
      model_type:
        ((p.model_type as ForecastRow["model_type"]) ?? "modified_hyperbolic"),
      params,
      qi: numFromPayload(p, "qi"),
      di_initial: di,
      di_effective: di == null ? null : effectiveDecline(di, b),
      b,
      df_terminal: numFromPayload(p, "df_terminal"),
      qo: numFromPayload(p, "qo"),
      peak_index_months: numFromPayload(p, "peak_index_months"),
      eur: numFromPayload(p, "eur"),
      peak_month_date: (p.peak_month_date as string | null) ?? null,
      peak_rate: numFromPayload(p, "peak_rate"),
      fit_method: ((p.fit_method as ForecastRow["fit_method"]) ?? "rate_cum"),
      fit_r2: numFromPayload(p, "fit_r2"),
      fit_rmse: numFromPayload(p, "fit_rmse"),
      fit_at_bound: false,
      bound_note: null,
      downtime_ratio: numFromPayload(p, "downtime_ratio"),
      diagnostics: null,
      manual_override: (p.manual_override as boolean) ?? false,
      locked: (p.locked as boolean) ?? false,
      updated_at: new Date().toISOString(),
      well_name: row.well_name,
      well_operator: row.well_operator,
      well_formation: row.well_formation,
      well_lateral_ft: row.well_lateral_ft,
      well_proppant_lbs: null,
      well_vintage_year: null,
      well_first_prod_date: row.well_first_prod_date,
      well_county: row.well_county,
      well_novi_oil_eur: null,
      // Well-level provenance flag rides along so the detail modal's
      // water badge works when opened from the workspace.
      well_water_source: row.well_water_source,
      well_wor_cv: row.well_wor_cv,
      actual_cum: null,
      eur_remaining: null,
      eur_displayed: numFromPayload(p, "eur"),
    });
  }
  return out;
}

// Roll up the per-stream source flags into one badge per row. Phase 2
// will surface this in the UI when overrides exist; in Phase 1 every
// row reads "global" since nothing writes overrides yet.
function rowSource(w: WorkspaceWell): "override" | "global" | "missing" {
  const sources = STREAMS.map((s) => w[s].source);
  if (sources.includes("override")) return "override";
  if (sources.every((s) => s === "missing")) return "missing";
  return "global";
}

export function TypeCurveWellsPage({ typeCurveId, onExit }: Props) {
  const [tc, setTc] = useState<TypeCurveRow | null>(null);
  const [wells, setWells] = useState<WorkspaceWell[] | null>(null);
  // Wells outside the cohort that feed one stream only (water-only / gas-only).
  const [streamOnly, setStreamOnly] = useState<StreamOnlyWell[]>([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const [sortKey, setSortKey] = useState<SortKey>("oil_eur_per_ft");
  const [sortDir, setSortDir] = useState<SortDir>("desc");
  const [openApi10, setOpenApi10] = useState<string | null>(null);
  const [qcStream, setQcStream] = useState<Stream>("oil");

  async function refresh(): Promise<void> {
    const [tcRow, wellRows, onlyRows] = await Promise.all([
      fetchTypeCurve(typeCurveId),
      fetchTypeCurveWorkspaceWells(typeCurveId),
      // An older backend has no such route: the table is then simply empty.
      fetchTypeCurveStreamOnlyWells(typeCurveId).catch(() => [] as StreamOnlyWell[]),
    ]);
    setTc(tcRow);
    setWells(wellRows);
    setStreamOnly(onlyRows);
  }

  // Stream-only wells without an oil forecast do not count toward the
  // ratio fit. Same explicit step as for cohort wells: the engineer
  // starts the batch; the list refreshes when it lands.
  async function forecastStreamOnly(api10s: string[]): Promise<void> {
    if (api10s.length === 0 || busy != null) return;
    setBusy("forecasting-extra");
    setErr(null);
    try {
      await batchForecast(api10s);
    } catch (e) {
      setErr(String(e));
      setBusy(null);
      return;
    }
    const startedAt = Date.now();
    const tick = async () => {
      let left = api10s.length;
      try {
        const rows = await fetchTypeCurveStreamOnlyWells(typeCurveId);
        setStreamOnly(rows);
        const pending = new Set(rows.filter((r) => !r.has_forecast).map((r) => r.api10));
        left = api10s.filter((a) => pending.has(a)).length;
      } catch {
        /* transient: keep polling */
      }
      if (left === 0 || Date.now() - startedAt > 60_000) {
        setBusy(null);
        if (left > 0) {
          setErr(
            `${left} stream-only well${left === 1 ? "" : "s"} still without a forecast after 60s (often a well with no production rows). They do not count toward the ratio until forecast.`,
          );
        }
        return;
      }
      setTimeout(() => void tick(), 3000);
    };
    setTimeout(() => void tick(), 3000);
  }

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setErr(null);
    refresh()
      .catch((e) => {
        if (!cancelled) setErr(String(e));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // refresh is closed over typeCurveId only; intentionally not in deps.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typeCurveId]);

  // Post-save removal flow: the remove button opens a small reason
  // dialog first — the removal lands in the curve's build-up
  // provenance (post_save_removals) with the code + note, keeping the
  // exported waterfall current. The reason is UI-required here even
  // though the API tolerates absence (scripted callers).
  const [removeTarget, setRemoveTarget] = useState<string | null>(null);
  const [removeCode, setRemoveCode] = useState<ReasonCode>("outlier_profile");
  const [removeNote, setRemoveNote] = useState("");

  async function excludeWell(
    api10: string,
    reason: { code: ReasonCode; note: string },
  ): Promise<void> {
    setBusy(`exclude:${api10}`);
    setErr(null);
    try {
      // If the modal is open on the well we're dropping, close it —
      // the row will vanish on refresh.
      if (openApi10 === api10) setOpenApi10(null);
      await patchTypeCurveMembership(typeCurveId, {
        remove: [api10],
        remove_reason: reason,
      });
      await refresh();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(null);
    }
  }

  // ---- per-stream membership: gas / water switches ----
  // MANUAL ONLY: a switch acts on the wells the engineer ticked or
  // clicked, never on wells chosen by a rule. Switching OFF asks for one
  // reason (it covers the whole set); switching back ON needs none.
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [switchOff, setSwitchOff] = useState<{
    stream: MembershipStream;
    api10s: string[];
  } | null>(null);
  const [switchCode, setSwitchCode] = useState("");
  const [switchNote, setSwitchNote] = useState("");

  function toggleSelected(api10: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(api10)) next.delete(api10);
      else next.add(api10);
      return next;
    });
  }

  async function applySwitch(
    stream: MembershipStream,
    body: { exclude?: string[]; include?: string[]; remove_extra?: string[]; code?: string; note?: string | null },
  ): Promise<void> {
    setBusy(`switch:${stream}`);
    setErr(null);
    try {
      await patchTypeCurveStreamMembership(typeCurveId, { stream, ...body });
      await refresh();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(null);
    }
  }

  // Ask to switch the given wells for a stream. Only wells whose switch
  // would change are sent. OFF opens the reason dialog; ON applies now.
  function requestSwitch(stream: MembershipStream, api10s: string[], turnOn: boolean) {
    const targets = wouldChange(wells ?? [], api10s, stream, turnOn);
    if (targets.length === 0) return;
    if (turnOn) {
      void applySwitch(stream, { include: targets });
      return;
    }
    setSwitchCode(stream === "gas" ? "other" : "");
    setSwitchNote("");
    setSwitchOff({ stream, api10s: targets });
  }

  async function rerunAggregation(): Promise<void> {
    setBusy("reaggregate");
    setErr(null);
    try {
      await reaggregateTypeCurve(typeCurveId);
      await refresh();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(null);
    }
  }

  // Kick off a background forecast batch for wells with no oil
  // forecast. Backend returns 202 immediately and processes async; we
  // poll the workspace endpoint every 3s for up to 60s and stop as
  // soon as every well has an oil forecast (or the timeout elapses).
  //
  // The poll fetches directly inside each tick and reads the
  // freshly-returned rows for the "still missing" check — going
  // through React state (`wells`) here would close over a stale
  // snapshot and the loop would never see completion until timeout.
  // Wells that can't be auto-fit (e.g. zero production rows) stay
  // missing forever and trip the timeout, surfaced as a hint.
  async function forecastMissingWells(): Promise<void> {
    if (missingApi10s.length === 0 || busy != null) return;
    const targets = [...missingApi10s];
    const targetSet = new Set(targets);
    setBusy("forecasting");
    setErr(null);
    try {
      await batchForecast(targets);
    } catch (e) {
      setErr(String(e));
      setBusy(null);
      return;
    }
    const startedAt = Date.now();
    const POLL_MS = 3000;
    const TIMEOUT_MS = 60_000;
    const tick = async () => {
      let latestWells: WorkspaceWell[] | null = null;
      try {
        const [tcRow, wellRows] = await Promise.all([
          fetchTypeCurve(typeCurveId),
          fetchTypeCurveWorkspaceWells(typeCurveId),
        ]);
        setTc(tcRow);
        setWells(wellRows);
        latestWells = wellRows;
      } catch {
        /* transient — keep polling */
      }
      const stillMissing = latestWells
        ? latestWells.filter(
            (w) => targetSet.has(w.api10) && w.oil.source === "missing",
          ).length
        : targets.length;
      const elapsed = Date.now() - startedAt;
      if (stillMissing === 0 || elapsed > TIMEOUT_MS) {
        setBusy(null);
        if (stillMissing > 0) {
          setErr(
            `${stillMissing} well${stillMissing === 1 ? "" : "s"} still missing a forecast after ${TIMEOUT_MS / 1000}s. ` +
              "Most often this is wells with zero production rows (the auto-fitter has nothing to fit) — check the Forecast tab for job details, or remove the well from the TC.",
          );
        }
        return;
      }
      setTimeout(tick, POLL_MS);
    };
    setTimeout(tick, POLL_MS);
  }

  // Modal hook: when an override is written or reverted, splice the
  // new resolved stream into the wells array in place. Saves a full
  // workspace refetch and keeps the sort order stable.
  function handleOverrideChanged(
    api10: string,
    stream: Stream,
    source: "override" | "global" | "missing",
    payload: Record<string, unknown> | null,
  ) {
    setWells((prev) =>
      prev
        ? prev.map((w) =>
            w.api10 === api10
              ? { ...w, [stream]: { source, payload } }
              : w,
          )
        : prev,
    );
  }

  const sorted = useMemo(() => {
    if (!wells) return [];
    const sign = sortDir === "asc" ? 1 : -1;
    const get = (w: WorkspaceWell): number | string => {
      switch (sortKey) {
        case "api10": return w.api10;
        case "well_name": return w.well_name ?? "";
        case "formation": return w.well_formation ?? "";
        case "operator": return w.well_operator ?? "";
        case "first_prod_date": return w.well_first_prod_date ?? "";
        case "lateral": return w.well_lateral_ft ?? 0;
        case "oil_eur": return numFromPayload(w.oil.payload, "eur") ?? -1;
        case "oil_eur_per_ft": {
          const eur = numFromPayload(w.oil.payload, "eur");
          return eur != null && w.well_lateral_ft
            ? eur / w.well_lateral_ft
            : -1;
        }
        case "oil_di": return diFromPayload(w.oil.payload) ?? -1;
        case "gas_di": return diFromPayload(w.gas.payload) ?? -1;
        case "water_di": return diFromPayload(w.water.payload) ?? -1;
        case "water_source": return w.well_water_source ?? "";
        case "wor_total": return w.well_wor_total_24 ?? -1;
        case "gas_used": return isUsed(w, "gas") ? 1 : 0;
        case "water_used": return isUsed(w, "water") ? 1 : 0;
        case "source": return rowSource(w);
      }
    };
    return [...wells].sort((a, b) => {
      const av = get(a), bv = get(b);
      if (typeof av === "string") return sign * av.localeCompare(bv as string);
      return sign * (av - (bv as number));
    });
  }, [wells, sortKey, sortDir]);

  function clickHeader(key: SortKey) {
    if (key === sortKey) setSortDir(sortDir === "asc" ? "desc" : "asc");
    else {
      setSortKey(key);
      setSortDir("desc");
    }
  }

  const openWell = openApi10 ? wells?.find((w) => w.api10 === openApi10) : null;
  const openIndex = openWell ? sorted.findIndex((w) => w.api10 === openApi10) : -1;
  const onPrev =
    openIndex > 0 ? () => setOpenApi10(sorted[openIndex - 1]!.api10) : undefined;
  const onNext =
    openIndex >= 0 && openIndex < sorted.length - 1
      ? () => setOpenApi10(sorted[openIndex + 1]!.api10)
      : undefined;

  // Wells with no oil forecast at all — neither a TC override nor a
  // global. The add-wells flow only updates membership; the explicit
  // forecast step is this button. Oil is the gating stream (cohort
  // builds off oil peak), so we key on its source.
  const missingApi10s = useMemo(
    () =>
      (wells ?? [])
        .filter((w) => w.oil.source === "missing")
        .map((w) => w.api10),
    [wells],
  );

  // Override census: count source==="override" cells across streams +
  // distinct wells with at least one override. Drives the info strip.
  const overrideStats = useMemo(() => {
    if (!wells) return { total: 0, wells: 0 };
    let total = 0;
    let wellsWith = 0;
    for (const w of wells) {
      const n = STREAMS.filter((s) => w[s].source === "override").length;
      if (n > 0) {
        total += n;
        wellsWith += 1;
      }
    }
    return { total, wells: wellsWith };
  }, [wells]);

  // QC overlay: empirical bands (from series.observed_streams) with the
  // forecast-aggregated fitted P50 overlaid. Lets the engineer see
  // "what wells actually produced" vs "what we'll publish" within the
  // observation window. None on pre-Phase-2.5 saves (no observed_streams
  // block persisted).
  const qcSeries = useMemo<StreamSeries | null>(() => {
    if (!tc?.series?.observed_streams) return null;
    const obs = tc.series.observed_streams[qcStream];
    if (!obs || !obs.p50 || obs.p50.length === 0) return null;
    const forecast = tc.series.streams[qcStream];
    const obsLen = obs.p50.length;
    // Trim the forecast fitted line to the observed window so the
    // overlay aligns visually with the bands. The fit's smoothed_rate
    // is sized to the forecast horizon (600 mo); we only want the
    // first obsLen months on this chart.
    const fittedForOverlay = forecast?.fitted
      ? {
          ...forecast.fitted,
          smoothed_rate: forecast.fitted.smoothed_rate.slice(0, obsLen),
        }
      : null;
    return {
      ...obs,
      fitted: fittedForOverlay,
    };
  }, [tc, qcStream]);
  const qcXMaxMonths = qcSeries?.p50.length ?? null;

  // Per-stream membership summary (counts, mode, where the list came from).
  const membership = tc?.stream_membership ?? null;
  const streamInfo = useMemo(
    () =>
      MEMBERSHIP_STREAMS.map((s) => {
        const c = streamCounts(wells ?? [], membership, s);
        const block = membership?.[s];
        return {
          stream: s,
          counts: c,
          ratio: tc?.series?.streams?.[s]?.fitted?.mode === "ratio",
          fromRatioCohort: block?.source === "ratio_cohort",
          extras: Object.keys(block?.extra ?? {}),
          switched: c.off > 0 || c.extra > 0,
        };
      }),
    [wells, membership, tc],
  );
  const anySwitched = streamInfo.some((i) => i.switched);
  // The stream-only table: the endpoint's rows, or (older backend) bare
  // api10s from the membership so a stream-only well is never hidden.
  const streamOnlyShown = useMemo<StreamOnlyWell[]>(() => {
    if (streamOnly.length > 0) return streamOnly;
    return streamInfo.flatMap((i) =>
      i.extras.map((a) => ({
        stream: i.stream,
        api10: a,
        well_name: null,
        well_operator: null,
        well_formation: null,
        well_county: null,
        well_first_prod_date: null,
        well_lateral_ft: null,
        well_water_source: null,
        well_wor_total_24: null,
        distance_mi: null,
        added_at: null,
        known: true,
        has_forecast: true,
      })),
    );
  }, [streamOnly, streamInfo]);
  const streamOnlyNoForecast = useMemo(
    () => [...new Set(streamOnlyShown.filter((r) => r.known && !r.has_forecast).map((r) => r.api10))],
    [streamOnlyShown],
  );
  const qcInfo = streamInfo.find((i) => i.stream === qcStream);
  // Water chip: the wells that FEED water (the cohort when nothing is switched).
  const waterFeedApi10s = useMemo(
    () => (wells ?? []).filter((w) => isUsed(w, "water")).map((w) => w.api10),
    [wells],
  );
  const selectedShown = sorted.filter((w) => selected.has(w.api10)).map((w) => w.api10);
  const allShownSelected = sorted.length > 0 && selectedShown.length === sorted.length;

  return (
    <div className="page">
      <header className="review-header" style={{ gap: 12 }}>
        <button type="button" className="link-btn" onClick={onExit}>
          ← back to Type Curve
        </button>
        <strong>{tc?.name ?? "…"}</strong>
        <span className="muted">
          {wells != null ? `${wells.length} wells` : ""}
        </span>
        {loading && <span className="muted">loading…</span>}
        {err && <span className="alert alert-error">{err}</span>}
        <span style={{ flex: 1 }} />
        <a
          className="link-btn"
          href={`#/type-curves/${typeCurveId}/add-wells`}
          title="Open the Map tab with this TC's filter pre-applied so you can stage and add new wells"
        >
          add wells →
        </a>
      </header>

      {missingApi10s.length > 0 && (
        <div
          className="alert"
          style={{
            background: "#fef2f2",
            border: "1px solid #fca5a5",
            color: "#7f1d1d",
            padding: "8px 12px",
            margin: "8px 16px",
            display: "flex",
            alignItems: "center",
            gap: 12,
          }}
        >
          <span style={{ flex: 1 }}>
            {missingApi10s.length} well{missingApi10s.length === 1 ? "" : "s"}{" "}
            in this TC have no oil forecast — typically wells you just
            added from the map. They won't contribute to the bands
            until they're forecast.
          </span>
          <button
            type="button"
            className="btn-primary"
            disabled={busy != null}
            onClick={() => void forecastMissingWells()}
          >
            {busy === "forecasting"
              ? "forecasting…"
              : `Forecast ${missingApi10s.length} well${missingApi10s.length === 1 ? "" : "s"}`}
          </button>
        </div>
      )}
      {overrideStats.total > 0 && (
        <div
          className="alert"
          style={{
            background: "#eff6ff",
            border: "1px solid #93c5fd",
            color: "#1e3a8a",
            padding: "8px 12px",
            margin: "8px 16px",
          }}
        >
          {overrideStats.total} per-well override
          {overrideStats.total === 1 ? "" : "s"} applied across{" "}
          {overrideStats.wells} well{overrideStats.wells === 1 ? "" : "s"}.{" "}
          {tc?.is_stale
            ? "Re-run aggregation (banner above) to fold them into the bands + fitted P50."
            : "The aggregated bands and fitted P50 already reflect these overrides."}
        </div>
      )}
      {tc?.is_stale && (
        <div
          className="alert"
          style={{
            background: "#fef3c7",
            border: "1px solid #f59e0b",
            color: "#78350f",
            padding: "8px 12px",
            margin: "8px 16px",
            display: "flex",
            alignItems: "center",
            gap: 12,
          }}
        >
          <span style={{ flex: 1 }}>
            Underlying inputs have changed since the last aggregation —
            overrides, membership, or both. The bands + fitted P50 are
            out of date.
          </span>
          <button
            type="button"
            className="btn-primary"
            disabled={busy != null}
            onClick={() => void rerunAggregation()}
          >
            {busy === "reaggregate" ? "running…" : "Re-run aggregation"}
          </button>
        </div>
      )}

      {qcSeries && qcXMaxMonths != null && (
        <section
          className="filter-section"
          style={{ margin: "8px 16px", padding: "10px 12px" }}
        >
          <h3 style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <span>Observed vs forecast (QC)</span>
            <span className="muted" style={{ fontWeight: 400 }}>
              empirical bands from production_monthly; bold line is the
              forecast-aggregated fitted P50
            </span>
            <span style={{ flex: 1 }} />
            {STREAMS.map((s) => (
              <button
                key={s}
                type="button"
                className={`tb-btn ${qcStream === s ? "tb-active" : ""}`}
                onClick={() => setQcStream(s)}
              >
                {s}
              </button>
            ))}
            {/* Cohort water-provenance mix — how much of the water fit
                rests on vendor-calculated data. Flag only. */}
            {qcStream === "water" && (
              <WaterSourceCompositionChip
                api10s={waterFeedApi10s.length > 0 ? waterFeedApi10s : tc?.included_api10s ?? []}
              />
            )}
          </h3>
          {qcInfo?.switched && (
            <div className="muted" style={{ fontSize: 13, marginBottom: 6 }}>
              {qcInfo.ratio
                ? `${qcStream} is in ratio mode: the bands here are the whole cohort's; the published ${qcStream} is a ratio fitted on its ${qcInfo.counts.members} wells and applied to the curve's oil.`
                : `${qcStream} bands and fit use the ${qcInfo.counts.members} wells that feed ${qcStream} (as of the last aggregation).`}
            </div>
          )}
          <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
            <TypeCurveChart
              series={qcSeries}
              yAxisType="log"
              yLabel={qcStream === "gas" ? "MCFD / 1000 ft" : "BBL/d / 1000 ft"}
              xLabel="Months since first prod"
              xMaxMonths={qcXMaxMonths}
              title={`${qcStream.toUpperCase()} — rate`}
              width={480}
              height={280}
            />
          </div>
        </section>
      )}

      {wells != null && wells.length > 0 && (
        <section
          className="filter-section"
          style={{ margin: "8px 16px", padding: "10px 12px" }}
        >
          <h3 style={{ display: "flex", alignItems: "baseline", gap: 12 }}>
            <span>Wells feeding each stream</span>
            <span className="muted" style={{ fontWeight: 400 }}>
              oil: all {wells.length} cohort wells. Gas and water can be
              switched off per well — only by you; nothing is switched by a
              rule.
            </span>
          </h3>
          {streamInfo.map((i) => (
            <div key={i.stream} style={{ fontSize: 14, margin: "4px 0" }}>
              <strong>{countLine(i.stream, i.counts)}</strong>
              <span className="muted">
                {" "}
                · {i.ratio ? "ratio vs cum oil" : "Arps"}
                {i.fromRatioCohort &&
                  " · list set by the deal-intake handoff (changing a switch makes it yours)"}
                {!i.ratio && i.switched && i.counts.members < 3 &&
                  " · fewer than 3 wells: re-aggregation will refuse"}
              </span>
            </div>
          ))}
          {streamOnlyShown.length > 0 && (
            <div style={{ marginTop: 8 }}>
              <div style={{ display: "flex", alignItems: "baseline", gap: 12, flexWrap: "wrap" }}>
                <strong style={{ fontSize: 14 }}>Wells that feed one stream only</strong>
                <span className="muted" style={{ fontSize: 13 }}>
                  outside the oil cohort; they teach the ratio, which is applied to
                  this curve&apos;s own oil
                </span>
                {streamOnlyNoForecast.length > 0 && (
                  <button
                    type="button"
                    className="tb-btn"
                    disabled={busy != null}
                    title="These wells have no oil forecast yet, so they do not count toward the ratio fit."
                    onClick={() => void forecastStreamOnly(streamOnlyNoForecast)}
                  >
                    {busy === "forecasting-extra"
                      ? "forecasting…"
                      : `Forecast ${streamOnlyNoForecast.length} without a forecast`}
                  </button>
                )}
              </div>
              <div className="review-table" style={{ maxHeight: 260, overflowY: "auto", marginTop: 4 }}>
                <table>
                  <thead>
                    <tr>
                      <th>feeds</th>
                      <th>api10</th>
                      <th>well name</th>
                      <th>formation</th>
                      <th>operator</th>
                      <th>county</th>
                      <th>First Prod Date</th>
                      <th>lateral (ft)</th>
                      <th>water data</th>
                      <th>water / oil 1–24</th>
                      <th title="Miles from the nearest cohort well in map view. 0 = the laterals cross or overlap in plan.">
                        mi from cohort
                      </th>
                      <th>remove</th>
                    </tr>
                  </thead>
                  <tbody>
                    {streamOnlyShown.map((r) => (
                      <tr key={`${r.stream}:${r.api10}`}>
                        <td>
                          <span className="badge badge-muted">{r.stream}-only</span>
                          {!r.known && (
                            <span className="badge badge-err" title="Not in the local wells table (never synced): it cannot feed the fit.">
                              unknown well
                            </span>
                          )}
                          {r.known && !r.has_forecast && (
                            <span className="badge badge-warn" title="No oil forecast yet: it does not count toward the ratio fit.">
                              no forecast
                            </span>
                          )}
                        </td>
                        <td>{r.api10}</td>
                        <td>{r.well_name ?? "—"}</td>
                        <td>{r.well_formation ?? "—"}</td>
                        <td>{r.well_operator ?? "—"}</td>
                        <td>{r.well_county ?? "—"}</td>
                        <td>{r.well_first_prod_date ?? "—"}</td>
                        <td>{fmtInt(r.well_lateral_ft)}</td>
                        <td>
                          <WaterSourceBadge source={r.well_water_source} />
                        </td>
                        <td>{fmtWor(r.well_wor_total_24)}</td>
                        <td>{r.distance_mi != null ? r.distance_mi.toFixed(1) : "—"}</td>
                        <td>
                          <button
                            type="button"
                            className="link-btn"
                            disabled={busy != null}
                            style={{ color: "#dc2626" }}
                            title={`Stop using ${r.api10} for ${r.stream}. It was never in the oil cohort.`}
                            onClick={() => void applySwitch(r.stream, { remove_extra: [r.api10] })}
                          >
                            remove
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          <div style={{ marginTop: 6, fontSize: 13 }}>
            <a
              className="link-btn"
              href={`#/type-curves/${typeCurveId}/add-wells`}
              title="Open the map for this curve. Stage wells outside the cohort, then choose 'Add as water-only'. Set the water-data filter to measured to see candidates."
            >
              add water-only wells from the map →
            </a>
            <span className="muted">
              {" "}
              (needs water in ratio mode; set the map&apos;s water-data filter to
              &ldquo;measured&rdquo; to see candidates)
            </span>
          </div>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              marginTop: 8,
              flexWrap: "wrap",
            }}
          >
            <span className="muted">
              {selectedShown.length === 0
                ? "Tick wells in the table to switch several at once."
                : `${selectedShown.length} ticked:`}
            </span>
            {selectedShown.length > 0 && (
              <>
                {MEMBERSHIP_STREAMS.slice().reverse().map((s) => (
                  <span key={s} style={{ display: "inline-flex", gap: 4 }}>
                    <button
                      type="button"
                      className="tb-btn"
                      disabled={busy != null || wouldChange(wells, selectedShown, s, false).length === 0}
                      onClick={() => requestSwitch(s, selectedShown, false)}
                    >
                      {s} off
                    </button>
                    <button
                      type="button"
                      className="tb-btn"
                      disabled={busy != null || wouldChange(wells, selectedShown, s, true).length === 0}
                      onClick={() => requestSwitch(s, selectedShown, true)}
                    >
                      {s} on
                    </button>
                  </span>
                ))}
                <button type="button" className="link-btn" onClick={() => setSelected(new Set())}>
                  clear ticks
                </button>
              </>
            )}
            {anySwitched && tc?.is_stale && (
              <span className="muted">
                Switches take effect on the bands when you re-run aggregation.
              </span>
            )}
          </div>
        </section>
      )}

      <div className="review-table" style={{ margin: "0 16px" }}>
        <table>
          <thead>
            <tr>
              <th onClick={(e) => e.stopPropagation()}>
                <input
                  type="checkbox"
                  aria-label="tick all wells shown"
                  checked={allShownSelected}
                  onChange={() =>
                    setSelected(allShownSelected ? new Set() : new Set(sorted.map((w) => w.api10)))
                  }
                />
              </th>
              <Th k="api10" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                api10
              </Th>
              <Th k="well_name" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                well name
              </Th>
              <Th k="formation" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                formation
              </Th>
              <Th k="operator" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                operator
              </Th>
              <Th k="first_prod_date" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                First Prod Date
              </Th>
              <Th k="lateral" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                lateral (ft)
              </Th>
              <Th k="oil_eur" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                Oil EUR (BBL)
              </Th>
              <Th k="oil_eur_per_ft" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                Oil EUR / ft
              </Th>
              <Th k="oil_di" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                Oil Di
              </Th>
              <Th k="gas_di" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                Gas Di
              </Th>
              <Th k="water_di" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                Water Di
              </Th>
              <Th k="water_source" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                water data
              </Th>
              <Th k="wor_total" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                <span title="Total water / total oil over months 1-24 on production (months with oil > 0 and water > 0). BOX and deal-intake leave a well above 15 out of their water analogs. Shown for information: nothing is switched by it.">
                  water / oil 1–24
                </span>
              </Th>
              <Th k="gas_used" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                gas
              </Th>
              <Th k="water_used" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                water
              </Th>
              <Th k="source" sortKey={sortKey} sortDir={sortDir} onClick={clickHeader}>
                source
              </Th>
              <th>exclude</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((w) => {
              const eurOil = numFromPayload(w.oil.payload, "eur");
              const eurPerFt =
                eurOil != null && w.well_lateral_ft
                  ? eurOil / w.well_lateral_ft
                  : null;
              const src = rowSource(w);
              return (
                <tr
                  key={w.api10}
                  className="row-clickable"
                  onClick={() => setOpenApi10(w.api10)}
                >
                  <td onClick={(e) => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      aria-label={`tick ${w.api10}`}
                      checked={selected.has(w.api10)}
                      onChange={() => toggleSelected(w.api10)}
                    />
                  </td>
                  <td>{w.api10}</td>
                  <td>{w.well_name ?? "—"}</td>
                  <td>{w.well_formation ?? "—"}</td>
                  <td>{w.well_operator ?? "—"}</td>
                  <td>{w.well_first_prod_date ?? "—"}</td>
                  <td>{fmtInt(w.well_lateral_ft)}</td>
                  <td>{fmtVol(eurOil)}</td>
                  <td>{eurPerFt != null ? eurPerFt.toFixed(1) : "—"}</td>
                  <td>{fmtDi(diFromPayload(w.oil.payload))}</td>
                  <td>{fmtDi(diFromPayload(w.gas.payload))}</td>
                  <td>{fmtDi(diFromPayload(w.water.payload))}</td>
                  <td>
                    <WaterSourceBadge source={w.well_water_source} worCv={w.well_wor_cv} />
                  </td>
                  <td>{fmtWor(w.well_wor_total_24)}</td>
                  {MEMBERSHIP_STREAMS.map((s) => {
                    const on = isUsed(w, s);
                    const why = offReason(membership, s, w.api10);
                    return (
                      <td key={s} onClick={(e) => e.stopPropagation()}>
                        <button
                          type="button"
                          className={`tb-btn ${on ? "tb-active" : ""}`}
                          disabled={busy != null}
                          style={on ? undefined : { textDecoration: "line-through" }}
                          title={
                            on
                              ? `This well feeds the curve's ${s}. Click to switch it off for ${s} (asks for a reason); it keeps feeding oil.`
                              : `Switched off for ${s}${why ? `: ${why}` : ""}. Click to switch back on.`
                          }
                          onClick={() => requestSwitch(s, [w.api10], !on)}
                        >
                          {on ? "on" : "off"}
                        </button>
                      </td>
                    );
                  })}
                  <td>
                    {src === "override" && (
                      <span className="badge badge-warn">override</span>
                    )}
                    {src === "missing" && (
                      <span className="badge badge-err">missing</span>
                    )}
                    {src === "global" && <span className="muted">global</span>}
                  </td>
                  <td onClick={(e) => e.stopPropagation()}>
                    <button
                      type="button"
                      className="link-btn"
                      disabled={busy != null}
                      style={{ color: "#dc2626" }}
                      title="Remove this well from the type curve (asks for a build-up reason). Bands won't update until you click Re-run aggregation."
                      onClick={() => {
                        setRemoveNote("");
                        setRemoveTarget(w.api10);
                      }}
                    >
                      {busy === `exclude:${w.api10}` ? "removing…" : "remove"}
                    </button>
                  </td>
                </tr>
              );
            })}
            {!loading && sorted.length === 0 && (
              <tr>
                <td colSpan={18} className="muted" style={{ textAlign: "center" }}>
                  No wells in this type curve.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {removeTarget && (
        <div className="modal-backdrop" onClick={() => setRemoveTarget(null)}>
          <div
            className="modal"
            style={{ maxWidth: 420 }}
            onClick={(e) => e.stopPropagation()}
          >
            <header className="modal-header">
              <strong>Remove {removeTarget}</strong>
              <button
                type="button"
                className="link-btn"
                onClick={() => setRemoveTarget(null)}
              >
                close
              </button>
            </header>
            <div className="modal-body" style={{ display: "grid", gap: 12 }}>
              <span className="muted" style={{ fontSize: 14 }}>
                The reason lands on the curve&apos;s build-up sheet
                (post-save removal).
              </span>
              <ExclusionReasonControl
                code={removeCode}
                note={removeNote}
                autoFocusNote
                onChange={(code, note) => {
                  setRemoveCode(code);
                  setRemoveNote(note);
                }}
              />
              <div className="param-actions">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={busy != null}
                  onClick={() => {
                    const target = removeTarget;
                    setRemoveTarget(null);
                    void excludeWell(target, {
                      code: removeCode,
                      note: removeNote,
                    });
                  }}
                >
                  Remove well
                </button>
                <button
                  type="button"
                  className="tb-btn"
                  onClick={() => setRemoveTarget(null)}
                >
                  Cancel
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {switchOff && (
        <div className="modal-backdrop" onClick={() => setSwitchOff(null)}>
          <div
            className="modal"
            style={{ maxWidth: 460 }}
            onClick={(e) => e.stopPropagation()}
          >
            <header className="modal-header">
              <strong>
                Switch {switchOff.stream} off on {switchOff.api10s.length} well
                {switchOff.api10s.length === 1 ? "" : "s"}
              </strong>
              <button type="button" className="link-btn" onClick={() => setSwitchOff(null)}>
                close
              </button>
            </header>
            <div className="modal-body" style={{ display: "grid", gap: 12 }}>
              <span className="muted" style={{ fontSize: 14 }}>
                {switchOff.api10s.length === 1
                  ? `${switchOff.api10s[0]} stays in the cohort and keeps feeding oil${switchOff.stream === "water" ? " and gas" : " and water"}.`
                  : `These wells stay in the cohort and keep feeding oil${switchOff.stream === "water" ? " and gas" : " and water"}.`}{" "}
                One reason covers the set. The bands change when you re-run
                aggregation.
              </span>
              <label style={{ display: "grid", gap: 4 }}>
                <span>Reason</span>
                <select value={switchCode} onChange={(e) => setSwitchCode(e.target.value)}>
                  <option value="" disabled>
                    choose a reason…
                  </option>
                  {reasonsFor(switchOff.stream).map((r) => (
                    <option key={r.code} value={r.code}>
                      {r.label}
                    </option>
                  ))}
                </select>
              </label>
              <label style={{ display: "grid", gap: 4 }}>
                <span>Note{switchCode === "other" ? " (required)" : " (optional)"}</span>
                <input
                  type="text"
                  maxLength={500}
                  value={switchNote}
                  onChange={(e) => setSwitchNote(e.target.value)}
                />
              </label>
              <div className="param-actions">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={
                    busy != null ||
                    switchCode === "" ||
                    (switchCode === "other" && switchNote.trim() === "")
                  }
                  onClick={() => {
                    const t = switchOff;
                    setSwitchOff(null);
                    void applySwitch(t.stream, {
                      exclude: t.api10s,
                      code: switchCode,
                      note: switchNote.trim() === "" ? null : switchNote.trim(),
                    });
                  }}
                >
                  Switch off
                </button>
                <button type="button" className="tb-btn" onClick={() => setSwitchOff(null)}>
                  Cancel
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {openWell && tc && (
        <ForecastDetailModal
          api10={openWell.api10}
          forecasts={buildModalForecasts(openWell)}
          onClose={() => setOpenApi10(null)}
          onSaved={() => {
            /* Saves in TC context go through onOverrideChanged below. */
          }}
          onPrev={onPrev}
          onNext={onNext}
          position={
            openIndex >= 0
              ? { index: openIndex + 1, total: sorted.length }
              : undefined
          }
          tcContext={{
            id: tc.id,
            name: tc.name,
            sourceByStream: {
              oil: openWell.oil.source,
              gas: openWell.gas.source,
              water: openWell.water.source,
            },
            onOverrideChanged: handleOverrideChanged,
          }}
        />
      )}
    </div>
  );
}


// PDP review tab: forecasts fit on seller data-room DAILY production
// (backend app/forecasting/daily.py), deal-scoped in pdp_forecasts —
// never the global forecasts table.
//
// Flow: pick deal -> pick data room (saved to deals.pdp_config) -> Sync
// (copy the room's daily rows) -> Run forecast -> review WELL BY WELL:
// the queue (left) orders shut-in, then flagged, then clean wells; the
// review pane (right) shows oil, gas and water together. "Accept & next"
// (A) locks every stream of the well and jumps to the next unsigned
// well; N / P step without locking. "Accept clean wells" bulk-locks every
// unsigned well with no flag beyond at_bound. Manual params, windows and
// locks survive every re-run.
//
// Deals with NO data room use the same review on a second source: PDP
// forecasts from public MONTHLY production (backend
// app/forecasting/pdp_monthly.py, scope = Land's well_interests). The
// queue is then ordered by net oil rate, the override is manual
// parameters (no fit window), and a well can be EXCLUDED from the drop.
// The source switch sits next to the deal picker.
//
// Conventions on screen: Di is NOMINAL per year with the 1-yr effective
// alongside (anchor = from the params' t = 0; fwd = the year after
// data_through). Rates are producing-day; volumes are calendar (x uptime).
// Remaining = data_through -> first prod + 50 yr (raw technical, no
// economic limit).

import {
  type RefObject,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { listDeals, type DealSummary } from "../api/deals";
import {
  PDP_FLAG_SHORT,
  PDP_FLAG_TEXT,
  STREAM_COLOR,
  excludeMonthlyWells,
  fetchPdpMonthlySeries,
  fetchPdpSeries,
  getPdpConfig,
  listPdpForecasts,
  listPdpMonthlyForecasts,
  listVdrSources,
  lockMonthlyWells,
  lockWells,
  patchPdpForecast,
  patchPdpMonthlyForecast,
  putPdpConfig,
  putWellUptime,
  runPdpForecast,
  runPdpMonthlyForecast,
  suggestPdpMonthly,
  syncPdp,
  type PdpPatch,
  type PdpRow,
  type PdpSeries,
  type PdpStream,
  type PdpSuggestion,
  type VdrSource,
} from "../api/pdp";
import { PdpExportPanel } from "../components/PdpExportPanel";
import { PdpHelp } from "../components/PdpHelp";
import { PdpStreamPanel } from "../components/PdpStreamPanel";
import {
  cleanMonthly,
  cleanUnsigned,
  filterMonthly,
  groupWells,
  nextUnsigned,
  orderMonthlyQueue,
  orderQueue,
  stepQueue,
  unforecast,
  wellFlags,
  wellStatus,
  type MonthlyFilter,
  type QueueWell,
} from "../pdp/reviewQueue";
import { useMapStore } from "../store/mapStore";

const STREAMS: PdpStream[] = ["oil", "gas", "water"];

function kvol(v: number): string {
  return (v / 1000).toLocaleString(undefined, {
    maximumFractionDigits: 1,
    minimumFractionDigits: 1,
  });
}

function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName;
  return (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    el.isContentEditable
  );
}

const STATUS_MARK: Record<string, string> = {
  signed: "✓",
  partial: "◐",
  open: "",
};

export function PdpPage() {
  const dealId = useMapStore((s) => s.pdpDealId);
  const setDealId = useMapStore((s) => s.setPdpDealId);
  const source = useMapStore((s) => s.pdpSource);
  const setSource = useMapStore((s) => s.setPdpSource);
  const monthly = source === "monthly";
  const selection = useMapStore((s) => s.pdpSelection);
  const setSelection = useMapStore((s) => s.setPdpSelection);
  const current = selection?.api10 ?? null;
  const helpOpen = useMapStore((s) => s.pdpHelpOpen);
  const setHelpOpen = useMapStore((s) => s.setPdpHelpOpen);
  const select = useCallback(
    (api10: string | null) =>
      setSelection(api10 ? { api10, stream: "oil" } : null),
    [setSelection],
  );

  const [deals, setDeals] = useState<DealSummary[]>([]);
  const [sources, setSources] = useState<VdrSource[]>([]);
  const [vdrId, setVdrId] = useState<string>("");
  const [includePdnp, setIncludePdnp] = useState(false);
  const [rows, setRows] = useState<PdpRow[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [showExport, setShowExport] = useState(false);
  const [filter, setFilter] = useState<MonthlyFilter>("all");

  useEffect(() => {
    listDeals()
      .then(setDeals)
      .catch((e: unknown) => setError(String(e)));
    listVdrSources()
      .then(setSources)
      .catch((e: unknown) => setError(String(e)));
  }, []);

  useEffect(() => {
    if (!dealId) return;
    let cancelled = false;
    void (async () => {
      try {
        const cfg = await getPdpConfig(dealId);
        if (!cancelled) {
          setVdrId(cfg?.vdr_id ?? "");
          setIncludePdnp(!!cfg?.include_pdnp);
        }
        if (source === null) {
          // First look at this deal: a data room means the daily source;
          // otherwise monthly when a monthly run exists.
          const m = cfg?.vdr_id ? [] : await listPdpMonthlyForecasts(dealId);
          if (!cancelled) {
            setRows([]);
            setSource(m.length > 0 ? "monthly" : "daily");
          }
          return;
        }
        const r =
          source === "monthly"
            ? await listPdpMonthlyForecasts(dealId)
            : await listPdpForecasts(dealId);
        if (!cancelled) setRows(r);
      } catch (e) {
        if (!cancelled) setError(String(e));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [dealId, reload, source, setSource]);

  // `all` = every forecast well of the source; `queue` = what the table
  // shows and N / P / Accept walk (the monthly filter narrows it).
  const all = useMemo(
    () =>
      monthly ? orderMonthlyQueue(groupWells(rows)) : orderQueue(groupWells(rows)),
    [rows, monthly],
  );
  const queue = useMemo(
    () => (monthly ? filterMonthly(all, filter) : all),
    [all, monthly, filter],
  );
  // Wells with no forecast on any stream (too young to fit) are listed so
  // they can be set by hand, but they are not in the drop.
  const forecastWells = all.filter((w) => !unforecast(w));
  const nUnforecast = all.length - forecastWells.length;
  const inDrop = forecastWells.filter((w) => !w.excluded);
  const signed = inDrop.filter((w) => wellStatus(w) === "signed").length;
  const nExcluded = forecastWells.length - inDrop.length;
  const clean = useMemo(
    () => (monthly ? cleanMonthly(queue) : cleanUnsigned(queue)),
    [queue, monthly],
  );
  const currentWell = all.find((w) => w.api10 === current) ?? null;
  const netOil = useMemo(
    () => inDrop.reduce((a, w) => a + (w.net ?? 0), 0),
    [inDrop],
  );

  const totals = useMemo(() => {
    const t: Record<PdpStream, { cum: number; rem: number }> = {
      oil: { cum: 0, rem: 0 },
      gas: { cum: 0, rem: 0 },
      water: { cum: 0, rem: 0 },
    };
    for (const r of rows) {
      if (r.excluded || r.method === "none") continue;
      t[r.stream].cum += r.cum_to_date;
      t[r.stream].rem += r.remaining;
    }
    return t;
  }, [rows]);

  const run = useCallback(
    async (label: string, fn: () => Promise<string | null>) => {
      setBusy(label);
      setError(null);
      setMessage(null);
      try {
        const msg = await fn();
        if (msg) setMessage(msg);
        setReload((n) => n + 1);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setBusy(null);
      }
    },
    [],
  );

  const saveConfig = () =>
    dealId &&
    void run("saving", async () => {
      // Only the data room — the backend merges, so stored uptime
      // overrides and export settings are kept.
      await putPdpConfig(dealId, { vdr_id: vdrId, include_pdnp: includePdnp });
      return `data room ${vdrId} saved for this deal`;
    });

  const doSync = () =>
    dealId &&
    void run("syncing", async () => {
      const r = await syncPdp(dealId);
      return `synced ${r.wells} wells, ${r.rows.toLocaleString()} days, data through ${r.data_through ?? "—"}`;
    });

  const doForecast = () =>
    dealId &&
    void run("forecasting", async () => {
      if (monthly) {
        const m = await runPdpMonthlyForecast(dealId);
        const counts = Object.entries(m.by_status)
          .map(([k, v]) => `${v} ${k.replace("_", "-")}`)
          .join(", ");
        return `${m.n_interest_wells} interest wells through ${m.as_of_month}: ${counts}; ${m.streams_kept} manual or locked streams kept`;
      }
      const r = await runPdpForecast(dealId);
      return Object.entries(r.counts)
        .map(([k, v]) => `${v} ${k.replace("_", " ")}`)
        .join(", ");
    });

  const patch = (stream: PdpStream, body: PdpPatch, label: string) =>
    dealId &&
    current &&
    void run(label, async () => {
      await (monthly ? patchPdpMonthlyForecast : patchPdpForecast)(
        dealId,
        current,
        stream,
        body,
      );
      return null;
    });

  const setUptime = (api10: string, v: number | null) =>
    dealId &&
    void run("uptime", async () => {
      await putWellUptime(dealId, api10, v);
      return v === null ? "uptime override cleared" : `uptime set to ${v}`;
    });

  const lock = monthly ? lockMonthlyWells : lockWells;

  const accept = useCallback(() => {
    if (!dealId || !current || busy) return;
    if (currentWell && unforecast(currentWell)) return; // nothing to lock
    const next = nextUnsigned(queue, current);
    void run("accepting", async () => {
      await lock(dealId, [current]);
      select(next);
      return next ? null : "every well is signed off";
    });
  }, [dealId, current, busy, queue, run, select, lock, currentWell]);

  const unlockWell = () =>
    dealId &&
    current &&
    void run("unlocking", async () => {
      await lock(dealId, [current], false);
      return null;
    });

  // Monthly source: manual parameters borrowed from same-bench offsets
  // for a stream with no forecast. Fills the stream's form; stores nothing.
  const suggest = async (stream: PdpStream): Promise<PdpSuggestion | null> => {
    if (!dealId || !current) return null;
    setError(null);
    try {
      return await suggestPdpMonthly(dealId, current, stream);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    }
  };

  // Monthly source: keep a well out of the v2 package (or put it back).
  const setExcluded = (api10: string, excluded: boolean) =>
    dealId &&
    void run(excluded ? "excluding" : "including", async () => {
      await excludeMonthlyWells(dealId, [api10], excluded);
      return excluded
        ? "well left out of the drop (its forecast is kept)"
        : "well back in the drop";
    });

  const acceptClean = () => {
    if (!dealId || clean.length === 0) return;
    const names = clean.map((w) => `  • ${w.name}`).join("\n");
    if (
      !window.confirm(
        `Lock every stream of these ${clean.length} clean wells?\n\n${names}`,
      )
    )
      return;
    void run("accepting clean wells", async () => {
      const r = await lock(
        dealId,
        clean.map((w) => w.api10),
      );
      return `signed off ${r.wells} clean wells (${r.changed} streams locked)`;
    });
  };

  // Keyboard: A accept & next, N next, P previous (ignored while typing).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || isTyping(e.target)) return;
      if (e.key === "?") {
        e.preventDefault();
        setHelpOpen(!helpOpen);
        return;
      }
      const k = e.key.toLowerCase();
      if (k === "a") {
        e.preventDefault();
        accept();
      } else if (k === "n" || k === "p") {
        e.preventDefault();
        select(stepQueue(queue, current, k === "n" ? 1 : -1));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [accept, queue, current, select, helpOpen, setHelpOpen]);

  const firstRow = rows[0] ?? null;

  return (
    <div className="page pdp-page">
      <div className="pdp-toolbar">
        <label className="toolbar-group">
          <span className="toolbar-label">Deal</span>
          <select
            value={dealId ?? ""}
            onChange={(e) => setDealId(e.target.value || null)}
          >
            <option value="">— pick a deal —</option>
            {deals.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}
              </option>
            ))}
          </select>
        </label>
        <label
          className="toolbar-group"
          title="Seller daily = forecasts fit on the data room's daily production. Public monthly = deals with no data room: every well in Land's well_interests, fit on warehouse monthly production."
        >
          <span className="toolbar-label">Source</span>
          <select
            value={source ?? "daily"}
            disabled={!dealId || !!busy}
            onChange={(e) =>
              setSource(e.target.value === "monthly" ? "monthly" : "daily")
            }
          >
            <option value="daily">Seller daily (data room)</option>
            <option value="monthly">Public monthly</option>
          </select>
        </label>
        {!monthly && (
        <>
        <label className="toolbar-group">
          <span className="toolbar-label">Data room</span>
          <select
            value={vdrId}
            onChange={(e) => setVdrId(e.target.value)}
            disabled={!dealId}
          >
            <option value="">—</option>
            {sources.map((s) => (
              <option key={s.vdr_id} value={s.vdr_id}>
                {s.vdr_id} ({s.n_wells} wells, through {s.data_through ?? "?"})
              </option>
            ))}
          </select>
        </label>
        <label
          className="toolbar-group"
          title="Seller 2PDNP wells convey: they get a sheet (zero forecast unless you set a restart). Save, then Sync daily."
        >
          <input
            type="checkbox"
            checked={includePdnp}
            disabled={!dealId}
            onChange={(e) => setIncludePdnp(e.target.checked)}
          />{" "}
          Include PDNP
        </label>
        <button
          type="button"
          className="tb-btn"
          disabled={!dealId || !vdrId || !!busy}
          onClick={saveConfig}
        >
          Save
        </button>
        <button
          type="button"
          className="tb-btn"
          disabled={!dealId || !!busy}
          onClick={doSync}
        >
          Sync daily
        </button>
        </>
        )}
        <button
          type="button"
          className="tb-btn-primary"
          disabled={!dealId || !!busy}
          onClick={doForecast}
          title={
            monthly
              ? "Refit every well in Land's well_interests from warehouse monthly production (about a minute). Manual parameters, locks and exclusions are kept."
              : undefined
          }
        >
          {monthly ? "Run monthly forecast" : "Run forecast"}
        </button>
        {!monthly && (
          <button
            type="button"
            className="tb-btn"
            disabled={!dealId || rows.length === 0}
            onClick={() => setShowExport((v) => !v)}
          >
            Export to Blue Ox…
          </button>
        )}
        <button
          type="button"
          className={helpOpen ? "tb-btn tb-active" : "tb-btn"}
          onClick={() => setHelpOpen(!helpOpen)}
          title="Instructions (?)"
        >
          How it works <kbd>?</kbd>
        </button>
        {busy && <span className="status-pill status-running">{busy}…</span>}
        {rows.length > 0 && (
          <span className="pdp-totals">
            {STREAMS.map((s) => (
              <span
                key={s}
                title="cum to date / remaining (uptime-applied, to first prod + 50 yr)"
              >
                <span
                  className="swatch"
                  style={{ background: STREAM_COLOR[s] }}
                />{" "}
                {s}: {kvol(totals[s].cum)} /{" "}
                <strong>{kvol(totals[s].rem)}</strong>{" "}
                {s === "gas" ? "MMcf" : "Mbbl"}
              </span>
            ))}
            {monthly && (
              <span title="trailing-6-month calendar-day oil rate × NRI, wells in the drop">
                net oil <strong>{netOil.toFixed(1)}</strong> bbl/d
              </span>
            )}
            {firstRow && (
              <span className="muted">
                data through{" "}
                {monthly
                  ? rows
                      .reduce((a, r) => (r.data_through > a ? r.data_through : a), "")
                      .slice(0, 7)
                  : firstRow.data_through}
              </span>
            )}
          </span>
        )}
      </div>
      {helpOpen && <PdpHelp onClose={() => setHelpOpen(false)} />}
      {showExport && dealId && !monthly && (
        <PdpExportPanel dealId={dealId} onClose={() => setShowExport(false)} />
      )}
      {error && <div className="alert alert-error">{error}</div>}
      {message && <div className="alert pdp-message">{message}</div>}

      <div className="pdp-body">
        <div className="pdp-wells">
          {all.length > 0 && (
            <div className="pdp-queue-head">
              <div
                className="pdp-progress"
                title="wells with every stream locked"
              >
                <div
                  className="pdp-progress-bar"
                  style={{
                    width: `${(100 * signed) / Math.max(inDrop.length, 1)}%`,
                  }}
                />
                <span>
                  {signed} of {inDrop.length} wells signed off
                  {nExcluded > 0 ? ` · ${nExcluded} excluded` : ""}
                  {nUnforecast > 0 ? ` · ${nUnforecast} not forecast` : ""}
                </span>
              </div>
              {monthly && (
                <select
                  value={filter}
                  onChange={(e) => setFilter(e.target.value as MonthlyFilter)}
                  title="which wells the queue lists; N / P / Accept walk the listed wells"
                >
                  <option value="all">All {all.length}</option>
                  <option value="top100">Top 100 by net oil</option>
                  <option value="oilFlagged">Oil flagged</option>
                  <option value="flagged">Any stream flagged</option>
                  <option value="open">Not signed off</option>
                  <option value="unforecast">
                    Not forecast ({nUnforecast})
                  </option>
                </select>
              )}
              <button
                type="button"
                className="tb-btn"
                disabled={!!busy || clean.length === 0}
                onClick={acceptClean}
                title={
                  monthly
                    ? "Lock every stream of each listed, unsigned well with no flag at all"
                    : "Lock every stream of each unsigned well with no flag beyond at-bound"
                }
              >
                Accept clean wells ({clean.length})
              </button>
            </div>
          )}
          <table className="pdp-table">
            <thead>
              <tr>
                <th />
                <th>Well</th>
                <th>Bench</th>
                {monthly && (
                  <th title="trailing-6-month calendar-day oil rate × NRI, bbl/d">
                    Net oil
                  </th>
                )}
                <th title="remaining oil, Mbbl">Oil rem</th>
                <th>Flags</th>
              </tr>
            </thead>
            <tbody>
              {queue.map((w) => {
                const st = wellStatus(w);
                return (
                  <tr
                    key={w.api10}
                    className={[
                      w.api10 === current ? "row-selected" : "",
                      st === "signed" || w.excluded || unforecast(w)
                        ? "row-signed"
                        : "",
                    ].join(" ")}
                    onClick={() => select(w.api10)}
                    style={{ cursor: "pointer" }}
                  >
                    <td
                      className="pdp-status"
                      title={
                        unforecast(w)
                          ? "no forecast — set manual parameters to put it in the drop"
                          : w.excluded
                            ? "excluded from the drop"
                            : st
                      }
                    >
                      {unforecast(w) ? "∅" : w.excluded ? "✕" : STATUS_MARK[st]}
                    </td>
                    <td
                      title={w.api10}
                      style={
                        w.excluded ? { textDecoration: "line-through" } : undefined
                      }
                    >
                      {w.name}
                    </td>
                    <td>{w.bench ?? "—"}</td>
                    {monthly && <td>{(w.net ?? 0).toFixed(2)}</td>}
                    <td>
                      {w.byStream.oil ? kvol(w.byStream.oil.remaining) : "—"}
                    </td>
                    <td>
                      {wellFlags(w).map((f) => (
                        <span
                          key={f}
                          className="badge badge-warn"
                          title={PDP_FLAG_TEXT[f] ?? f}
                        >
                          {PDP_FLAG_SHORT[f] ?? f}
                        </span>
                      ))}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {dealId && rows.length === 0 && !busy && (
            <p className="muted">
              {monthly
                ? "No monthly PDP forecast yet — store Land's package on the deal (Blue Ox drop screen), then Run monthly forecast."
                : "No PDP forecasts yet — pick the data room, Save, Sync daily, then Run forecast."}
            </p>
          )}
        </div>

        <div className="pdp-detail">
          {currentWell && dealId ? (
            <WellReview
              dealId={dealId}
              well={currentWell}
              busy={!!busy}
              monthly={monthly}
              onExclude={setExcluded}
              onSuggest={suggest}
              position={
                queue.findIndex((w) => w.api10 === currentWell.api10) + 1
              }
              total={queue.length}
              onAccept={accept}
              onStep={(step) => select(stepQueue(queue, current, step))}
              onUnlock={unlockWell}
              onPatch={patch}
              onUptime={setUptime}
            />
          ) : (
            <p className="muted">
              {queue.length > 0 ? (
                <>
                  Select a well, or press <kbd>N</kbd> to start at the top of
                  the queue. Press <kbd>?</kbd> for instructions.
                </>
              ) : (
                "Select a deal to review its PDP forecasts."
              )}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

function useElementWidth<T extends HTMLElement>(): [RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(760);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.max(480, Math.floor(entry.contentRect.width)));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

interface ReviewProps {
  dealId: string;
  well: QueueWell;
  busy: boolean;
  position: number;
  total: number;
  onAccept: () => void;
  onStep: (step: 1 | -1) => void;
  onUnlock: () => void;
  onPatch: (stream: PdpStream, body: PdpPatch, label: string) => void;
  onUptime: (api10: string, v: number | null) => void;
  monthly: boolean;
  onExclude: (api10: string, excluded: boolean) => void;
  onSuggest: (stream: PdpStream) => Promise<PdpSuggestion | null>;
}

function WellReview({
  dealId,
  well,
  busy,
  position,
  total,
  onAccept,
  onStep,
  onUnlock,
  onPatch,
  onUptime,
  monthly,
  onExclude,
  onSuggest,
}: ReviewProps) {
  const [series, setSeries] = useState<Partial<Record<PdpStream, PdpSeries>>>(
    {},
  );
  const [ref, width] = useElementWidth<HTMLDivElement>();
  const streams = STREAMS.filter((s) => well.byStream[s]);
  const status = wellStatus(well);
  const noForecast = unforecast(well);
  const first = streams
    .map((s) => well.byStream[s])
    .find((r): r is PdpRow => r !== undefined);
  const [uptime, setUptime] = useState(
    first ? first.uptime_factor.toFixed(3) : "",
  );

  // Re-fetch the charts only when a fit actually changes (not on lock
  // toggles or unrelated reloads): the key covers every series input.
  const fetchKey = JSON.stringify([
    well.api10,
    streams.map((s) => {
      const r = well.byStream[s];
      return r
        ? [
            s,
            r.method,
            r.qi,
            r.Di,
            r.b,
            r.anchor_date,
            r.fit_start_date,
            r.uptime_factor,
          ]
        : [s];
    }),
  ]);
  useEffect(() => {
    let cancelled = false;
    const [api10, keyed] = JSON.parse(fetchKey) as [
      string,
      Array<[PdpStream, ...unknown[]]>,
    ];
    setSeries({});
    void Promise.all(
      keyed.map(
        async ([s]) =>
          [
            s,
            await (monthly ? fetchPdpMonthlySeries : fetchPdpSeries)(
              dealId,
              api10,
              s,
            ),
          ] as const,
      ),
    )
      .then((pairs) => {
        if (!cancelled) setSeries(Object.fromEntries(pairs));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [dealId, fetchKey, monthly]);

  const uptimeNow = first?.uptime_factor;
  useEffect(() => {
    if (uptimeNow !== undefined) setUptime(uptimeNow.toFixed(3));
  }, [uptimeNow]);

  const missing = STREAMS.filter((s) => !well.byStream[s]);

  return (
    <div className="pdp-review" ref={ref}>
      <div className="pdp-review-head">
        <div>
          <strong>{well.name}</strong>{" "}
          <span className="muted">
            {well.api10} · {well.bench ?? "—"} ·{" "}
            {position > 0 ? `${position} of ${total}` : "not in this list"}
          </span>{" "}
          {well.excluded && (
            <span className="badge badge-warn">excluded from the drop</span>
          )}{" "}
          {noForecast && (
            <span className="badge badge-warn">not forecast</span>
          )}{" "}
          {status === "signed" && (
            <span className="badge badge-ok">signed off</span>
          )}
          {status === "partial" && (
            <span className="badge badge-info">partly locked</span>
          )}
        </div>
        <div className="pdp-review-actions">
          <button
            type="button"
            className="tb-btn"
            onClick={() => onStep(-1)}
            title="previous well (P)"
          >
            ◀ Prev <kbd>P</kbd>
          </button>
          <button
            type="button"
            className="tb-btn"
            onClick={() => onStep(1)}
            title="next well, no lock (N)"
          >
            Next <kbd>N</kbd> ▶
          </button>
          {status !== "open" && (
            <button
              type="button"
              className="tb-btn"
              disabled={busy}
              onClick={onUnlock}
            >
              Unlock well
            </button>
          )}
          {monthly && !noForecast && (
            <button
              type="button"
              className="tb-btn"
              disabled={busy}
              onClick={() => onExclude(well.api10, !well.excluded)}
              title="An excluded well is not written to the v2 package, so Blue Ox does not value it. Its forecast is kept and still refits on a re-run."
            >
              {well.excluded ? "Include in drop" : "Exclude from drop"}
            </button>
          )}
          <button
            type="button"
            className="tb-btn-primary"
            disabled={busy || status === "signed" || noForecast}
            onClick={onAccept}
            title="lock oil, gas and water as they stand and go to the next unsigned well (A)"
          >
            Accept &amp; next <kbd>A</kbd>
          </button>
        </div>
      </div>
      {first && monthly && (
        <div className="pdp-uptime-row">
          <span className="muted">
            {first.operator ?? "—"} · NRI{" "}
            {(100 * (first.nri ?? 0)).toFixed(4)}% · WI{" "}
            {(100 * (first.wi ?? 0)).toFixed(4)}% · net oil{" "}
            <strong>{(first.net_oil_rate ?? 0).toFixed(2)}</strong> bbl/d ·
            public monthly data through {first.data_through.slice(0, 7)} ·
            calendar-day rates (downtime is in the level)
            {first.well_status === "skipped"
              ? ` · not forecast: ${first.skip_reason ?? "no reason recorded"}`
              : first.well_status && first.well_status !== "producing"
                ? ` · ${first.well_status.replace("_", "-")}: zero forecast`
                : ""}
          </span>
        </div>
      )}
      {first && !monthly && (
        <div className="pdp-uptime-row">
          <span className="muted">
            Well uptime {first.uptime_factor.toFixed(3)}
            {first.uptime_basis.override !== undefined
              ? ` (override; computed ${first.uptime_basis.factor.toFixed(3)})`
              : ` (routine downtime; ${first.uptime_basis.event_days} event days excluded)`}{" "}
            · data through {first.data_through}
          </span>
          <input
            className="tweak-input"
            value={uptime}
            onChange={(e) => setUptime(e.target.value)}
            disabled={busy}
          />
          <button
            type="button"
            className="tb-btn"
            disabled={
              busy || !(parseFloat(uptime) > 0 && parseFloat(uptime) <= 1)
            }
            onClick={() => onUptime(well.api10, parseFloat(uptime))}
          >
            Override
          </button>
          <button
            type="button"
            className="tb-btn"
            disabled={busy || first.uptime_basis.override === undefined}
            onClick={() => onUptime(well.api10, null)}
          >
            Use computed
          </button>
        </div>
      )}
      {streams.map((s) => {
        const row = well.byStream[s];
        return row ? (
          <PdpStreamPanel
            key={s}
            row={row}
            series={series[s] ?? null}
            busy={busy}
            chartWidth={Math.min(width - 4, 1100)}
            onPatch={onPatch}
            monthly={monthly}
            onSuggest={monthly ? onSuggest : undefined}
          />
        ) : null;
      })}
      {missing.length > 0 && (
        <p className="muted">
          No {missing.join(" / ")} forecast for this well
          {monthly
            ? " (Texas water is a vendor allocation and is not forecast; other streams: still near their peak or no production)."
            : " (no production on that stream)."}
        </p>
      )}
    </div>
  );
}

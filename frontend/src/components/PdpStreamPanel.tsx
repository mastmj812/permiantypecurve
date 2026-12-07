// One stream's review block inside the well-level PDP review (oil, gas
// and water stack on one screen — no stream switching). Chart + readout
// + flags + compact edit row; clicking the chart picks the fit-window
// start for THIS stream. Di is shown nominal with the 1-yr effective.

import { useEffect, useState } from "react";

import {
  PDP_FLAG_TEXT as FLAG_TEXT,
  PDP_METHOD_LABEL as METHOD_LABEL,
  STREAM_COLOR,
  effectiveFromNominal,
  reanchor,
  type PdpDonors,
  type PdpPatch,
  type PdpRow,
  type PdpSeries,
  type PdpStream,
  type PdpSuggestion,
} from "../api/pdp";
import { PdpChart } from "./PdpChart";

function pct(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${(100 * v).toFixed(1)}%`;
}

function kvol(v: number): string {
  return (v / 1000).toLocaleString(undefined, {
    maximumFractionDigits: 1,
    minimumFractionDigits: 1,
  });
}

interface Props {
  row: PdpRow;
  series: PdpSeries | null;
  busy: boolean;
  chartWidth: number;
  onPatch: (stream: PdpStream, body: PdpPatch, label: string) => void;
  // Public-monthly source: calendar-day rates, no fit window (a window
  // would restart the fit clock) — the override is manual parameters.
  monthly?: boolean;
  // Monthly source, a stream with no forecast: fetch manual parameters
  // borrowed from same-bench offsets (null = it failed; the page shows why).
  onSuggest?: (stream: PdpStream) => Promise<PdpSuggestion | null>;
}

export function PdpStreamPanel({
  row,
  series,
  busy,
  chartWidth,
  onPatch,
  monthly = false,
  onSuggest,
}: Props) {
  const stream = row.stream;
  const locked = row.locked;
  // Monthly source: the stream produces and has no forecast yet — the
  // panel is the chart of reported rates plus the manual form.
  const none = row.method === "none";
  const [fitStart, setFitStart] = useState(row.fit_start_date ?? "");
  const [qi, setQi] = useState(
    row.method === "none" ? "" : row.qi.toFixed(1),
  );
  const [di, setDi] = useState(
    row.method === "none" ? "" : row.Di.toFixed(3),
  );
  const [b, setB] = useState(row.b.toFixed(3));
  const [anchor, setAnchor] = useState(row.anchor_date);
  // The offset suggestion last put in the form, as typed (so Apply can
  // tell whether the numbers are still the suggestion's).
  const [suggested, setSuggested] = useState<{
    qi: string;
    di: string;
    b: string;
    anchor: string;
    basis: PdpDonors;
  } | null>(null);
  const [suggesting, setSuggesting] = useState(false);

  useEffect(() => {
    setFitStart(row.fit_start_date ?? "");
    setQi(row.method === "none" ? "" : row.qi.toFixed(1));
    setDi(row.method === "none" ? "" : row.Di.toFixed(3));
    setB(row.b.toFixed(3));
    setAnchor(row.anchor_date);
    setSuggested(null);
  }, [row]);

  const manualEff =
    Number.isFinite(parseFloat(di)) && Number.isFinite(parseFloat(b))
      ? effectiveFromNominal(parseFloat(di), parseFloat(b))
      : null;
  const flags = row.review_flags.filter((f) => f !== "at_bound");
  const breaks = row.breaks.filter(
    (x) => !x.early_life && x.material !== false,
  );
  const donors = row.diagnostics.donors;
  const unit = stream === "gas" ? "MMcf" : "Mbbl";
  const rateUnit = stream === "gas" ? "Mcf/d" : "bbl/d";
  // Monthly source: say so when the reported water is not a meter. Not a
  // review flag — there is nothing to fix, only something to know.
  const waterNote =
    monthly && stream === "water" && row.water_source !== "measured"
      ? row.water_source === "calculated"
        ? {
            label: "vendor-calculated water",
            title:
              "This well's reported water is a vendor calculation (a fixed ratio to another stream), not a meter. The volume is of the right order for disposal cost; its month-to-month shape is not measured, so do not judge the fit like a measured stream.",
          }
        : {
            label: `water source: ${row.water_source ?? "unclassified"}`,
            title:
              "The warehouse could not classify this well's reported water as measured or calculated.",
          }
      : null;
  const yearsToThrough =
    (Date.parse(row.data_through) - Date.parse(row.anchor_date)) /
    (365.25 * 86_400_000);
  // Same curve restated at the last reported month: the natural starting
  // point for editing an old well (qi = today's model rate, Di = today's).
  // No forecast yet: start from what the well is doing now. Di is the
  // engineer's call — there is no fit to take it from.
  const startFromTrailing = () => {
    setQi((row.trailing_rate ?? 0).toFixed(1));
    setB("1.000");
    setAnchor(row.data_through);
  };
  const suggestFromOffsets = async () => {
    if (!onSuggest) return;
    setSuggesting(true);
    try {
      const s = await onSuggest(stream);
      if (!s) return;
      const next = {
        qi: s.qi.toFixed(1),
        di: s.Di.toFixed(3),
        b: s.b.toFixed(3),
        anchor: s.anchor_date,
        basis: s.basis,
      };
      setQi(next.qi);
      setDi(next.di);
      setB(next.b);
      setAnchor(next.anchor);
      setSuggested(next);
    } finally {
      setSuggesting(false);
    }
  };
  // The cohort stays attached only while the form still holds its numbers.
  const basisToSend =
    suggested &&
    suggested.qi === qi &&
    suggested.di === di &&
    suggested.b === b &&
    suggested.anchor === anchor
      ? suggested.basis
      : undefined;
  const anchorAtThrough = () => {
    const r = reanchor(row.qi, row.Di, row.b, yearsToThrough);
    setQi(r.qi.toFixed(1));
    setDi(r.Di.toFixed(3));
    setB(row.b.toFixed(3));
    setAnchor(row.data_through);
  };

  return (
    <section className={`pdp-stream ${locked ? "pdp-stream-locked" : ""}`}>
      <header className="pdp-stream-head">
        <span className="swatch" style={{ background: STREAM_COLOR[stream] }} />
        <strong>{stream}</strong>
        <span className="badge badge-muted">
          {METHOD_LABEL[row.method] ?? row.method}
        </span>
        {none && (
          <span className="pdp-stream-stats">
            no forecast
            {row.trailing_rate != null
              ? ` · last 6 mo ${row.trailing_rate.toFixed(0)} ${rateUnit}`
              : ""}{" "}
            · cum {kvol(row.cum_to_date)} {unit} — set <b>Manual…</b>{" "}
            parameters to put this stream in the drop
          </span>
        )}
        <span
          className="pdp-stream-stats"
          style={none ? { display: "none" } : undefined}
        >
          Di {row.Di.toFixed(2)}/yr (
          {pct(row.diagnostics.anchor_effective_decline)} eff) · b{" "}
          {row.b.toFixed(2)} · fwd{" "}
          {pct(row.diagnostics.forward_effective_decline)} ·{" "}
          {monthly && row.anchor_ratio != null ? (
            <span title="reported volume over the trailing 6 months ÷ the from-peak fit's volume; the forecast is the fit times this">
              anchor ×{row.anchor_ratio.toFixed(2)}
            </span>
          ) : (
            <span title={monthly ? "reported ÷ model volume over the trailing 6 months" : undefined}>
              tail {row.tail_ratio?.toFixed(2) ?? "—"}
            </span>
          )}
          {monthly && row.trailing_rate != null && (
            <>
              {" "}
              · last 6 mo {row.trailing_rate.toFixed(0)} {rateUnit}
            </>
          )}{" "}
          · rem{" "}
          <strong>{kvol(row.remaining)}</strong> {unit} · EUR {kvol(row.eur)}
        </span>
        <button
          type="button"
          className={locked ? "tb-btn tb-active" : "tb-btn"}
          disabled={busy}
          style={none ? { display: "none" } : undefined}
          onClick={() =>
            onPatch(
              stream,
              { locked: !locked },
              locked ? "unlocking" : "locking",
            )
          }
        >
          {locked ? "🔒 locked" : "lock"}
        </button>
      </header>

      {waterNote && (
        <div className="chip-row">
          <span className="badge badge-muted" title={waterNote.title}>
            {waterNote.label}
          </span>
        </div>
      )}
      {(flags.length > 0 || row.diagnostics.at_bound) && (
        <div className="chip-row">
          {flags.map((f) => (
            <span
              key={f}
              className="badge badge-warn"
              title={FLAG_TEXT[f] ?? f}
            >
              {FLAG_TEXT[f] ?? f}
            </span>
          ))}
          {row.diagnostics.at_bound && (
            <span className="badge badge-muted">
              at bound: {row.diagnostics.at_bound}
            </span>
          )}
        </div>
      )}

      {series ? (
        <PdpChart
          series={series}
          width={chartWidth}
          height={210}
          onPickDate={
            locked || monthly ? undefined : (iso) => setFitStart(iso)
          }
        />
      ) : (
        <div className="pdp-chart-placeholder muted">loading chart…</div>
      )}

      {donors && (
        <p className="muted pdp-note">
          Cohort {donors.n} donors / {donors.radius_mi} mi (
          {Object.entries(donors.by_bench)
            .map(([k, v]) => `${k} ${v}`)
            .join(", ")}
          ), Di median {donors.di_median.toFixed(2)} (IQR{" "}
          {donors.di_p25.toFixed(2)}–{donors.di_p75.toFixed(2)}),{" "}
          {donors.kind === "cohort_di"
            ? `on this stream's own peak (${row.anchor_date.slice(0, 7)}), scaled to the trailing months`
            : `decline from ${row.data_through}`}
          .{donors.di_at_bound ? " The donors' median Di sits on the fit bound." : ""}
        </p>
      )}
      {suggested && (
        <p className="muted pdp-note">
          Suggested from {suggested.basis.n} same-bench donors within{" "}
          {suggested.basis.radius_mi} mi (
          {Object.entries(suggested.basis.by_bench)
            .map(([k, v]) => `${k} ${v}`)
            .join(", ")}
          ): Di median {suggested.basis.di_median.toFixed(2)}/yr (IQR{" "}
          {suggested.basis.di_p25.toFixed(2)}–
          {suggested.basis.di_p75.toFixed(2)}), b from the bench prior, on this
          stream's own peak ({suggested.anchor.slice(0, 7)},{" "}
          {suggested.basis.months_past_peak ?? "?"} months ago), qi scaled to
          the last {suggested.basis.window_months ?? 6} months.{" "}
          {suggested.basis.di_at_bound && (
            <b>
              The donors' median Di sits on the fit bound — it is the bound,
              not a measured decline.{" "}
            </b>
          )}
          Not stored
          until you <b>Apply</b>
          {basisToSend ? "" : " — edited since, so the cohort note is dropped"}.
        </p>
      )}
      {breaks.length > 0 && (
        <details className="pdp-note">
          <summary>{breaks.length} operational break(s)</summary>
          <ul className="pdp-breaks">
            {breaks.map((x) => (
              <li key={`${x.kind}${x.start}`}>
                {x.kind === "shut_in"
                  ? `Shut-in ${x.start} → ${x.end} (${x.days} d)`
                  : `Choke ${x.choke_from} → ${x.choke_to} on ${x.start}`}
                {x.rate_ratio ? ` — oil ×${x.rate_ratio.toFixed(2)}` : ""}
                {!locked && (
                  <button
                    type="button"
                    className="link-btn"
                    onClick={() =>
                      setFitStart(
                        x.kind === "shut_in" && x.end ? x.end : x.start,
                      )
                    }
                  >
                    use as fit start
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}

      <fieldset className="pdp-stream-edit" disabled={busy || locked}>
        {!monthly && (
          <>
            <input
              type="date"
              value={fitStart}
              onChange={(e) => setFitStart(e.target.value)}
              title="fit-window start"
            />
            <button
              type="button"
              className="tb-btn"
              disabled={!fitStart}
              onClick={() =>
                onPatch(stream, { fit_start_date: fitStart }, "refitting")
              }
            >
              Refit from date
            </button>
          </>
        )}
        <button
          type="button"
          className="tb-btn"
          disabled={
            monthly
              ? row.method !== "manual"
              : row.method === "transfer_now" ||
                row.method === "shut_in" ||
                (!row.fit_start_date && row.method !== "manual")
          }
          onClick={() =>
            onPatch(stream, { clear_fit_start: true }, "reverting")
          }
          title="Clear the window / manual params — back to the auto method"
        >
          Revert to auto
        </button>
        <details className="pdp-manual" open={none ? true : undefined}>
          <summary>Manual…</summary>
          {none && (
            <button
              type="button"
              className="link-btn"
              disabled={!((row.trailing_rate ?? 0) > 0)}
              onClick={startFromTrailing}
              title="qi = the reported calendar-day rate of the last 6 months, anchored at the last reported month, b = 1. Di is yours to set: there is no fit to take it from."
            >
              start from the last 6 months
            </button>
          )}
          {none && onSuggest && (
            <button
              type="button"
              className="link-btn"
              disabled={suggesting}
              onClick={() => void suggestFromOffsets()}
              title="Di = the median from-peak Di of same-bench offsets (5 mi, then 10 mi; first production 2016 or later; 24+ months), b = the bench prior, placed on this stream's own peak month with qi scaled to the trailing 6 months. Fills the form only."
            >
              {suggesting ? "finding offsets…" : "suggest from offsets"}
            </button>
          )}
          {monthly && !none && (
            <button
              type="button"
              className="link-btn"
              disabled={!(row.qi > 0) || yearsToThrough <= 0}
              onClick={anchorAtThrough}
              title="restate the current curve at the last reported month (same curve): qi becomes today's model rate and Di today's decline — then edit"
            >
              anchor at last month
            </button>
          )}
          <label
            title={
              monthly
                ? "calendar-day rate at the anchor month (no anchor ratio is applied to manual parameters)"
                : undefined
            }
          >
            qi{" "}
            <input
              className="tweak-input"
              value={qi}
              onChange={(e) => setQi(e.target.value)}
            />
          </label>
          <label>
            Di/yr{" "}
            <input
              className="tweak-input"
              value={di}
              onChange={(e) => setDi(e.target.value)}
            />
          </label>
          <span className="muted">= {pct(manualEff)} eff</span>
          <label>
            b{" "}
            <input
              className="tweak-input"
              value={b}
              onChange={(e) => setB(e.target.value)}
            />
          </label>
          <label>
            anchor{" "}
            <input
              type="date"
              value={anchor}
              onChange={(e) => setAnchor(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="tb-btn"
            disabled={
              ![qi, di, b].every((v) => Number.isFinite(parseFloat(v))) ||
              !(parseFloat(qi) > 0 && parseFloat(di) > 0) ||
              !anchor
            }
            onClick={() =>
              onPatch(
                stream,
                {
                  params: {
                    qi: parseFloat(qi),
                    Di: parseFloat(di),
                    b: parseFloat(b),
                    anchor_date: anchor,
                    ...(basisToSend ? { basis: basisToSend } : {}),
                  },
                },
                "saving params",
              )
            }
          >
            Apply
          </button>
        </details>
      </fieldset>
    </section>
  );
}

// DUC interest wells on the Blue Ox drop screen (v2 package).
//
// A drilled, uncompleted well has no decline to forecast. The v2 package
// carries it as a `status = duc` row keyed to one of THIS drop's curves,
// with its producing and drilled lateral and an optional TIL month; Blue
// Ox scales the curve and prices completion capex itself. This table is
// where the engineer assigns the curve. Rows ride the file only with
// "include PDP forecasts" ticked.

import { useCallback, useEffect, useState } from "react";

import {
  getBlueOxDucs,
  putPdpDuc,
  type BlueOxDucRow,
} from "../api/deals";

interface Draft {
  zone: string;
  producing: string;
  drilled: string;
  til: string;
}

function draftOf(r: BlueOxDucRow): Draft {
  const a = r.assignment;
  const lat = r.lateral_ft != null ? r.lateral_ft.toFixed(0) : "";
  return {
    zone: a?.zone_name ?? r.suggested_zone ?? "",
    producing: a ? a.producing_lateral_ft.toFixed(0) : lat,
    drilled: a ? a.drilled_lateral_ft.toFixed(0) : lat,
    til: a?.til_month ?? "",
  };
}

function same(d: Draft, r: BlueOxDucRow): boolean {
  const a = r.assignment;
  return (
    !!a &&
    a.zone_name === d.zone &&
    a.producing_lateral_ft.toFixed(0) === d.producing &&
    a.drilled_lateral_ft.toFixed(0) === d.drilled &&
    (a.til_month ?? "") === d.til
  );
}

const pct = (v: number | null) =>
  v == null ? "—" : `${(100 * v).toFixed(4)}%`;

export function BlueOxDucTable({
  dealId,
  onChanged,
}: {
  dealId: string;
  // an assignment was saved or cleared (the drop screen refreshes its counts)
  onChanged: () => void;
}) {
  const [rows, setRows] = useState<BlueOxDucRow[] | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const got = await getBlueOxDucs(dealId);
      setRows(got);
      setDrafts(Object.fromEntries(got.map((r) => [r.api10, draftOf(r)])));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [dealId]);

  useEffect(() => {
    void load();
  }, [load]);

  const valid = (d: Draft) =>
    !!d.zone && parseFloat(d.producing) > 0 && parseFloat(d.drilled) > 0;

  const save = async (list: BlueOxDucRow[]) => {
    setBusy("saving");
    setError(null);
    try {
      for (const r of list) {
        const d = drafts[r.api10];
        if (!d || !valid(d)) continue;
        await putPdpDuc(dealId, r.api10, {
          zone_name: d.zone,
          producing_lateral_ft: parseFloat(d.producing),
          drilled_lateral_ft: parseFloat(d.drilled),
          til_month: d.til || null,
        });
      }
      await load();
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const clear = async (r: BlueOxDucRow) => {
    setBusy("clearing");
    setError(null);
    try {
      await putPdpDuc(dealId, r.api10, { zone_name: null });
      await load();
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const edit = (api10: string, patch: Partial<Draft>) =>
    setDrafts((prev) => {
      const cur = prev[api10];
      return cur ? { ...prev, [api10]: { ...cur, ...patch } } : prev;
    });

  if (error && rows === null)
    return <div className="alert alert-error">{error}</div>;
  if (rows === null)
    return (
      <p className="muted" style={{ fontSize: 14 }}>
        reading the DUCs against the drop (as long as an export)…
      </p>
    );
  if (rows.length === 0)
    return (
      <p className="muted" style={{ fontSize: 14 }}>
        No DUCs among Land's interest wells.
      </p>
    );

  const unsaved = rows.filter((r) => {
    const d = drafts[r.api10];
    return d !== undefined && valid(d) && !same(d, r);
  });
  const overlaps = rows.filter((r) => r.planned_same_bench_in_unit > 0);

  return (
    <div style={{ fontSize: 14, marginBottom: 8 }}>
      {error && <div className="alert alert-error">{error}</div>}
      {overlaps.length > 0 && (
        <div className="alert" style={{ background: "#fffbeb", color: "#92400e" }}>
          {overlaps.length} of these DUCs sit in a unit where the drop already
          carries planned locations on the same bench. A DUC row on top of a
          planned location that stands in for the same wellbore counts that
          slot twice — remove those locations in narvi and re-save the config
          before sending.
        </div>
      )}
      <table style={{ width: "100%", borderCollapse: "collapse" }}>
        <thead>
          <tr style={{ textAlign: "left" }}>
            <th>DUC</th>
            <th>Bench</th>
            <th>Unit</th>
            <th title="planned (PUD / UPSIDE) locations the drop carries on this bench in this unit">
              Planned here
            </th>
            <th>WI / NRI</th>
            <th title="one of this drop's curves, same basin; the curve's own unit first">
              Curve
            </th>
            <th title="lateral the curve is scaled to, ft">Producing ft</th>
            <th title="drilled lateral (drives nothing on a DUC's sunk drilling, kept for the record), ft">
              Drilled ft
            </th>
            <th title="optional: the month the well is turned in line. Left empty, Blue Ox schedules it.">
              TIL
            </th>
            <th />
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const d = drafts[r.api10];
            if (!d) return null;
            const dirty = valid(d) && !same(d, r);
            const listed = new Set(r.zones.map((z) => z.zone_name));
            return (
              <tr key={r.api10} style={{ borderTop: "1px solid #f3f4f6" }}>
                <td title={`${r.api10} · ${r.operator ?? ""}`}>
                  {r.well_name ?? r.api10}
                  {r.problem && (
                    <div style={{ color: "#b45309" }}>{r.problem}</div>
                  )}
                </td>
                <td>{r.bench ?? "—"}</td>
                <td title={r.unit_overlap != null ? `${(100 * r.unit_overlap).toFixed(0)}% of the lateral inside` : undefined}>
                  {r.unit_id ?? "not in a unit of the drop"}
                </td>
                <td style={r.planned_same_bench_in_unit > 0 ? { color: "#b45309", fontWeight: 600 } : undefined}>
                  {r.planned_same_bench_in_unit}
                </td>
                <td>
                  {pct(r.wi)} / {pct(r.nri)}
                </td>
                <td>
                  <select
                    value={d.zone}
                    disabled={!!busy}
                    onChange={(e) => edit(r.api10, { zone: e.target.value })}
                  >
                    <option value="">— none —</option>
                    {r.zones.map((z) => (
                      <option key={z.zone_name} value={z.zone_name}>
                        {z.zone_name}
                        {z.in_unit ? " (this unit)" : ""}
                      </option>
                    ))}
                    {d.zone && !listed.has(d.zone) && (
                      <option value={d.zone}>{d.zone}</option>
                    )}
                  </select>
                </td>
                <td>
                  <input
                    className="tweak-input"
                    value={d.producing}
                    disabled={!!busy}
                    onChange={(e) => edit(r.api10, { producing: e.target.value })}
                  />
                </td>
                <td>
                  <input
                    className="tweak-input"
                    value={d.drilled}
                    disabled={!!busy}
                    onChange={(e) => edit(r.api10, { drilled: e.target.value })}
                  />
                </td>
                <td>
                  <input
                    type="month"
                    value={d.til}
                    disabled={!!busy}
                    onChange={(e) => edit(r.api10, { til: e.target.value })}
                  />
                </td>
                <td style={{ whiteSpace: "nowrap" }}>
                  {r.assignment ? (
                    <span className="badge badge-ok" title="in the file when PDP forecasts are included">
                      assigned
                    </span>
                  ) : (
                    <span className="badge badge-warn">no curve</span>
                  )}{" "}
                  {dirty && (
                    <button
                      type="button"
                      className="link-btn"
                      disabled={!!busy}
                      onClick={() => void save([r])}
                    >
                      save
                    </button>
                  )}{" "}
                  {r.assignment && (
                    <button
                      type="button"
                      className="link-btn"
                      disabled={!!busy}
                      onClick={() => void clear(r)}
                    >
                      clear
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {unsaved.length > 0 && (
        <button
          type="button"
          className="tb-btn"
          style={{ marginTop: 6 }}
          disabled={!!busy}
          onClick={() => void save(unsaved)}
          title="saves every row whose curve and laterals are filled in and differ from what is stored"
        >
          {busy ? `${busy}…` : `Save ${unsaved.length} assignment${unsaved.length > 1 ? "s" : ""}`}
        </button>
      )}
    </div>
  );
}

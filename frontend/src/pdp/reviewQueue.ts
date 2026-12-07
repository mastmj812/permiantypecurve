// PDP review queue — pure helpers (tested in reviewQueue.test.ts).
//
// The unit of review is a WELL (all three streams on one screen). Queue
// order puts the work that needs judgment first:
//   0 shut-in   any stream classified shut_in (PDNP / dead wells)
//   1 flagged   any review flag beyond at_bound
//   2 clean     only at_bound (or nothing) — bulk-acceptable
//   3 signed    every stream locked — drops to the bottom
// ties break by well name.

import type { PdpRow, PdpStream } from "../api/pdp";

export interface QueueWell {
  api10: string;
  name: string;
  bench: string | null;
  byStream: Partial<Record<PdpStream, PdpRow>>;
  // monthly source: net oil rate (bbl/d) and the engineer's exclusion
  net?: number;
  excluded?: boolean;
}

export type WellStatus = "signed" | "partial" | "open";

export function groupWells(rows: PdpRow[]): QueueWell[] {
  const by = new Map<string, QueueWell>();
  for (const r of rows) {
    const g = by.get(r.api10) ?? {
      api10: r.api10,
      name: r.well_name ?? r.api10,
      bench: r.formation_blueox,
      byStream: {},
      net: r.net_oil_rate,
      excluded: r.excluded,
    };
    g.byStream[r.stream] = r;
    by.set(r.api10, g);
  }
  return [...by.values()];
}

function streamRows(w: QueueWell): PdpRow[] {
  return Object.values(w.byStream).filter((r): r is PdpRow => r !== undefined);
}

/** Streams that carry a forecast (a "none" placeholder does not). */
function forecastRows(w: QueueWell): PdpRow[] {
  return streamRows(w).filter((r) => r.method !== "none");
}

/** Monthly source: the well has no forecast on any stream — it is not in
 *  the drop until the engineer sets one by hand. */
export function unforecast(w: QueueWell): boolean {
  return streamRows(w).length > 0 && forecastRows(w).length === 0;
}

export function wellStatus(w: QueueWell): WellStatus {
  const rows = forecastRows(w);
  const n = rows.filter((r) => r.locked).length;
  if (rows.length > 0 && n === rows.length) return "signed";
  return n > 0 ? "partial" : "open";
}

/** Monthly source: reported water that is not a meter (most Texas wells —
 *  a vendor calculation). Its fit flags are noise, not review work. */
function unmeteredWater(r: PdpRow): boolean {
  return (
    r.source === "monthly" &&
    r.stream === "water" &&
    r.method !== "none" &&
    r.water_source !== "measured"
  );
}

export function wellFlags(w: QueueWell): string[] {
  return [
    ...new Set(
      streamRows(w)
        .filter((r) => !unmeteredWater(r))
        .flatMap((r) => r.review_flags),
    ),
  ].filter((f) => f !== "at_bound");
}

export function wellRank(w: QueueWell): number {
  if (wellStatus(w) === "signed") return 3;
  if (streamRows(w).some((r) => r.method === "shut_in")) return 0;
  return wellFlags(w).length > 0 ? 1 : 2;
}

export function orderQueue(wells: QueueWell[]): QueueWell[] {
  return [...wells].sort(
    (a, b) => wellRank(a) - wellRank(b) || a.name.localeCompare(b.name),
  );
}

/** Next well after ``current`` (wrapping) that is not signed off. */
export function nextUnsigned(
  queue: QueueWell[],
  current: string | null,
): string | null {
  const start =
    current === null ? -1 : queue.findIndex((w) => w.api10 === current);
  for (let k = 1; k <= queue.length; k++) {
    const w = queue[(start + k + queue.length) % queue.length];
    if (
      w &&
      w.api10 !== current &&
      wellStatus(w) !== "signed" &&
      !unforecast(w)
    )
      return w.api10;
  }
  return null;
}

/** Neighbour in queue order (step = +1 next, -1 previous), wrapping. */
export function stepQueue(
  queue: QueueWell[],
  current: string | null,
  step: 1 | -1,
): string | null {
  if (queue.length === 0) return null;
  const i = current === null ? -1 : queue.findIndex((w) => w.api10 === current);
  const j =
    i < 0
      ? step === 1
        ? 0
        : queue.length - 1
      : (i + step + queue.length) % queue.length;
  return queue[j]?.api10 ?? null;
}

/** Unsigned wells with no flag beyond at_bound — the bulk-accept set. */
export function cleanUnsigned(queue: QueueWell[]): QueueWell[] {
  return queue.filter((w) => wellRank(w) === 2);
}

// ---- monthly source -------------------------------------------------------
// Hundreds of small-interest wells: the order is VALUE, not flags — the
// largest net oil rate first (the top 100 carry most of a deal). Signed
// wells drop below the open ones, then excluded wells, then the wells
// with no forecast at all (too young to fit — settable by hand).

export function monthlyRank(w: QueueWell): number {
  if (unforecast(w)) return 3;
  if (w.excluded) return 2;
  return wellStatus(w) === "signed" ? 1 : 0;
}

export function orderMonthlyQueue(wells: QueueWell[]): QueueWell[] {
  return [...wells].sort(
    (a, b) =>
      monthlyRank(a) - monthlyRank(b) ||
      (b.net ?? 0) - (a.net ?? 0) ||
      a.name.localeCompare(b.name),
  );
}

/** Unsigned, not excluded, no review flag at all — the bulk-accept set
 *  (a well with a not-forecast stream carries that flag, so it is out). */
export function cleanMonthly(queue: QueueWell[]): QueueWell[] {
  return queue.filter(
    (w) => monthlyRank(w) === 0 && wellFlags(w).length === 0,
  );
}

export type MonthlyFilter =
  | "all"
  | "top100"
  | "oilFlagged"
  | "flagged"
  | "open"
  | "unforecast";

/** ``queue`` must already be in monthly order. top100 = by net oil rate
 *  among wells still in the drop. */
export function filterMonthly(
  queue: QueueWell[],
  filter: MonthlyFilter,
): QueueWell[] {
  if (filter === "all") return queue;
  if (filter === "flagged") return queue.filter((w) => wellFlags(w).length > 0);
  // Oil carries the value: a flag on gas or water alone (most wells have
  // one) is not a reason to open the well first.
  if (filter === "oilFlagged")
    return queue.filter((w) => (w.byStream.oil?.review_flags.length ?? 0) > 0);
  if (filter === "open") return queue.filter((w) => monthlyRank(w) === 0);
  if (filter === "unforecast") return queue.filter(unforecast);
  const top = new Set(
    [...queue]
      .filter((w) => !w.excluded && !unforecast(w))
      .sort((a, b) => (b.net ?? 0) - (a.net ?? 0))
      .slice(0, 100)
      .map((w) => w.api10),
  );
  return queue.filter((w) => top.has(w.api10));
}

import { describe, expect, it } from "vitest";

import { reanchor, type PdpRow, type PdpStream } from "../api/pdp";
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
} from "./reviewQueue";

function row(
  api10: string,
  name: string,
  stream: PdpStream,
  over: Partial<PdpRow> = {},
): PdpRow {
  return {
    api10,
    well_name: name,
    formation_blueox: "WCA_1",
    stream,
    method: "daily_fit",
    qi: 100,
    Di: 1,
    b: 1,
    Df: 0.08,
    anchor_date: "2023-01-01",
    fit_start_date: null,
    data_through: "2026-07-03",
    uptime_factor: 1,
    uptime_basis: { factor: 1, event_days: 0, routine_down_days: 0 },
    fit_r2_log: 0.9,
    n_points: 100,
    tail_ratio: 1,
    cum_to_date: 1,
    remaining: 1,
    eur: 2,
    review_flags: [],
    breaks: [],
    diagnostics: {},
    manual_override: false,
    locked: false,
    ...over,
  };
}

function well(
  api10: string,
  name: string,
  over: Partial<PdpRow> = {},
  perStream: Partial<Record<PdpStream, Partial<PdpRow>>> = {},
) {
  return (["oil", "gas", "water"] as PdpStream[]).map((s) =>
    row(api10, name, s, { ...over, ...(perStream[s] ?? {}) }),
  );
}

const rows = [
  ...well("1", "Lowe 61H", { review_flags: ["at_bound"] }), // clean
  ...well("2", "Sheridan 73H", {}, { oil: { review_flags: ["recent_break"] } }), // flagged
  ...well("3", "Atlanta 2H", { method: "shut_in", review_flags: ["shut_in"] }), // shut-in
  ...well("4", "Atlanta 72H", { locked: true }), // signed
  ...well("5", "Lowe 63H", {}, { gas: { locked: true } }), // partial, clean
];
const queue = orderQueue(groupWells(rows));

describe("PDP review queue", () => {
  it("orders shut-in, flagged, clean, then signed", () => {
    expect(queue.map((w) => w.name)).toEqual([
      "Atlanta 2H",
      "Sheridan 73H",
      "Lowe 61H",
      "Lowe 63H",
      "Atlanta 72H",
    ]);
  });

  it("derives well status from stream locks", () => {
    const by = Object.fromEntries(queue.map((w) => [w.api10, wellStatus(w)]));
    expect(by).toEqual({
      "1": "open",
      "2": "open",
      "3": "open",
      "4": "signed",
      "5": "partial",
    });
  });

  it("next unsigned skips signed wells and wraps", () => {
    expect(nextUnsigned(queue, "5")).toBe("3"); // wraps past signed 72H
    expect(nextUnsigned(queue, "3")).toBe("2");
    expect(nextUnsigned(queue, null)).toBe("3");
    const allSigned = orderQueue(groupWells(well("9", "x", { locked: true })));
    expect(nextUnsigned(allSigned, "9")).toBeNull();
  });

  it("steps through the queue in both directions", () => {
    expect(stepQueue(queue, "3", 1)).toBe("2");
    expect(stepQueue(queue, "3", -1)).toBe("4");
    expect(stepQueue(queue, null, 1)).toBe("3");
  });

  it("bulk-accept set is the unsigned clean wells only", () => {
    expect(cleanUnsigned(queue).map((w) => w.name)).toEqual([
      "Lowe 61H",
      "Lowe 63H",
    ]);
  });
});

describe("monthly queue", () => {
  const q = () =>
    orderMonthlyQueue(
      groupWells([
        row("1", "small", "oil", { net_oil_rate: 0.1 }),
        row("2", "big", "oil", { net_oil_rate: 9, review_flags: ["anchor_low"] }),
        row("3", "signed big", "oil", { net_oil_rate: 20, locked: true }),
        row("4", "excluded", "oil", { net_oil_rate: 50, excluded: true }),
        row("5", "mid", "oil", { net_oil_rate: 3, review_flags: ["di_at_bound"] }),
      ]),
    );

  it("orders open wells by net oil rate, then signed, then excluded", () => {
    expect(q().map((w) => w.api10)).toEqual(["2", "5", "1", "3", "4"]);
  });

  it("bulk-accepts only open wells with no flag at all", () => {
    expect(cleanMonthly(q()).map((w) => w.api10)).toEqual(["1"]);
  });

  it("filters without reordering", () => {
    expect(filterMonthly(q(), "flagged").map((w) => w.api10)).toEqual(["2", "5"]);
    const gasOnly = orderMonthlyQueue(
      groupWells([
        row("6", "gas flag", "oil", { net_oil_rate: 4 }),
        row("6", "gas flag", "gas", { review_flags: ["anchor_high"] }),
        row("7", "oil flag", "oil", { net_oil_rate: 2, review_flags: ["anchor_low"] }),
      ]),
    );
    expect(filterMonthly(gasOnly, "flagged").map((w) => w.api10)).toEqual(["6", "7"]);
    expect(filterMonthly(gasOnly, "oilFlagged").map((w) => w.api10)).toEqual(["7"]);
    expect(filterMonthly(q(), "open").map((w) => w.api10)).toEqual(["2", "5", "1"]);
    expect(filterMonthly(q(), "top100")).toHaveLength(4); // excluded is out
    expect(filterMonthly(q(), "all")).toHaveLength(5);
  });
});

describe("wells with no forecast (monthly)", () => {
  const q = () =>
    orderMonthlyQueue(
      groupWells([
        row("1", "young", "oil", { method: "none", net_oil_rate: 30, review_flags: ["not_forecast"] }),
        row("1", "young", "gas", { method: "none", review_flags: ["not_forecast"] }),
        row("2", "normal", "oil", { net_oil_rate: 2 }),
        row("3", "one manual", "oil", { method: "manual", net_oil_rate: 5, locked: true }),
        row("3", "one manual", "gas", { method: "none", review_flags: ["not_forecast"] }),
      ]),
    );

  it("ranks them last and keeps them out of sign-off", () => {
    expect(q().map((w) => w.api10)).toEqual(["2", "3", "1"]);
    const [normal, oneManual, young] = q();
    expect(unforecast(young!)).toBe(true);
    expect(unforecast(oneManual!)).toBe(false);
    // a placeholder stream does not hold a well back from "signed"
    expect(wellStatus(oneManual!)).toBe("signed");
    expect(wellStatus(young!)).toBe("open");
    expect(nextUnsigned(q(), null)).toBe(normal!.api10);
    expect(nextUnsigned(q(), "2")).toBeNull();
  });

  it("has its own filter and stays out of the bulk accept and the top 100", () => {
    expect(filterMonthly(q(), "unforecast").map((w) => w.api10)).toEqual(["1"]);
    expect(filterMonthly(q(), "top100").map((w) => w.api10)).toEqual(["2", "3"]);
    expect(cleanMonthly(q()).map((w) => w.api10)).toEqual(["2"]);
  });
});

describe("calculated water (monthly)", () => {
  it("does not flag the well or hold it out of the bulk accept", () => {
    const water = (api: string, src: string) =>
      row(api, `w${api}`, "water", {
        source: "monthly",
        water_source: src,
        review_flags: ["anchor_high"],
      });
    const q = orderMonthlyQueue(
      groupWells([
        row("1", "w1", "oil", { source: "monthly", net_oil_rate: 2 }),
        water("1", "calculated"),
        row("2", "w2", "oil", { source: "monthly", net_oil_rate: 1 }),
        water("2", "measured"),
      ]),
    );
    expect(wellFlags(q[0]!)).toEqual([]);
    expect(wellFlags(q[1]!)).toEqual(["anchor_high"]);
    expect(cleanMonthly(q).map((w) => w.api10)).toEqual(["1"]);
    expect(filterMonthly(q, "flagged").map((w) => w.api10)).toEqual(["2"]);
  });
});

describe("reanchor", () => {
  it("restates the same hyperbolic at a later origin", () => {
    const { qi, Di } = reanchor(1000, 2, 1, 3); // 1 + b Di t = 7
    expect(qi).toBeCloseTo(1000 / 7, 6);
    expect(Di).toBeCloseTo(2 / 7, 6);
    // rate one year past the new origin matches the original at year 4
    expect(qi / (1 + Di)).toBeCloseTo(1000 / 9, 6);
    expect(reanchor(100, 0.5, 0, 2).qi).toBeCloseTo(100 * Math.exp(-1), 6);
  });
});

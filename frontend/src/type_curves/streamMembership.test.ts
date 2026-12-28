import { describe, expect, it } from "vitest";

import type { StreamMembership, WorkspaceWell } from "../api/typeCurves";
import {
  STREAM_REASONS,
  countLine,
  fmtWor,
  isUsed,
  offReason,
  reasonsFor,
  streamCounts,
  wouldChange,
} from "./streamMembership";

function well(api10: string, over: Partial<WorkspaceWell> = {}): WorkspaceWell {
  const none = { source: "missing" as const, payload: null };
  return {
    api10,
    well_name: null,
    well_operator: null,
    well_formation: null,
    well_lateral_ft: null,
    well_first_prod_date: null,
    well_county: null,
    well_water_source: null,
    well_wor_cv: null,
    well_wor_total_24: null,
    oil: none,
    gas: none,
    water: none,
    gas_used: true,
    water_used: true,
    ...over,
  };
}

const WELLS = [
  well("4230100001"),
  well("4230100002", { water_used: false }),
  well("4230100003", { water_used: false }),
  well("4230100004", { gas_used: false }),
];
const MEM: StreamMembership = {
  water: {
    excluded: {
      "4230100002": { code: "water_gas_tied", note: null, at: null },
      "4230100003": { code: "other", note: "allocation looks off", at: null },
    },
    extra: { "3002500001": { at: null }, "3002500002": { at: null } },
    source: "manual",
  },
};

describe("stream membership helpers", () => {
  it("counts cohort wells that feed a stream, and stream-only wells", () => {
    expect(streamCounts(WELLS, MEM, "water")).toEqual({ cohort: 4, off: 2, extra: 2, members: 4 });
    expect(streamCounts(WELLS, MEM, "gas")).toEqual({ cohort: 4, off: 1, extra: 0, members: 3 });
    expect(streamCounts(WELLS, {}, "water").extra).toBe(0);
    expect(streamCounts(WELLS, null, "water").off).toBe(2);
  });

  it("words the count line", () => {
    expect(countLine("water", streamCounts(WELLS, MEM, "water"))).toBe(
      "Water: 2 of 4 cohort wells + 2 water-only",
    );
    expect(countLine("gas", streamCounts(WELLS, MEM, "gas"))).toBe("Gas: 3 of 4 cohort wells");
  });

  it("treats a missing flag as on (older backend)", () => {
    const old = { ...well("4230100009") } as Partial<WorkspaceWell>;
    delete old.water_used;
    expect(isUsed(old as WorkspaceWell, "water")).toBe(true);
  });

  it("gives the stored reason for a switched-off well, and nothing for a well that is on", () => {
    expect(offReason(MEM, "water", "4230100002")).toBe("water is tied to gas (fixed ratio to gas)");
    expect(offReason(MEM, "water", "4230100003")).toBe("allocation looks off");
    const handoff: StreamMembership = {
      water: { excluded: { "4230100002": { code: "other", note: "ratio cohort", at: null } }, extra: {}, source: "ratio_cohort" },
    };
    expect(offReason(handoff, "water", "4230100002")).toBe(
      "not on the deal-intake handoff's list for this stream",
    );
    expect(offReason(MEM, "water", "4230100001")).toBeNull();
    expect(offReason(MEM, "gas", "4230100004")).toBeNull(); // off, but no stored block here
  });

  it("offers water reasons for water and only 'other' for gas", () => {
    expect(reasonsFor("gas").map((r) => r.code)).toEqual(["other"]);
    expect(reasonsFor("water").map((r) => r.code)).toEqual(STREAM_REASONS.map((r) => r.code));
  });

  it("sends only the wells whose switch would change, and only wells it was handed", () => {
    const all = WELLS.map((w) => w.api10);
    expect(wouldChange(WELLS, all, "water", false)).toEqual(["4230100001", "4230100004"]);
    expect(wouldChange(WELLS, all, "water", true)).toEqual(["4230100002", "4230100003"]);
    expect(wouldChange(WELLS, ["4230100001"], "water", false)).toEqual(["4230100001"]);
    expect(wouldChange(WELLS, [], "water", false)).toEqual([]);
    expect(wouldChange(WELLS, ["9999999999"], "gas", false)).toEqual([]);
  });

  it("formats water / oil", () => {
    expect(fmtWor(2.714)).toBe("2.71");
    expect(fmtWor(15.04)).toBe("15.0");
    expect(fmtWor(273.4)).toBe("273");
    expect(fmtWor(null)).toBe("—");
    expect(fmtWor(Number.NaN)).toBe("—");
  });
});

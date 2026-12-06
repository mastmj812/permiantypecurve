// Pinned against backend tests/test_blueox_gpkg_context.py
// (test_a_zone_spanning_benches_must_state_one).

import { describe, expect, it } from "vitest";

import { benchCode, canonicalBench } from "./blueoxV2";

describe("canonicalBench", () => {
  it("strips the bimodal _b twin", () => {
    expect(benchCode("WCA_1_b")).toBe("WCA_1");
    expect(benchCode("WCB_2")).toBe("WCB_2");
    expect(canonicalBench(["WCA_1", "WCA_1_b"], null)).toEqual({
      bench: "WCA_1", needsStated: false, options: ["WCA_1"],
    });
  });

  it("a zone spanning benches must state one", () => {
    expect(canonicalBench(["WCA_2", "WCA_1"], undefined)).toEqual({
      bench: null, needsStated: true, options: ["WCA_1", "WCA_2"],
    });
    expect(canonicalBench(["WCA_1", "WCA_2"], " WCA_2 ").bench).toBe("WCA_2");
  });

  it("no mapped bench needs one stated", () => {
    expect(canonicalBench([], null).needsStated).toBe(true);
    expect(canonicalBench([], "JM").bench).toBe("JM");
  });
});

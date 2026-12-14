import { describe, expect, it } from "vitest";

import type { TagReviewItem } from "../api/tagReview";
import {
  batchNameFromFile,
  inspectSet,
  isReviewPicture,
  nextUndecided,
  stepItem,
  verdictLabel,
} from "./tagReview";

function item(n: number, over: Partial<TagReviewItem> = {}): TagReviewItem {
  return {
    id: `id-${n}`,
    batch: "b",
    item: n,
    api10: `300250000${n}`,
    well_name: `WELL ${n}H`,
    basin: "delaware",
    county: "Lea",
    flag_class: "delaware OTHER->AVA_0",
    current_tag: "OTHER",
    proposed: "AVA_0",
    runner_up: "AVA_2",
    depth_ft: 9443,
    depth_source: "survey",
    band_med_ft: 9460,
    delta_ft: 17,
    margin_ft: 594,
    witnesses: 26,
    neighbour_api10s: ["3002511111", "3002522222"],
    verdict: null,
    verdict_bench: null,
    note: null,
    decided_by: null,
    decided_at: null,
    ...over,
  };
}

describe("tag review helpers", () => {
  it("puts the subject first and never twice", () => {
    const it1 = item(1, { neighbour_api10s: ["3002511111", "3002500001", "3002511111"] });
    expect(inspectSet(it1)).toEqual(["3002500001", "3002511111"]);
    expect(isReviewPicture(it1, inspectSet(it1))).toBe(true);
    expect(isReviewPicture(it1, ["3002511111", "3002500001"])).toBe(false);
    expect(isReviewPicture(null, ["3002500001"])).toBe(false);
  });

  it("finds the next undecided item, wrapping round", () => {
    const items = [
      item(1),
      item(2, { verdict: "agree" }),
      item(3),
      item(4, { verdict: "reject" }),
    ];
    expect(nextUndecided(items, "id-1")?.id).toBe("id-3");
    expect(nextUndecided(items, "id-3")?.id).toBe("id-1");
    expect(nextUndecided(items, null)?.id).toBe("id-1");
    const done = items.map((i) => ({ ...i, verdict: "agree" as const }));
    expect(nextUndecided(done, "id-1")).toBeNull();
    // the only undecided item is the one being left
    expect(nextUndecided([item(1)], "id-1")).toBeNull();
  });

  it("steps through the list and stops at the ends", () => {
    const items = [item(1), item(2), item(3)];
    expect(stepItem(items, "id-2", 1)?.id).toBe("id-3");
    expect(stepItem(items, "id-3", 1)).toBeNull();
    expect(stepItem(items, "id-1", -1)).toBeNull();
  });

  it("labels a verdict by what it does to the tag", () => {
    expect(verdictLabel(item(1, { verdict: "agree" }))).toBe("agree: AVA_0");
    expect(verdictLabel(item(1, { verdict: "reject" }))).toBe("reject: stays OTHER");
    expect(verdictLabel(item(1, { verdict: "reject", proposed: null }))).toBe("stays OTHER");
    expect(verdictLabel(item(1, { verdict: "bench", verdict_bench: "WCC" }))).toBe("WCC");
    expect(verdictLabel(item(1, { verdict: "suspect_tvd" }))).toBe("suspect TVD");
    expect(verdictLabel(item(1))).toBe("");
  });

  it("turns a file name into a legal batch name", () => {
    expect(batchNameFromFile("review_queue.csv")).toBe("review_queue");
    expect(batchNameFromFile("WCC batch (2026-12-11).csv")).toBe("WCC-batch-2026-12-11-");
    expect(batchNameFromFile("__x.csv")).toBe("x");
  });
});

// Pure helpers of the tag review queue (no store, no fetch): which wells
// an item puts in the gun-barrel, which item comes next, how a verdict
// and a batch name read.

import type { TagReviewItem } from "../api/tagReview";

// Subject first, then its neighbours, no repeats. The subject leading the
// list is how the Inspect modal recognises a review picture.
export function inspectSet(item: TagReviewItem): string[] {
  return Array.from(new Set([item.api10, ...item.neighbour_api10s]));
}

export function isReviewPicture(
  item: TagReviewItem | null,
  api10s: string[],
): item is TagReviewItem {
  return item != null && api10s.length > 0 && api10s[0] === item.api10;
}

// The next undecided item after `fromId` in list order, wrapping round to
// the start. Null when every other item has a verdict.
export function nextUndecided(
  items: TagReviewItem[],
  fromId: string | null,
): TagReviewItem | null {
  if (items.length === 0) return null;
  const start = fromId ? items.findIndex((i) => i.id === fromId) : -1;
  for (let k = 1; k <= items.length; k++) {
    const it = items[(start + k + items.length) % items.length];
    if (it && it.verdict == null && it.id !== fromId) return it;
  }
  return null;
}

// Neighbour in list order, decided or not; null at either end.
export function stepItem(
  items: TagReviewItem[],
  fromId: string | null,
  dir: 1 | -1,
): TagReviewItem | null {
  const i = items.findIndex((x) => x.id === fromId);
  if (i < 0) return items[0] ?? null;
  return items[i + dir] ?? null;
}

export function verdictLabel(item: TagReviewItem): string {
  switch (item.verdict) {
    case "agree":
      return `agree: ${item.proposed ?? "?"}`;
    case "reject":
      return item.proposed
        ? `reject: stays ${item.current_tag ?? "?"}`
        : `stays ${item.current_tag ?? "?"}`;
    case "bench":
      return item.verdict_bench ?? "bench";
    case "suspect_tvd":
      return "suspect TVD";
    default:
      return "";
  }
}

// Batch names are letters, digits, dot, dash and underscore (the server
// refuses anything else). A file name becomes its nearest legal name.
export function batchNameFromFile(fileName: string): string {
  const stem = fileName.replace(/\.[^.]+$/, "");
  const clean = stem.replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^[^A-Za-z0-9]+/, "");
  return clean.slice(0, 64);
}

export const BENCH_CODE = /^[A-Z][A-Z0-9_]*$/;

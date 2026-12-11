// Tag review queue client. Mirrors backend/app/api/tag_review.py.
//
// A batch is one uploaded review_queue.csv from the warehouse neighbour
// screen. Verdicts are recorded here and leave as a CSV; nothing in this
// client changes a tag.

import { apiFetch } from "./auth";

export type TagVerdict = "agree" | "reject" | "bench" | "suspect_tvd";

export interface TagReviewItem {
  id: string;
  batch: string;
  item: number;
  api10: string;
  well_name: string | null;
  basin: string | null;
  county: string | null;
  flag_class: string | null;
  current_tag: string | null;
  proposed: string | null;
  runner_up: string | null;
  depth_ft: number | null;
  depth_source: string | null;
  band_med_ft: number | null;
  delta_ft: number | null;
  margin_ft: number | null;
  witnesses: number | null;
  neighbour_api10s: string[];
  verdict: TagVerdict | null;
  verdict_bench: string | null;
  note: string | null;
  decided_by: string | null;
  decided_at: string | null;
}

export interface TagReviewBatch {
  batch: string;
  items: number;
  decided: number;
  created_at: string | null;
}

export interface TagReviewUpload {
  batch: string;
  added: number;
  refreshed: number;
  items: number;
}

export interface VerdictBody {
  verdict: TagVerdict | null;
  verdict_bench?: string | null;
  note?: string | null;
}

async function detail(r: Response): Promise<string> {
  try {
    const body = (await r.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    // not JSON
  }
  return `request failed (${r.status})`;
}

export async function fetchTagReviewBatches(): Promise<TagReviewBatch[]> {
  const r = await apiFetch("/api/tag-review/batches");
  if (!r.ok) throw new Error(await detail(r));
  return (await r.json()) as TagReviewBatch[];
}

export async function fetchTagReviewItems(batch: string): Promise<TagReviewItem[]> {
  const r = await apiFetch(
    `/api/tag-review/items?batch=${encodeURIComponent(batch)}`,
  );
  if (!r.ok) throw new Error(await detail(r));
  return (await r.json()) as TagReviewItem[];
}

export async function uploadTagReviewBatch(
  file: File,
  batch: string,
): Promise<TagReviewUpload> {
  const form = new FormData();
  form.append("file", file);
  form.append("batch", batch);
  const r = await apiFetch("/api/tag-review/batches/upload", {
    method: "POST",
    body: form,
  });
  if (!r.ok) throw new Error(await detail(r));
  return (await r.json()) as TagReviewUpload;
}

export async function patchTagReviewItem(
  id: string,
  body: VerdictBody,
): Promise<TagReviewItem> {
  const r = await apiFetch(`/api/tag-review/items/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await detail(r));
  return (await r.json()) as TagReviewItem;
}

// The export needs the bearer header, so it is fetched and handed to the
// browser as a blob instead of a plain link.
export async function downloadTagReviewExport(batch: string): Promise<void> {
  const r = await apiFetch(
    `/api/tag-review/batches/${encodeURIComponent(batch)}/export.csv`,
  );
  if (!r.ok) throw new Error(await detail(r));
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = `${batch}_verdicts.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

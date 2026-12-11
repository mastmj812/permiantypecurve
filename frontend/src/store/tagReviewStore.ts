// Tag review queue state. The verdicts live on the server (they survive
// browsers and machines); this store holds the loaded batch, which item
// is open, and the actions that move through the queue.
//
// Opening an item stages its wells on the map, fits the map to the
// subject and raises the Inspect modal through the same
// `cohort:open-inspect` event the cohort bar uses.

import { create } from "zustand";

import {
  type TagReviewBatch,
  type TagReviewItem,
  type VerdictBody,
  fetchTagReviewBatches,
  fetchTagReviewItems,
  patchTagReviewItem,
  uploadTagReviewBatch,
} from "../api/tagReview";
import { fetchWellDetails } from "../api/wells";
import { useMapStore } from "./mapStore";
import { inspectSet, nextUndecided, stepItem } from "./tagReview";

// About 2 miles either side of the subject lateral, so the neighbours
// (within 1.5 mi by the screen) are on the map.
const FIT_PAD_DEG = 0.03;

export interface TagReviewState {
  panelOpen: boolean;
  batches: TagReviewBatch[];
  batch: string | null;
  items: TagReviewItem[];
  activeId: string | null;
  loading: boolean;
  saving: boolean;
  error: string | null;

  setPanelOpen: (open: boolean) => void;
  loadBatches: () => Promise<void>;
  selectBatch: (batch: string | null) => Promise<void>;
  upload: (file: File, batch: string) => Promise<string>;
  openItem: (id: string) => void;
  step: (dir: 1 | -1) => void;
  decide: (body: VerdictBody, advance: boolean) => Promise<void>;
}

async function fitToSubject(api10: string): Promise<void> {
  const [w] = await fetchWellDetails([api10]);
  if (!w) return;
  const lons = [w.sh_lon, w.bh_lon].filter((v): v is number => v != null);
  const lats = [w.sh_lat, w.bh_lat].filter((v): v is number => v != null);
  if (lons.length === 0 || lats.length === 0) return;
  useMapStore
    .getState()
    .requestFit([
      Math.min(...lons) - FIT_PAD_DEG,
      Math.min(...lats) - FIT_PAD_DEG,
      Math.max(...lons) + FIT_PAD_DEG,
      Math.max(...lats) + FIT_PAD_DEG,
    ]);
}

export const useTagReviewStore = create<TagReviewState>((set, get) => ({
  panelOpen: false,
  batches: [],
  batch: null,
  items: [],
  activeId: null,
  loading: false,
  saving: false,
  error: null,

  setPanelOpen: (panelOpen) => set({ panelOpen }),

  loadBatches: async () => {
    try {
      const batches = await fetchTagReviewBatches();
      set({ batches, error: null });
      // First open: land on the newest batch.
      const newest = batches[0];
      if (get().batch == null && newest) await get().selectBatch(newest.batch);
    } catch (e) {
      set({ error: String(e instanceof Error ? e.message : e) });
    }
  },

  selectBatch: async (batch) => {
    if (batch == null) {
      set({ batch: null, items: [], activeId: null });
      return;
    }
    set({ batch, loading: true, error: null, activeId: null });
    try {
      const items = await fetchTagReviewItems(batch);
      // A slower earlier request must not overwrite a later pick.
      if (get().batch === batch) set({ items, loading: false });
    } catch (e) {
      if (get().batch === batch) {
        set({
          items: [],
          loading: false,
          error: String(e instanceof Error ? e.message : e),
        });
      }
    }
  },

  upload: async (file, batch) => {
    const res = await uploadTagReviewBatch(file, batch);
    set({ batches: await fetchTagReviewBatches() });
    await get().selectBatch(res.batch);
    return res.refreshed > 0
      ? `${res.added} added, ${res.refreshed} already in the batch (verdicts kept)`
      : `${res.added} items loaded`;
  },

  openItem: (id) => {
    const item = get().items.find((i) => i.id === id);
    if (!item) return;
    set({ activeId: id });
    const api10s = inspectSet(item);
    useMapStore.getState().setSelection(api10s, null);
    // The fit is a convenience; a failed lookup must not block the review.
    void fitToSubject(item.api10).catch(() => undefined);
    window.dispatchEvent(
      new CustomEvent("cohort:open-inspect", { detail: { api10s } }),
    );
  },

  step: (dir) => {
    const next = stepItem(get().items, get().activeId, dir);
    if (next) get().openItem(next.id);
  },

  decide: async (body, advance) => {
    const { activeId, items } = get();
    if (!activeId) return;
    set({ saving: true, error: null });
    try {
      const saved = await patchTagReviewItem(activeId, body);
      const nextItems = items.map((i) => (i.id === saved.id ? saved : i));
      set((s) => ({
        items: nextItems,
        saving: false,
        batches: s.batches.map((b) =>
          b.batch === saved.batch
            ? { ...b, decided: nextItems.filter((i) => i.verdict != null).length }
            : b,
        ),
      }));
      if (advance) {
        const next = nextUndecided(nextItems, saved.id);
        if (next) get().openItem(next.id);
      }
    } catch (e) {
      set({ saving: false, error: String(e instanceof Error ? e.message : e) });
    }
  },
}));

export function activeTagReviewItem(s: TagReviewState): TagReviewItem | null {
  return s.activeId ? (s.items.find((i) => i.id === s.activeId) ?? null) : null;
}

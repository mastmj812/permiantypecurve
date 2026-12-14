// Tag review queue — the list side. Flagged wells from the warehouse
// neighbour screen, one row each; clicking a row opens the well with its
// neighbours in the Inspect gun-barrel, where the verdict is recorded
// (TagReviewStrip). Verdicts only: no tag changes from here.

import { useEffect, useMemo, useRef, useState } from "react";

import { downloadTagReviewExport } from "../api/tagReview";
import { batchNameFromFile, verdictLabel } from "../store/tagReview";
import { useTagReviewStore } from "../store/tagReviewStore";

export function TagReviewPanel() {
  const batches = useTagReviewStore((s) => s.batches);
  const batch = useTagReviewStore((s) => s.batch);
  const items = useTagReviewStore((s) => s.items);
  const activeId = useTagReviewStore((s) => s.activeId);
  const loading = useTagReviewStore((s) => s.loading);
  const error = useTagReviewStore((s) => s.error);
  const loadBatches = useTagReviewStore((s) => s.loadBatches);
  const selectBatch = useTagReviewStore((s) => s.selectBatch);
  const upload = useTagReviewStore((s) => s.upload);
  const openItem = useTagReviewStore((s) => s.openItem);
  const setPanelOpen = useTagReviewStore((s) => s.setPanelOpen);

  const [undecidedOnly, setUndecidedOnly] = useState(false);
  const [flagClass, setFlagClass] = useState<string>("");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [batchName, setBatchName] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    void loadBatches();
  }, [loadBatches]);

  const classes = useMemo(
    () =>
      Array.from(
        new Set(items.map((i) => i.flag_class).filter((c): c is string => !!c)),
      ).sort(),
    [items],
  );
  const shown = useMemo(
    () =>
      items.filter(
        (i) =>
          (!undecidedOnly || i.verdict == null || i.id === activeId) &&
          (flagClass === "" || i.flag_class === flagClass),
      ),
    [items, undecidedOnly, flagClass, activeId],
  );
  const decided = items.filter((i) => i.verdict != null).length;

  async function doUpload() {
    if (!pendingFile || !batchName.trim()) return;
    setBusy(true);
    setMessage(null);
    try {
      setMessage(await upload(pendingFile, batchName.trim()));
      setPendingFile(null);
      setBatchName("");
      if (fileRef.current) fileRef.current.value = "";
    } catch (e) {
      setMessage(`Upload failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  }

  async function doExport() {
    if (!batch) return;
    setMessage(null);
    try {
      await downloadTagReviewExport(batch);
    } catch (e) {
      setMessage(`Export failed: ${e instanceof Error ? e.message : String(e)}`);
    }
  }

  return (
    <div className="tag-review-panel">
      <div className="tag-review-head">
        <strong>Tag review</strong>
        <span className="muted">
          {batch ? `${decided} of ${items.length} decided` : "no batch loaded"}
        </span>
        <button
          type="button"
          className="inspect-modal-close"
          onClick={() => setPanelOpen(false)}
          aria-label="Close tag review"
        >
          ✕
        </button>
      </div>

      <div className="tag-review-controls">
        <select
          value={batch ?? ""}
          onChange={(e) => void selectBatch(e.target.value || null)}
          aria-label="Batch"
        >
          {batches.length === 0 && <option value="">no batches yet</option>}
          {batches.map((b) => (
            <option key={b.batch} value={b.batch}>
              {b.batch} ({b.decided}/{b.items})
            </option>
          ))}
        </select>
        <select
          value={flagClass}
          onChange={(e) => setFlagClass(e.target.value)}
          aria-label="Flag class"
          disabled={classes.length === 0}
        >
          <option value="">all classes</option>
          {classes.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
        <label className="chk-inline">
          <input
            type="checkbox"
            checked={undecidedOnly}
            onChange={(e) => setUndecidedOnly(e.target.checked)}
          />
          undecided only
        </label>
        <button
          type="button"
          className="tb-btn"
          disabled={!batch || items.length === 0}
          onClick={() => void doExport()}
          title="Download the batch as a card file for the warehouse seed builder (scripts/tag_rule_seeds.py). Undecided items are written with an empty verdict."
        >
          Export CSV
        </button>
      </div>

      <div className="tag-review-list">
        {loading && <div className="muted tag-review-empty">Loading…</div>}
        {!loading && batch && shown.length === 0 && (
          <div className="muted tag-review-empty">
            {items.length === 0 ? "This batch is empty." : "Nothing left under these filters."}
          </div>
        )}
        {!loading && !batch && (
          <div className="muted tag-review-empty">
            Upload a review_queue.csv from the warehouse neighbour screen to start.
          </div>
        )}
        {!loading &&
          shown.map((i) => (
            <button
              type="button"
              key={i.id}
              className={`tag-review-row ${i.id === activeId ? "tag-review-row-active" : ""}`}
              onClick={() => openItem(i.id)}
              title={`${i.api10} · ${i.flag_class ?? ""}`}
            >
              <span className="tag-review-num">{i.item}</span>
              <span className="tag-review-well">
                <span className="tag-review-name">{i.well_name ?? i.api10}</span>
                <span className="muted">
                  {i.county ?? "?"} · {i.current_tag ?? "?"} → {i.proposed ?? "no proposal"}
                  {i.delta_ft != null ? ` · ${Math.round(i.delta_ft)} ft off band` : ""}
                  {i.witnesses != null ? ` · ${i.witnesses} wells` : ""}
                </span>
              </span>
              <span
                className={`tag-review-verdict ${i.verdict ? `tag-review-v-${i.verdict}` : ""}`}
              >
                {verdictLabel(i)}
              </span>
            </button>
          ))}
      </div>

      <div className="tag-review-upload">
        <input
          ref={fileRef}
          type="file"
          accept=".csv,text/csv"
          aria-label="Review queue CSV"
          onChange={(e) => {
            const f = e.target.files?.[0] ?? null;
            setPendingFile(f);
            if (f && !batchName) setBatchName(batchNameFromFile(f.name));
          }}
        />
        <input
          type="text"
          placeholder="batch name"
          value={batchName}
          maxLength={64}
          onChange={(e) => setBatchName(e.target.value)}
          aria-label="Batch name"
        />
        <button
          type="button"
          className="tb-btn"
          disabled={busy || !pendingFile || !batchName.trim()}
          onClick={() => void doUpload()}
          title="Add the file's wells to this batch. A well already in the batch keeps its verdict."
        >
          {busy ? "Uploading…" : "Upload"}
        </button>
      </div>
      {(message || error) && (
        <div className="tag-review-msg">{message ?? error}</div>
      )}
    </div>
  );
}

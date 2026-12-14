// Tag review — the verdict side, shown inside the Inspect modal when the
// picture on screen is a review item (subject + its neighbours). States
// what the screen saw, takes the verdict and moves to the next undecided
// item. A verdict is a record for the warehouse seed builder; it does not
// change the tag shown here.

import { useEffect, useState } from "react";

import type { TagReviewItem } from "../api/tagReview";
import { BENCH_CODE, verdictLabel } from "../store/tagReview";
import { useTagReviewStore } from "../store/tagReviewStore";

function ft(v: number | null): string {
  return v == null ? "?" : `${Math.round(v).toLocaleString()} ft`;
}

export function TagReviewStrip({ item }: { item: TagReviewItem }) {
  const items = useTagReviewStore((s) => s.items);
  const saving = useTagReviewStore((s) => s.saving);
  const error = useTagReviewStore((s) => s.error);
  const decide = useTagReviewStore((s) => s.decide);
  const step = useTagReviewStore((s) => s.step);

  const [note, setNote] = useState(item.note ?? "");
  const [bench, setBench] = useState(item.verdict_bench ?? "");
  useEffect(() => {
    setNote(item.note ?? "");
    setBench(item.verdict_bench ?? "");
  }, [item.id, item.note, item.verdict_bench]);

  const pos = items.findIndex((i) => i.id === item.id) + 1;
  const left = items.filter((i) => i.verdict == null).length;
  const benchCode = bench.trim().toUpperCase();
  const benchOk = BENCH_CODE.test(benchCode);
  const options = Array.from(
    new Set(
      [item.proposed, item.runner_up, item.current_tag].filter(
        (c): c is string => !!c && c !== "OTHER",
      ),
    ),
  );

  return (
    <div className="tag-review-strip">
      <div className="tag-review-strip-facts">
        <strong>
          {pos} of {items.length}
        </strong>
        <span className="tag-review-strip-name">{item.well_name ?? item.api10}</span>
        <span>
          {item.county ?? "?"} · today <b>{item.current_tag ?? "?"}</b>
          {item.proposed ? (
            <>
              {" "}→ proposed <b>{item.proposed}</b>
            </>
          ) : (
            <> · no bench proposed</>
          )}
        </span>
        <span title="Depth judged (survey lateral median where one exists, else header). Where the proposal comes from a local band, also the distance to the median depth of that bench's neighbours.">
          {ft(item.depth_ft)} ({item.depth_source === "tvd_ft" ? "header" : (item.depth_source ?? "?")})
          {item.proposed && item.delta_ft != null
            ? `, ${ft(item.delta_ft)} from the ${item.proposed} median of ${item.witnesses ?? "?"} wells`
            : item.proposed
              ? ", proposed from depth, no local band"
              : ""}
        </span>
        {!item.proposed && (
          <span className="tag-review-strip-hint">
            Nothing to agree with: keep {item.current_tag ?? "today's tag"}, or type a bench and
            press Set bench.
          </span>
        )}
        {item.runner_up && (
          <span title="The next nearest bench band and how much farther it sits">
            next nearest {item.runner_up}, {ft(item.margin_ft)} farther
          </span>
        )}
        {item.verdict && (
          <span className={`tag-review-verdict tag-review-v-${item.verdict}`}>
            {verdictLabel(item)}
          </span>
        )}
      </div>
      <div className="tag-review-strip-actions">
        {item.proposed && (
          <button
            type="button"
            className="tb-btn tag-review-agree"
            disabled={saving}
            onClick={() => void decide({ verdict: "agree", note }, true)}
            title={`Record ${item.proposed} for this well`}
          >
            Agree: {item.proposed}
          </button>
        )}
        <button
          type="button"
          className="tb-btn"
          disabled={saving}
          onClick={() => void decide({ verdict: "reject", note }, true)}
          title={
            item.proposed
              ? `Reject ${item.proposed}: the well keeps ${item.current_tag ?? "today's tag"}`
              : `Record that the well keeps ${item.current_tag ?? "today's tag"}`
          }
        >
          {item.proposed ? "Reject" : `Keep ${item.current_tag ?? "tag"}`}
        </button>
        <input
          type="text"
          list="tag-review-benches"
          placeholder="other bench"
          value={bench}
          onChange={(e) => setBench(e.target.value)}
          aria-label="Other bench code"
          className="tag-review-bench"
        />
        <datalist id="tag-review-benches">
          {options.map((c) => (
            <option key={c} value={c} />
          ))}
        </datalist>
        <button
          type="button"
          className="tb-btn"
          disabled={saving || !benchOk}
          onClick={() =>
            void decide({ verdict: "bench", verdict_bench: benchCode, note }, true)
          }
          title={
            benchOk
              ? "Record a bench of your own for this well"
              : "Type a bench code in the box first, for example WCB_2"
          }
        >
          Set bench
        </button>
        <button
          type="button"
          className="tb-btn"
          disabled={saving}
          onClick={() => void decide({ verdict: "suspect_tvd", note }, true)}
          title="The depth is not to be trusted: no tag call, the well goes to the depth-exclusion list"
        >
          Suspect TVD
        </button>
        <input
          type="text"
          placeholder="note (optional)"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          aria-label="Note"
          className="tag-review-note"
        />
        {item.verdict && (
          <button
            type="button"
            className="inspect-modal-linkbtn"
            disabled={saving}
            onClick={() => void decide({ verdict: null }, false)}
          >
            clear
          </button>
        )}
        <span className="tag-review-strip-nav">
          <button
            type="button"
            className="tb-btn"
            disabled={pos <= 1}
            onClick={() => step(-1)}
          >
            ‹ prev
          </button>
          <button
            type="button"
            className="tb-btn"
            disabled={pos >= items.length}
            onClick={() => step(1)}
          >
            next ›
          </button>
          <span className="muted">{left} undecided</span>
        </span>
      </div>
      {error && <div className="tag-review-msg">{error}</div>}
    </div>
  );
}

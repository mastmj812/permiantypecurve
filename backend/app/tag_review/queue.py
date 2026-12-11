"""Pure parts of the tag review queue: read the screen's CSV, write the verdict CSV.

In:  ``review_queue.csv`` from engineering_db ``scripts.tag_neighbor_screen``
     (one row per flagged well; ``neighbour_api10s`` is ``;``-separated).
Out: a card file in the layout engineering_db ``scripts/tag_rule_seeds.py``
     reads (``cards_sample.csv``): card, section, basin, api10, well_name,
     county, live, input, proposed, verdict, verdict_source.

The verdict text follows that reader's grammar: ``AGREE`` takes the proposed
bench, ``REJECT`` keeps today's tag, a bare bench code is the reviewer's own
call, ``SUSPECT TVD`` sends the well to the depth-exclusion list. A note is
appended after a full stop, which the reader ignores.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

VERDICTS = ("agree", "reject", "bench", "suspect_tvd")
BENCH_CODE = re.compile(r"^[A-Z][A-Z0-9_]*$")
REQUIRED_COLUMNS = ("api10", "current_tag", "proposed")
EXPORT_COLUMNS = (
    "card",
    "section",
    "basin",
    "api10",
    "well_name",
    "county",
    "live",
    "input",
    "proposed",
    "verdict",
    "verdict_source",
)


class QueueError(ValueError):
    """The uploaded file is not a review queue this screen wrote."""


@dataclass(frozen=True)
class QueueRow:
    item: int
    api10: str
    well_name: str | None
    basin: str | None
    county: str | None
    flag_class: str | None
    current_tag: str | None
    proposed: str | None
    runner_up: str | None
    depth_ft: float | None
    depth_source: str | None
    band_med_ft: float | None
    delta_ft: float | None
    margin_ft: float | None
    witnesses: int | None
    neighbour_api10s: list[str]
    source_row: dict[str, Any]


def _text(v: str | None) -> str | None:
    v = (v or "").strip()
    return v or None


def _num(v: str | None) -> float | None:
    t = _text(v)
    if t is None:
        return None
    try:
        f = float(t)
    except ValueError:
        return None
    return f if f == f else None  # NaN -> None


def _api10(v: str | None) -> str | None:
    t = _text(v)
    if t is None:
        return None
    t = t.split(".", 1)[0]  # a spreadsheet may have turned it into 3002539703.0
    return t.zfill(10) if t.isdigit() and len(t) <= 10 else None


def parse_queue_csv(text: str) -> list[QueueRow]:
    """Rows of an uploaded review queue. Raises QueueError on a file that
    lacks the needed columns, has a bad api10 or repeats a well."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    cols = set(reader.fieldnames or [])
    missing = [c for c in REQUIRED_COLUMNS if c not in cols]
    if missing:
        raise QueueError(f"not a review queue: missing column(s) {', '.join(missing)}")
    out: list[QueueRow] = []
    seen: set[str] = set()
    for n, r in enumerate(reader, start=1):
        api = _api10(r.get("api10"))
        if api is None:
            raise QueueError(f"row {n}: api10 {r.get('api10')!r} is not a 10-digit API")
        if api in seen:
            raise QueueError(f"row {n}: well {api} appears twice")
        seen.add(api)
        item = _num(r.get("item"))
        wit = _num(r.get("witnesses"))
        neighbours = [
            a for a in (_api10(x) for x in (r.get("neighbour_api10s") or "").split(";")) if a
        ]
        out.append(
            QueueRow(
                item=int(item) if item is not None else n,
                api10=api,
                well_name=_text(r.get("well_name")),
                basin=_text(r.get("basin")),
                county=_text(r.get("county")),
                flag_class=_text(r.get("flag_class")),
                current_tag=_text(r.get("current_tag")),
                proposed=_text(r.get("proposed")),
                runner_up=_text(r.get("runner_up")),
                depth_ft=_num(r.get("depth_ft")),
                depth_source=_text(r.get("depth_source")),
                band_med_ft=_num(r.get("band_med_ft")),
                delta_ft=_num(r.get("delta_ft")),
                margin_ft=_num(r.get("margin_ft")),
                witnesses=int(wit) if wit is not None else None,
                neighbour_api10s=[a for a in dict.fromkeys(neighbours) if a != api],
                source_row={k: v for k, v in r.items() if k is not None},
            )
        )
    if not out:
        raise QueueError("the file has no rows")
    return out


def check_verdict(verdict: str | None, bench: str | None) -> tuple[str | None, str | None]:
    """Normalised (verdict, bench). Raises QueueError on a verdict the seed
    reader could not read back."""
    if verdict is None:
        return None, None
    v = verdict.strip().lower()
    if v not in VERDICTS:
        raise QueueError(f"verdict must be one of {', '.join(VERDICTS)}")
    if v != "bench":
        return v, None
    code = (bench or "").strip().upper()
    if not BENCH_CODE.match(code):
        raise QueueError("a bench verdict needs a bench code such as WCB_2")
    return v, code


def verdict_text(verdict: str | None, bench: str | None, note: str | None) -> str:
    """The verdict as the seed reader's grammar writes it; '' when undecided."""
    head = {
        "agree": "AGREE",
        "reject": "REJECT",
        "suspect_tvd": "SUSPECT TVD",
        "bench": bench or "",
    }.get(verdict or "", "")
    if not head:
        return ""
    n = " ".join((note or "").split())
    return f"{head}. {n}" if n else head


def section_of(flag_class: str | None, source_row: dict[str, Any]) -> str:
    return str(source_row.get("flag_group") or flag_class or "")


def export_csv(items: list[dict[str, Any]]) -> str:
    """The batch as a card file. ``items`` are dicts with the TagReviewItem
    fields; undecided items are written with an empty verdict (the seed
    reader holds them)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS, lineterminator="\n")
    w.writeheader()
    for it in sorted(items, key=lambda x: (x["item"], x["api10"])):
        decided: datetime | None = it.get("decided_at")
        who = it.get("decided_by") or "reviewer"
        text = verdict_text(it.get("verdict"), it.get("verdict_bench"), it.get("note"))
        w.writerow(
            {
                "card": it["item"],
                "section": section_of(it.get("flag_class"), it.get("source_row") or {}),
                "basin": it.get("basin") or "",
                "api10": it["api10"],
                "well_name": it.get("well_name") or "",
                "county": it.get("county") or "",
                "live": it.get("current_tag") or "",
                "input": it.get("current_tag") or "",
                "proposed": it.get("proposed") or "",
                "verdict": text,
                "verdict_source": (
                    f"{who} {decided.date().isoformat()} (anduin tag review, {it['batch']})"
                    if text and decided
                    else ""
                ),
            }
        )
    return buf.getvalue()

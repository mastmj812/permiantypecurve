"""Tag review queue: the screen's CSV in, a seed-readable card file out.

``_seed_read`` is a copy of ``read`` in engineering_db
``scripts/tag_rule_seeds.py`` (the consumer of the export). It pins the
grammar this module writes; if the reader changes there, change both.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime

import pytest

from app.tag_review.queue import (
    EXPORT_COLUMNS,
    QueueError,
    check_verdict,
    export_csv,
    parse_queue_csv,
    verdict_text,
)

_CODE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _seed_read(text: object, proposed: str, keep: object) -> tuple[str, object]:
    v = text.strip() if isinstance(text, str) else ""
    head = v.split(".", 1)[0].strip()
    low = head.lower()
    if low in ("agree", "accept", "accepted"):
        return "call", proposed
    if low.startswith(("suspect tvd", "suspect depth")):
        return "exclusion", None
    if low.startswith("reject"):
        return ("hold", None) if keep == "OTHER" else ("call", keep)
    if _CODE.match(head):
        return "call", head
    return "hold", None


QUEUE = (
    "item,api10,well_name,operator,basin,state_code,county,flag_class,current_tag,tag_source,"
    "proposed,depth_ft,depth_source,tvd_ft,band_med_ft,delta_ft,witnesses,runner_up,margin_ft,"
    "precheck,neighbour_api10s,verdict,note\n"
    "1,3002539703,LOMAS ROJAS 26 STATE COM #004H,EOG,delaware,30,Lea,delaware OTHER->AVA_0,OTHER,"
    "novi,AVA_0,9443,tvd_ft,9443,9460,17,26,AVA_2,594,pass,3002542157;3002542567;3002539703,,\n"
    '2,4217338000,"SMITH, A 1H",XTO,midland,42,Glasscock,midland OTHER->WCD,OTHER,enverus,WCD,'
    "9120,survey,9150,9105,15,7,WCC,410,pass,4217338001,,\n"
)


def test_parse_queue_reads_the_screen_columns() -> None:
    rows = parse_queue_csv(QUEUE)
    assert [r.api10 for r in rows] == ["3002539703", "4217338000"]
    a = rows[0]
    assert (a.item, a.current_tag, a.proposed, a.runner_up) == (1, "OTHER", "AVA_0", "AVA_2")
    assert (a.depth_ft, a.band_med_ft, a.delta_ft, a.margin_ft, a.witnesses) == (
        9443.0,
        9460.0,
        17.0,
        594.0,
        26,
    )
    # the subject is never its own neighbour
    assert a.neighbour_api10s == ["3002542157", "3002542567"]
    assert rows[1].well_name == "SMITH, A 1H"
    assert a.source_row["operator"] == "EOG"


def test_parse_queue_refuses_a_wrong_file() -> None:
    with pytest.raises(QueueError, match="missing column"):
        parse_queue_csv("api10,well_name\n3002539703,X\n")
    with pytest.raises(QueueError, match="not a 10-digit API"):
        parse_queue_csv("api10,current_tag,proposed\nabc,OTHER,WCD\n")
    with pytest.raises(QueueError, match="appears twice"):
        parse_queue_csv("api10,current_tag,proposed\n3002539703,OTHER,WCD\n3002539703,OTHER,WCD\n")
    with pytest.raises(QueueError, match="no rows"):
        parse_queue_csv("api10,current_tag,proposed\n")


def test_parse_queue_restores_an_api_a_spreadsheet_mangled() -> None:
    rows = parse_queue_csv("api10,current_tag,proposed\n3002539703.0,OTHER,WCD\n")
    assert rows[0].api10 == "3002539703"
    assert rows[0].item == 1  # no item column: file order


def test_check_verdict() -> None:
    assert check_verdict(None, "WCD") == (None, None)
    assert check_verdict("AGREE", "WCD") == ("agree", None)
    assert check_verdict("bench", " wcb_2 ") == ("bench", "WCB_2")
    with pytest.raises(QueueError):
        check_verdict("bench", None)
    with pytest.raises(QueueError):
        check_verdict("bench", "WCB 2")
    with pytest.raises(QueueError):
        check_verdict("maybe", None)


def _item(
    n: int, api10: str, verdict: str | None, bench: str | None = None, note: str | None = None
):
    return {
        "batch": "other-2026-12-09",
        "item": n,
        "api10": api10,
        "well_name": f"WELL, {n}H",
        "basin": "delaware",
        "county": "Lea",
        "flag_class": "delaware OTHER->AVA_0",
        "current_tag": "OTHER",
        "proposed": "AVA_0",
        "verdict": verdict,
        "verdict_bench": bench,
        "note": note,
        "decided_by": "Michael" if verdict else None,
        "decided_at": datetime(2026, 12, 11, 15, 0, tzinfo=UTC) if verdict else None,
        "source_row": {},
    }


def test_export_round_trips_through_the_seed_reader() -> None:
    items = [
        _item(3, "3002500003", "bench", "WCC", "sits with the WCC pad to the east. See 2H"),
        _item(1, "3002500001", "agree"),
        _item(2, "3002500002", "reject"),
        _item(4, "3002500004", "suspect_tvd", note="header depth only"),
        _item(5, "3002500005", None),
    ]
    rows = list(csv.DictReader(io.StringIO(export_csv(items))))
    assert tuple(rows[0].keys()) == EXPORT_COLUMNS
    assert [r["card"] for r in rows] == ["1", "2", "3", "4", "5"]
    got = {r["api10"]: _seed_read(r["verdict"], r["proposed"], r["input"]) for r in rows}
    assert got == {
        "3002500001": ("call", "AVA_0"),  # agree takes the proposed bench
        "3002500002": ("hold", None),  # reject on an OTHER well pins nothing
        "3002500003": ("call", "WCC"),  # the reviewer's own bench; the note is ignored
        "3002500004": ("exclusion", None),
        "3002500005": ("hold", None),  # undecided
    }
    assert rows[0]["verdict_source"] == "Michael 2026-12-11 (anduin tag review, other-2026-12-09)"
    assert rows[4]["verdict"] == "" and rows[4]["verdict_source"] == ""
    assert rows[2]["well_name"] == "WELL, 3H"


def test_reject_on_a_tagged_well_keeps_its_tag() -> None:
    it = _item(1, "3002500001", "reject")
    it["current_tag"], it["proposed"] = "WCC", "WCB_2"
    r = next(csv.DictReader(io.StringIO(export_csv([it]))))
    assert _seed_read(r["verdict"], r["proposed"], r["input"]) == ("call", "WCC")


def test_verdict_text_flattens_a_multi_line_note() -> None:
    assert verdict_text("agree", None, " two\nlines ") == "AGREE. two lines"
    assert verdict_text(None, None, "x") == ""

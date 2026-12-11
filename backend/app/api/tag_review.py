"""Formation-tag review queue endpoints.

POST  /api/tag-review/batches/upload      multipart review_queue.csv + batch name
        -> adds the flagged wells of a batch. A well already in the batch
           keeps its verdict; its screen columns are refreshed.
GET   /api/tag-review/batches             batches with item and decided counts
GET   /api/tag-review/items?batch=        the items of a batch, in queue order
PATCH /api/tag-review/items/{id}          record or clear a verdict
GET   /api/tag-review/batches/{batch}/export.csv
        -> the batch as a card file for engineering_db scripts/tag_rule_seeds.py

No endpoint here changes a tag. The export is carried to the warehouse repo
by hand, and a seed load there is its own step.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.auth import get_current_user
from app.core.logging import get_logger
from app.db.models import TagReviewItem, User
from app.db.session import get_session
from app.tag_review.queue import QueueError, check_verdict, export_csv, parse_queue_csv

router = APIRouter(prefix="/tag-review", tags=["tag-review"])
log = get_logger("api.tag_review")

_BATCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024


class TagReviewItemOut(BaseModel):
    id: uuid.UUID
    batch: str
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
    verdict: str | None
    verdict_bench: str | None
    note: str | None
    decided_by: str | None
    decided_at: datetime | None


class TagReviewBatchOut(BaseModel):
    batch: str
    items: int
    decided: int
    created_at: datetime | None


class UploadOut(BaseModel):
    batch: str
    added: int
    refreshed: int
    items: int


class VerdictIn(BaseModel):
    verdict: str | None = None
    verdict_bench: str | None = None
    note: str | None = None


def _out(r: TagReviewItem) -> TagReviewItemOut:
    return TagReviewItemOut(
        id=r.id,
        batch=r.batch,
        item=r.item,
        api10=r.api10,
        well_name=r.well_name,
        basin=r.basin,
        county=r.county,
        flag_class=r.flag_class,
        current_tag=r.current_tag,
        proposed=r.proposed,
        runner_up=r.runner_up,
        depth_ft=r.depth_ft,
        depth_source=r.depth_source,
        band_med_ft=r.band_med_ft,
        delta_ft=r.delta_ft,
        margin_ft=r.margin_ft,
        witnesses=r.witnesses,
        neighbour_api10s=list(r.neighbour_api10s or []),
        verdict=r.verdict,
        verdict_bench=r.verdict_bench,
        note=r.note,
        decided_by=r.decided_by,
        decided_at=r.decided_at,
    )


def _batch_or_422(name: str) -> str:
    name = name.strip()
    if not _BATCH_NAME.match(name):
        raise HTTPException(
            status_code=422,
            detail="batch name: letters, digits, dot, dash or underscore, 64 characters at most",
        )
    return name


@router.post("/batches/upload", response_model=UploadOut)
async def upload_batch(
    file: UploadFile = File(...),
    batch: str = Form(...),
    session: Session = Depends(get_session),
) -> UploadOut:
    name = _batch_or_422(batch)
    raw = await file.read()
    if len(raw) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="file is larger than 20 MB")
    try:
        rows = parse_queue_csv(raw.decode("utf-8-sig"))
    except UnicodeDecodeError as e:
        raise HTTPException(status_code=422, detail="the file is not UTF-8 text") from e
    except QueueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    existing = {
        r.api10: r
        for r in session.execute(select(TagReviewItem).where(TagReviewItem.batch == name)).scalars()
    }
    added = refreshed = 0
    for q in rows:
        fields: dict[str, Any] = asdict(q)
        api10 = fields.pop("api10")
        row = existing.get(api10)
        if row is None:
            session.add(TagReviewItem(batch=name, api10=api10, **fields))
            added += 1
        else:
            # Screen columns follow the new file; the verdict stays.
            for k, v in fields.items():
                setattr(row, k, v)
            refreshed += 1
    session.commit()
    log.info("tag_review_uploaded", batch=name, added=added, refreshed=refreshed)
    return UploadOut(batch=name, added=added, refreshed=refreshed, items=len(existing) + added)


@router.get("/batches", response_model=list[TagReviewBatchOut])
def list_batches(session: Session = Depends(get_session)) -> list[TagReviewBatchOut]:
    rows = session.execute(
        select(
            TagReviewItem.batch,
            func.count().label("items"),
            func.count(TagReviewItem.verdict).label("decided"),
            func.min(TagReviewItem.created_at).label("created_at"),
        )
        .group_by(TagReviewItem.batch)
        .order_by(func.min(TagReviewItem.created_at).desc())
    ).all()
    return [
        TagReviewBatchOut(batch=r.batch, items=r.items, decided=r.decided, created_at=r.created_at)
        for r in rows
    ]


def _items(session: Session, batch: str) -> list[TagReviewItem]:
    return list(
        session.execute(
            select(TagReviewItem)
            .where(TagReviewItem.batch == batch)
            .order_by(TagReviewItem.item, TagReviewItem.api10)
        ).scalars()
    )


@router.get("/items", response_model=list[TagReviewItemOut])
def list_items(batch: str, session: Session = Depends(get_session)) -> list[TagReviewItemOut]:
    return [_out(r) for r in _items(session, batch)]


@router.patch("/items/{item_id}", response_model=TagReviewItemOut)
def set_verdict(
    item_id: uuid.UUID,
    body: VerdictIn,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_user),
) -> TagReviewItemOut:
    row = session.get(TagReviewItem, item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no such review item")
    try:
        verdict, bench = check_verdict(body.verdict, body.verdict_bench)
    except QueueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    row.verdict = verdict
    row.verdict_bench = bench
    row.note = (body.note or "").strip() or None
    if verdict is None:
        row.decided_by = None
        row.decided_at = None
    else:
        row.decided_by = user.display_name or user.email.split("@", 1)[0]
        row.decided_at = datetime.now(UTC)
    session.commit()
    session.refresh(row)
    return _out(row)


@router.get("/batches/{batch}/export.csv")
def export_batch(batch: str, session: Session = Depends(get_session)) -> Response:
    rows = _items(session, batch)
    if not rows:
        raise HTTPException(status_code=404, detail="no such batch")
    text = export_csv(
        [
            {
                "batch": r.batch,
                "item": r.item,
                "api10": r.api10,
                "well_name": r.well_name,
                "basin": r.basin,
                "county": r.county,
                "flag_class": r.flag_class,
                "current_tag": r.current_tag,
                "proposed": r.proposed,
                "verdict": r.verdict,
                "verdict_bench": r.verdict_bench,
                "note": r.note,
                "decided_by": r.decided_by,
                "decided_at": r.decided_at,
                "source_row": r.source_row,
            }
            for r in rows
        ]
    )
    return Response(
        content=text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{batch}_verdicts.csv"'},
    )

"""Per-stream well membership on a type curve (docs/per-stream-membership/DESIGN.md). Pure: no DB, no HTTP.

A curve has one cohort (``included_api10s``). By default every cohort well feeds every stream. This module holds the
exceptions, for gas and water only (oil decides the cohort and is never switched):

  * ``excluded``: a cohort well that does NOT feed the stream (its vendor water is dropped, its oil and gas stay);
  * ``extra``:    a well OUTSIDE the cohort that feeds the stream only (a measured-water well added for its water).

Stored on ``type_curves.stream_membership`` as

    {"water": {"excluded": {api10: {"code", "note", "at"}}, "extra": {api10: {"at"}}, "source": "manual"}}

``{}`` = nothing switched: the curve computes exactly as it did before this column existed. Nothing here ever switches a
well on its own: every entry is written by an engineer's request (Michael 2026-12-28: manual only; the water-source
convention of 2026-08-17, "flag only, nothing auto-excluded", stands).

Rules the functions below enforce:

  * an ``extra`` well needs the stream in RATIO mode. Its water has no matching oil in the curve, so it can only teach the
    ratio (water / oil on the same wells), which is then applied to the curve's own oil. In Arps mode it is refused.
  * a stream's members = cohort wells not excluded (cohort order) + extras (insertion order).
  * ``source = "ratio_cohort"`` marks a block that was translated from a ``ratio_cohorts`` request (deal-intake's
    handoff) or back-filled from a saved one. Such a block keeps the old ratio-cohort behaviour: it is dropped when the
    stream leaves ratio mode, it names a fixed well list (a well added to the cohort later does not join it), and it is
    kept even when the list equals the cohort (the fit then still reports itself as a ratio cohort). A block an engineer
    has edited is ``"manual"``: it is never dropped silently, and a well added to the cohort feeds every stream.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from boxfit.tc.aggregate import WellSeries

STREAMS: tuple[str, ...] = ("gas", "water")
REASON_CODES: tuple[str, ...] = (
    "water_calculated",
    "water_gas_tied",
    "water_oil_ratio_high",
    "water_indeterminate",
    "other",
)
MIN_MEMBERS = 3  # a switched stream needs at least this many wells with a forecast, in either mode
MAX_EXTRA = 500
SOURCE_MANUAL = "manual"
SOURCE_RATIO_COHORT = "ratio_cohort"
_RATES_ATTR = {"gas": "gas_rates", "water": "water_rates"}

Membership = dict[str, dict[str, Any]]


def _block(mem: Mapping[str, Any] | None, stream: str) -> Mapping[str, Any]:
    return (mem or {}).get(stream) or {}


def excluded(mem: Mapping[str, Any] | None, stream: str) -> set[str]:
    return set(_block(mem, stream).get("excluded") or {})


def extras(mem: Mapping[str, Any] | None, stream: str) -> list[str]:
    return list(_block(mem, stream).get("extra") or {})


def is_custom(mem: Mapping[str, Any] | None, stream: str) -> bool:
    """True when the stream's wells differ from the cohort (any exclusion or any extra)."""
    b = _block(mem, stream)
    return bool(b.get("excluded")) or bool(b.get("extra"))


def has_block(mem: Mapping[str, Any] | None, stream: str) -> bool:
    """True when the stream has its own well list: switched wells, or a ratio cohort (which may equal the cohort)."""
    return stream in (mem or {})


def members(mem: Mapping[str, Any] | None, included: Sequence[str], stream: str) -> list[str]:
    """The wells that feed ``stream``: cohort wells not excluded, then the extras."""
    out = [a for a in included if a not in excluded(mem, stream)]
    seen = set(out)
    return out + [a for a in extras(mem, stream) if a not in seen]


def counts(mem: Mapping[str, Any] | None, included: Sequence[str], stream: str) -> dict[str, int]:
    return {
        "n_cohort": len(included),
        "n_excluded": len(excluded(mem, stream) & set(included)),
        "n_extra": len(extras(mem, stream)),
        "n_members": len(members(mem, included, stream)),
    }


def normalize(raw: Mapping[str, Any] | None, included: Sequence[str]) -> Membership:
    """Validate a stored / requested membership against the cohort and return its canonical form (empty blocks dropped,
    so ``{}`` always means "nothing switched"). Raises ValueError (-> 400)."""
    inc = set(included)
    out: Membership = {}
    for stream, block in (raw or {}).items():
        if stream not in STREAMS:
            raise ValueError(
                f"stream_membership[{stream!r}]: only {' / '.join(STREAMS)} can be switched (oil decides the cohort)"
            )
        block = block or {}
        unknown = set(block) - {"excluded", "extra", "source"}
        if unknown:
            raise ValueError(f"stream_membership[{stream!r}] has unknown keys {sorted(unknown)}")
        exc: dict[str, dict[str, Any]] = {}
        for api10, entry in (block.get("excluded") or {}).items():
            a = str(api10)
            if a not in inc:
                raise ValueError(
                    f"stream_membership[{stream!r}].excluded: {a} is not in the cohort"
                )
            e = dict(entry or {})
            code = e.get("code") or "other"
            if code not in REASON_CODES:
                raise ValueError(
                    f"stream_membership[{stream!r}].excluded[{a}]: unknown reason code {code!r}"
                )
            exc[a] = {"code": code, "note": e.get("note"), "at": e.get("at")}
        ext: dict[str, dict[str, Any]] = {}
        for api10, entry in (block.get("extra") or {}).items():
            a = str(api10)
            if a in inc:
                raise ValueError(
                    f"stream_membership[{stream!r}].extra: {a} is in the cohort (a cohort well already feeds the stream)"
                )
            ext[a] = {"at": (entry or {}).get("at")}
        if len(ext) > MAX_EXTRA:
            raise ValueError(
                f"stream_membership[{stream!r}].extra has {len(ext)} wells; max {MAX_EXTRA}"
            )
        source = block.get("source") or SOURCE_MANUAL
        if source not in (SOURCE_MANUAL, SOURCE_RATIO_COHORT):
            raise ValueError(f"stream_membership[{stream!r}].source: unknown {source!r}")
        if exc or ext or source == SOURCE_RATIO_COHORT:
            out[stream] = {"excluded": exc, "extra": ext, "source": source}
    return out


def validate_modes(mem: Mapping[str, Any] | None, ratio_modes: Mapping[str, str]) -> None:
    """Extras need ratio mode. Raises ValueError (-> 400) naming the stream and how many wells are in the way."""
    for stream in STREAMS:
        n = len(extras(mem, stream))
        if n and ratio_modes.get(stream) != "ratio":
            raise ValueError(
                f"{stream} has {n} {stream}-only well(s) and is in Arps mode: a {stream}-only well can only teach a ratio. "
                f"Switch {stream} to ratio mode, or remove the {stream}-only wells first"
            )


def from_ratio_cohort(
    cohort: Iterable[str], included: Sequence[str], at: str | None
) -> dict[str, Any]:
    """One stream's block for a ``ratio_cohorts`` list: cohort wells not on the list are excluded, listed wells outside
    the cohort are extras. The stream's members are then exactly the list (as a set)."""
    listed: dict[str, None] = {}
    for a in cohort:
        listed.setdefault(str(a), None)
    inc = set(included)
    return {
        "excluded": {
            a: {"code": "other", "note": "ratio cohort", "at": at}
            for a in included
            if a not in listed
        },
        "extra": {a: {"at": at} for a in listed if a not in inc},
        "source": SOURCE_RATIO_COHORT,
    }


def merge_ratio_cohorts(
    mem: Mapping[str, Any] | None,
    ratio_cohorts: Mapping[str, Sequence[str]] | None,
    included: Sequence[str],
    at: str | None,
) -> Membership:
    """Fold a request's ``ratio_cohorts`` into its membership. Where the stream already has a block naming the same
    wells, the block (with its reasons) is kept. A ratio-cohort block naming other wells is replaced: the explicit list
    wins, as it always has. A MANUAL block naming other wells is a conflict (ValueError -> 400), never overwritten."""
    out: Membership = copy.deepcopy(dict(mem or {}))
    for stream, ids in (ratio_cohorts or {}).items():
        if has_block(out, stream):
            if set(members(out, included, stream)) == {str(a) for a in ids}:
                continue
            if out[stream].get("source") != SOURCE_RATIO_COHORT:
                raise ValueError(
                    f"{stream}: ratio_cohorts names different wells than the curve's per-stream switches; "
                    "send one of the two, or edit the switches"
                )
        out[stream] = from_ratio_cohort(ids, included, at)
    return normalize(out, included)


def drop_ratio_cohort_blocks(
    mem: Mapping[str, Any] | None, ratio_modes: Mapping[str, str]
) -> Membership:
    """Drop the blocks that came from a ratio cohort for streams that are no longer in ratio mode (the behaviour a saved
    ratio cohort has always had). A manual block is kept: ``validate_modes`` then decides."""
    return {
        s: copy.deepcopy(dict(b))
        for s, b in (mem or {}).items()
        if not (b.get("source") == SOURCE_RATIO_COHORT and ratio_modes.get(s) != "ratio")
    }


def rebase(
    mem: Mapping[str, Any] | None, old_included: Sequence[str], new_included: Sequence[str]
) -> Membership:
    """The membership carried onto a changed cohort: a new version, or a cohort add / remove.

    manual block:        exclusions pruned to the new cohort (a removed well's switch goes with it; a re-add comes back
                         with every stream ON); an extra the new cohort now holds stops being an extra; a well new to
                         the cohort feeds every stream.
    ratio-cohort block:  the SAME well list as before, re-expressed against the new cohort (so a well new to the cohort
                         does not join the list, exactly as a saved ratio cohort behaved).
    Deep-copied."""
    inc = set(new_included)
    out: Membership = {}
    for stream, block in (mem or {}).items():
        if block.get("source") == SOURCE_RATIO_COHORT:
            old_exc, old_ext = block.get("excluded") or {}, block.get("extra") or {}
            new = from_ratio_cohort(members(mem, old_included, stream), new_included, None)
            for a, e in new["excluded"].items():
                e["at"] = (old_exc.get(a) or {}).get("at")
            for a, e in new["extra"].items():
                e["at"] = (old_ext.get(a) or {}).get("at")
            out[stream] = new
            continue
        exc = {a: copy.deepcopy(e) for a, e in (block.get("excluded") or {}).items() if a in inc}
        ext = {a: copy.deepcopy(e) for a, e in (block.get("extra") or {}).items() if a not in inc}
        if exc or ext:
            out[stream] = {"excluded": exc, "extra": ext, "source": SOURCE_MANUAL}
    return out


def apply_patch(
    mem: Mapping[str, Any] | None,
    included: Sequence[str],
    stream: str,
    *,
    exclude: Iterable[str] = (),
    include: Iterable[str] = (),
    add_extra: Iterable[str] = (),
    remove_extra: Iterable[str] = (),
    code: str = "other",
    note: str | None = None,
    at: str | None = None,
) -> Membership:
    """One engineer edit on one stream. Order: include, exclude, remove_extra, add_extra. The edited block becomes
    ``manual``. Raises ValueError (-> 400) on a well that cannot take the edit."""
    if stream not in STREAMS:
        raise ValueError(f"only {' / '.join(STREAMS)} can be switched (oil decides the cohort)")
    if code not in REASON_CODES:
        raise ValueError(f"unknown reason code {code!r}; one of {', '.join(REASON_CODES)}")
    inc = set(included)
    out: Membership = copy.deepcopy(dict(mem or {}))
    block = out.setdefault(stream, {"excluded": {}, "extra": {}, "source": SOURCE_MANUAL})
    exc: dict[str, Any] = block.setdefault("excluded", {})
    ext: dict[str, Any] = block.setdefault("extra", {})
    for a in map(str, include):
        exc.pop(a, None)
    for a in map(str, exclude):
        if a not in inc:
            raise ValueError(
                f"{a} is not in the cohort; only a cohort well can be switched off for {stream}"
            )
        exc[a] = {"code": code, "note": note, "at": at}
    for a in map(str, remove_extra):
        ext.pop(a, None)
    for a in map(str, add_extra):
        if a in inc:
            raise ValueError(
                f"{a} is in the cohort already; switch its {stream} on instead of adding it as {stream}-only"
            )
        ext.setdefault(a, {"at": at})
    block["source"] = SOURCE_MANUAL
    return normalize(out, included)


def mask_wells(
    wells: Sequence[WellSeries], mem: Mapping[str, Any] | None, streams: Iterable[str]
) -> list[WellSeries]:
    """The same wells with the named streams blanked on the wells excluded from them. The aggregator already leaves a
    well with no value out of that stream's percentiles, mean and well count, and keeps it for the other streams."""
    todo = [(s, excluded(mem, s)) for s in streams]
    todo = [(s, x) for s, x in todo if x]
    if not todo:
        return list(wells)
    out: list[WellSeries] = []
    for w in wells:
        for s, x in todo:
            if w.api10 not in x:
                continue
            if s == "gas":
                w = replace(w, gas_rates=[None] * len(w.gas_rates))
            else:
                w = replace(w, water_rates=[None] * len(w.water_rates))
        out.append(w)
    return out


def n_with_stream(wells: Sequence[WellSeries], stream: str) -> int:
    """Wells that contribute at least one value to ``stream``."""
    attr = _RATES_ATTR[stream]
    return sum(1 for w in wells if any(v is not None for v in getattr(w, attr)))

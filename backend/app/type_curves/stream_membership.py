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


# ----------------------------------------------------------------------------
# What the exports say (pure). Nothing here is written for a curve with no block:
# an unswitched curve's exports are unchanged.
# ----------------------------------------------------------------------------

REASON_SHORT: dict[str, str] = {
    "water_calculated": "vendor-calculated water",
    "water_gas_tied": "water tied to gas",
    "water_oil_ratio_high": "water / oil too high",
    "water_indeterminate": "water provenance unclear",
    "other": "other",
}


def reason_text(entry: Mapping[str, Any] | None) -> str:
    """One switched-off well's reason, in words. A handoff list's "other / ratio cohort" reads as what it is."""
    e = entry or {}
    code, note = e.get("code") or "other", e.get("note")
    if code == "other" and note == "ratio cohort":
        return "not on the handoff's list"
    if code == "other":
        return str(note) if note else "other"
    label = REASON_SHORT.get(code, code)
    return f"{label}: {note}" if note else label


def wells_text(mem: Mapping[str, Any] | None, included: Sequence[str], stream: str) -> str | None:
    """ "9 of 15 cohort wells + 4 water-only"; None when the stream has no block."""
    if not has_block(mem, stream):
        return None
    c = counts(mem, included, stream)
    base = f"{c['n_cohort'] - c['n_excluded']} of {c['n_cohort']} cohort wells"
    return f"{base} + {c['n_extra']} {stream}-only" if c["n_extra"] else base


def has_manual_block(mem: Mapping[str, Any] | None) -> bool:
    """True when an engineer has switched wells by hand on any stream (a handoff's ratio cohort alone is not that)."""
    return any((b or {}).get("source") == SOURCE_MANUAL for b in (mem or {}).values())


def zone_stream_wells_text(
    mem: Mapping[str, Any] | None, included: Sequence[str], ratio_modes: Mapping[str, str]
) -> str | None:
    """The drop's ``zone_stream_wells[<zone>]`` value: which wells fed gas / water, per stream that has a block, with the
    reasons counted. Declared only where an engineer switched wells by hand, so a drop of an untouched curve (including a
    deal-intake curve with its handoff cohort) carries no new key."""
    if not has_manual_block(mem):
        return None
    parts: list[str] = []
    for stream in ("water", "gas"):
        txt = wells_text(mem, included, stream)
        if txt is None:
            continue
        mode = "ratio vs cum oil" if ratio_modes.get(stream) == "ratio" else "Arps"
        tally: dict[str, int] = {}
        for e in (_block(mem, stream).get("excluded") or {}).values():
            code = e.get("code") or "other"
            # counted by reason class: a free-text note is not repeated in the drop
            k = (
                "not on the handoff's list"
                if (code, e.get("note")) == ("other", "ratio cohort")
                else REASON_SHORT.get(code, code)
            )
            tally[k] = tally.get(k, 0) + 1
        off = "; off: " + ", ".join(f"{n} {k}" for k, n in sorted(tally.items())) if tally else ""
        parts.append(f"{stream} ({mode}) fed by {txt}{off}")
    return " | ".join(parts) if parts else None


def metadata_rows(mem: Mapping[str, Any] | None, included: Sequence[str]) -> list[tuple[str, str]]:
    """Field / value rows for a curve's metadata export: per switched stream, the well count, the wells switched off with
    their reasons, and the stream-only wells. Empty for a curve with nothing switched."""
    rows: list[tuple[str, str]] = []
    for stream in STREAMS:
        txt = wells_text(mem, included, stream)
        if txt is None:
            continue
        block = _block(mem, stream)
        rows.append((f"{stream}_wells", txt))
        rows.append(
            (
                f"{stream}_wells_list_source",
                "engineer" if block.get("source") == SOURCE_MANUAL else "deal-intake handoff",
            )
        )
        exc = block.get("excluded") or {}
        if exc:
            rows.append(
                (
                    f"{stream}_wells_off",
                    "; ".join(f"{a} ({reason_text(exc[a])})" for a in included if a in exc),
                )
            )
        if block.get("extra"):
            rows.append((f"{stream}_only_wells", ", ".join(block["extra"])))
    return rows


def roster_cells(mem: Mapping[str, Any] | None, api10: str, in_cohort: bool) -> list[Any]:
    """[gas_used, water_used, stream_switch_reason] for one roster row. Blank for a well that is not in the cohort."""
    if not in_cohort:
        return [None, None, None]
    cells: list[Any] = []
    why: list[str] = []
    for stream in STREAMS:
        e = (_block(mem, stream).get("excluded") or {}).get(api10)
        cells.append("no" if e is not None else "yes")
        if e is not None:
            why.append(f"{stream}: {reason_text(e)}")
    return [*cells, "; ".join(why) or None]

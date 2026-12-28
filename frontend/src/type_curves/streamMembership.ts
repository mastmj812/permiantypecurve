// Per-stream well membership on a type curve — the pure pieces the wells
// page uses (backend: app/type_curves/stream_membership.py; design:
// docs/per-stream-membership/DESIGN.md).
//
// A cohort well feeds oil always. For gas and water it can be switched
// off, well by well. MANUAL ONLY (Michael 2026-12-28): nothing here ever
// picks wells — every function acts on the api10s it is handed.

import type {
  MembershipStream,
  StreamMembership,
  WorkspaceWell,
} from "../api/typeCurves";

export const MEMBERSHIP_STREAMS: MembershipStream[] = ["gas", "water"];

// Reason codes — must match backend REASON_CODES. The water_* codes
// describe water; a gas switch carries "other" + a note.
export const STREAM_REASONS: ReadonlyArray<{
  code: string;
  label: string;
  streams: ReadonlyArray<MembershipStream>;
}> = [
  { code: "water_calculated", label: "water is vendor-calculated (fixed ratio to oil)", streams: ["water"] },
  { code: "water_gas_tied", label: "water is tied to gas (fixed ratio to gas)", streams: ["water"] },
  { code: "water_oil_ratio_high", label: "water / oil too high to be an analog", streams: ["water"] },
  { code: "water_indeterminate", label: "water provenance unclear", streams: ["water"] },
  { code: "other", label: "other (say why in the note)", streams: ["gas", "water"] },
];

export function reasonsFor(stream: MembershipStream) {
  return STREAM_REASONS.filter((r) => r.streams.includes(stream));
}

export function reasonLabel(code: string | null | undefined): string {
  return STREAM_REASONS.find((r) => r.code === code)?.label ?? (code ?? "");
}

export function isUsed(w: WorkspaceWell, stream: MembershipStream): boolean {
  // Older backends omit the flags: absent = feeds the stream.
  return (stream === "gas" ? w.gas_used : w.water_used) !== false;
}

export interface StreamCounts {
  cohort: number;
  off: number;
  extra: number;
  members: number;
}

export function streamCounts(
  wells: WorkspaceWell[],
  membership: StreamMembership | null | undefined,
  stream: MembershipStream,
): StreamCounts {
  const off = wells.filter((w) => !isUsed(w, stream)).length;
  const extra = Object.keys(membership?.[stream]?.extra ?? {}).length;
  return { cohort: wells.length, off, extra, members: wells.length - off + extra };
}

// "Water: 14 of 31 cohort wells + 6 water-only"
export function countLine(stream: MembershipStream, c: StreamCounts): string {
  const name = stream === "gas" ? "Gas" : "Water";
  const base = `${name}: ${c.cohort - c.off} of ${c.cohort} cohort wells`;
  return c.extra > 0 ? `${base} + ${c.extra} ${stream}-only` : base;
}

// Why a cohort well is off for a stream (hover text); null when it is on.
export function offReason(
  membership: StreamMembership | null | undefined,
  stream: MembershipStream,
  api10: string,
): string | null {
  const e = membership?.[stream]?.excluded?.[api10];
  if (!e) return null;
  // A deal-intake handoff's fixed list is stored as other + "ratio cohort".
  if (e.code === "other" && e.note === "ratio cohort") return "not on the deal-intake handoff's list for this stream";
  if (e.code === "other") return e.note ? e.note : "other";
  const label = reasonLabel(e.code);
  return e.note ? `${label}: ${e.note}` : label;
}

// Total water / total oil over months 1-24 (wells.wor_total_24). Display only.
export function fmtWor(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);
}

// The wells of `api10s` whose switch would actually change (so a bulk
// "off" on rows that are already off sends nothing).
export function wouldChange(
  wells: WorkspaceWell[],
  api10s: Iterable<string>,
  stream: MembershipStream,
  turnOn: boolean,
): string[] {
  const pick = new Set(api10s);
  return wells
    .filter((w) => pick.has(w.api10) && isUsed(w, stream) !== turnOn)
    .map((w) => w.api10);
}

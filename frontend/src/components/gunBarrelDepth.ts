// Which depth the gun-barrel plots for a well, and how far to trust it.
//
// The depth of record for a cross-section is the median survey TVD along
// the lateral (warehouse curated.well_lateral_survey.lat_tvd_p50_ft): it is
// the depth the warehouse tag rule judges a formation tag on. The vendor
// header TVD (tvd_ft) is the fallback; in the Delaware it runs a median of
// ~32 ft deeper than the survey median. Display only: forecasts and exports
// keep reading tvd_ft.

import type { WellDetailLite } from "../api/wells";

export type DepthBasis = "survey" | "header" | "header_round100" | "planned";

type DepthFields = Pick<
  WellDetailLite,
  "tvd_ft" | "lat_tvd_p50_ft" | "depth_basis" | "directional_survey_is_planned"
>;

const finite = (v: number | null | undefined): v is number =>
  v != null && Number.isFinite(v);

/** Survey lateral median where the well has one, else the header TVD. */
export function plotDepthFt(w: DepthFields): number | null {
  if (finite(w.lat_tvd_p50_ft)) return w.lat_tvd_p50_ft;
  return finite(w.tvd_ft) ? w.tvd_ft : null;
}

/** Trust class of the plotted depth. Uses the server's value when present;
 *  the local rule is the same one (detail.depth_basis) for older payloads. */
export function depthBasisOf(w: DepthFields): DepthBasis | null {
  const known: DepthBasis[] = ["survey", "header", "header_round100", "planned"];
  if (w.depth_basis && (known as string[]).includes(w.depth_basis)) {
    return w.depth_basis as DepthBasis;
  }
  if (plotDepthFt(w) == null) return null;
  if (w.directional_survey_is_planned) return "planned";
  if (finite(w.lat_tvd_p50_ft)) return "survey";
  return w.tvd_ft! % 100 === 0 ? "header_round100" : "header";
}

/** Only a measured survey landing draws as a solid marker. */
export function isMeasuredDepth(basis: DepthBasis | null): boolean {
  return basis === "survey";
}

/** A pre-drill plan or a permit-round header: not a drilled depth. */
export function isSuspectDepth(basis: DepthBasis | null): boolean {
  return basis === "planned" || basis === "header_round100";
}

export const DEPTH_BASIS_LABEL: Record<DepthBasis, string> = {
  survey: "survey median",
  header: "header TVD",
  header_round100: "header TVD, round 100 (permit?)",
  planned: "planned survey",
};

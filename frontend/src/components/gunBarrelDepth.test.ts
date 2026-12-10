import { describe, expect, it } from "vitest";

import {
  depthBasisOf,
  isMeasuredDepth,
  isSuspectDepth,
  plotDepthFt,
} from "./gunBarrelDepth";

const w = (o: Record<string, unknown>) => ({
  tvd_ft: null,
  lat_tvd_p50_ft: null,
  depth_basis: null,
  directional_survey_is_planned: null,
  ...o,
});

describe("gun-barrel depth", () => {
  it("plots the survey median over the header TVD", () => {
    expect(plotDepthFt(w({ tvd_ft: 11_270, lat_tvd_p50_ft: 11_234 }))).toBe(11_234);
    expect(plotDepthFt(w({ tvd_ft: 11_270 }))).toBe(11_270);
    expect(plotDepthFt(w({}))).toBeNull();
  });

  it("classes the plotted depth like the warehouse evidence rule", () => {
    expect(depthBasisOf(w({ tvd_ft: 11_270, lat_tvd_p50_ft: 11_234 }))).toBe("survey");
    expect(depthBasisOf(w({ tvd_ft: 11_270 }))).toBe("header");
    expect(depthBasisOf(w({ tvd_ft: 11_300 }))).toBe("header_round100");
    // a planned survey is a plan whatever depth it carries
    expect(
      depthBasisOf(w({ tvd_ft: 11_270, lat_tvd_p50_ft: 11_234, directional_survey_is_planned: true })),
    ).toBe("planned");
    // a survey rescues a round-100 header
    expect(depthBasisOf(w({ tvd_ft: 11_300, lat_tvd_p50_ft: 11_288 }))).toBe("survey");
    expect(depthBasisOf(w({}))).toBeNull();
  });

  it("prefers the server's basis and ignores an unknown one", () => {
    expect(depthBasisOf(w({ tvd_ft: 11_270, depth_basis: "planned" }))).toBe("planned");
    expect(depthBasisOf(w({ tvd_ft: 11_270, depth_basis: "nonsense" }))).toBe("header");
  });

  it("draws only a survey landing solid and flags plans and permit depths", () => {
    expect(isMeasuredDepth("survey")).toBe(true);
    expect(isMeasuredDepth("header")).toBe(false);
    expect(isSuspectDepth("planned") && isSuspectDepth("header_round100")).toBe(true);
    expect(isSuspectDepth("header") || isSuspectDepth("survey")).toBe(false);
  });
});

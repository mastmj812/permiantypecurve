// Blue Ox v2 (.gpkg) keys that can be judged from the config alone.
// Mirrors backend exports/blueox_gpkg_context._zone_bench — the server
// decides at export; this only tells the modal which zones need a bench
// typed before the export can succeed.

// narvi's wine-rack bimodal suffix stripped (WCA_1_b -> WCA_1).
export const benchCode = (bench: string): string =>
  bench.endsWith("_b") ? bench.slice(0, -2) : bench;

export interface CanonicalBench {
  bench: string | null; // the one bench the v2 curve carries
  needsStated: boolean; // true = the engineer must type one
  options: string[]; // distinct mapped benches, sorted
}

export function canonicalBench(
  benches: string[],
  stated: string | null | undefined,
): CanonicalBench {
  const options = [...new Set(benches.map((b) => benchCode(b.trim())).filter(Boolean))].sort();
  const typed = stated?.trim();
  if (typed) return { bench: benchCode(typed), needsStated: false, options };
  if (options.length === 1) return { bench: options[0] ?? null, needsStated: false, options };
  return { bench: null, needsStated: true, options };
}

// 1-yr secant effective decline of a hyperbolic from its NOMINAL Di
// (per year): 1 - (1 + b*Di)^(-1/b); exponential at b = 0.
export function effectiveDecline(diNominal: number, b: number): number {
  return b > 1e-9 ? 1 - Math.pow(1 + b * diNominal, -1 / b) : 1 - Math.exp(-diNominal);
}

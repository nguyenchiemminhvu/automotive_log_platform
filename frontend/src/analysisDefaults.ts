/** Defaults shared by analysis views, the analysis window and compare modal. */
export const ANALYSIS_DEFAULTS = {
  statWindow: 30,
  statAlpha: 0.2,
  statBins: 25,
  jitterPeriod: 1000,
  jitterTolerance: 25,
  jitterDebounce: 0,
  jitterModulus: 65536,
  sketchK: 10,
} as const;

export const ANALYSIS_LIMITS = {
  minWindow: 1,
  minAlpha: 0.01,
  maxAlpha: 1,
  minPeriod: 0.001,
  minTolerance: 0,
  minDebounce: 0,
  minModulus: 2,
  minSketchK: 1,
  maxSketchK: 100,
} as const;

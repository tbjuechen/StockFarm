export interface Evaluation {
  observations: number;
  ic: number;
  train_ic: number;
  direction: number;
  groups: number[];
  score: number | null;
  same: boolean[];
  matches?: boolean[];
  signal?: string;
  excess?: number;
  win?: number;
  segments: { start: number; end: number; ic: number; excess: number | null }[];
}

export interface FactorRow {
  included?: boolean;
  excluded?: { by: string; rho: number | null; samples: number };
  name: string;
  key: string;
  revision: number;
  current_release: string;
  formula: string;
  coverage: number;
  value: number | null;
  bucket: number | null;
  percentile: number | null;
  test: Evaluation | null;
}

export interface Diagnosis {
  presets: number;
  examples: string[][];
  pool: string;
  pools: { id: string; name: string }[];
  date: number | null;
  snapshot: number | null;
  source: string;
  total: number;
  cached: number;
  count: number;
  skipped: number;
  pending: { key: string; version_id: string }[];
  missing: number;
  missing_pairs: number;
  filled: number;
  filled_pairs: number;
  series_start: number | null;
  summary: {
    weighted_excess: number | null;
    threshold: number;
    excluded: number;
    positive: number;
    negative: number;
  } | null;
  price_release: string | null;
  highlights: FactorRow[];
  items: FactorRow[];
  message: string;
}

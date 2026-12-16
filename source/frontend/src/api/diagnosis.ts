export const examples = [
  ["return_open", "回测用后复权开盘价", "adj_open", "基准"],
  ["high_52w", "52 周高点接近度", "adj_close/MAX(adj_high,252)", "学术因子"],
  [
    "momentum_12_1",
    "中期动量",
    "REF(adj_close,21)/REF(adj_close,252)-1",
    "学术因子",
  ],
  ["bias_20", "MA20 乖离率", "adj_close/MA(adj_close,20)-1", "经典指标"],
  ["ma_spread", "均线偏离率", "MA(adj_close,5)/MA(adj_close,20)-1", "经典指标"],
  ["relative_volume_5", "相对成交量", "volume/MA(REF(volume,1),5)", "经典指标"],
  ["return_5", "五日收益率", "RET(adj_close,5)", "经典指标"],
  ["volatility_20", "20 日波动率", "STD(RET(adj_close,1),20)", "经典指标"],
  [
    "risk_momentum",
    "波动调整动量",
    "RET(adj_close,20)/(STD(RET(adj_close,1),20)*4.472135955)",
    "自研因子",
  ],
  ["ma_5", "MA5", "MA(adj_close,5)", "经典指标"],
  ["ma_20", "MA20", "MA(adj_close,20)", "经典指标"],
];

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

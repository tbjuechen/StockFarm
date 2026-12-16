export interface Stock {
  symbol: string;
  name: string;
}
export interface Bar {
  trade_date: number;
  open: number;
  close: number;
  high: number;
  low: number;
  prev_close: number | null;
  volume: number;
  turnover: number | null;
  turnover_rate: number | null;
  pe_ttm?: number | null;
  pb_mrq?: number | null;
  ps_ttm?: number | null;
  pcf_ncf_ttm?: number | null;
  total_mv?: number | null;
  circ_mv?: number | null;
  adjust_flag?: number | null;
}
export interface Quote extends Stock {
  asset_type: "INDEX" | "STOCK";
  bars: Bar[];
  factor_source?: "baostock" | "qlib" | null;
  adjustment_ready: boolean;
  factors: Factor[];
  exchange: string;
  status: string;
}
export function dateLabel(day: number) {
  return String(day).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
}
export function amount(n: number | string | null | undefined) {
  if (n == null) return "—";
  const v = Number(n);
  if (!Number.isFinite(v)) return "—";
  if (Math.abs(v) >= 1e8) return (v / 1e8).toFixed(2) + "亿";
  if (Math.abs(v) >= 1e4) return (v / 1e4).toFixed(2) + "万";
  return String(v);
}
export function price(n?: number | null) {
  return n == null || !Number.isFinite(n) ? "—" : n.toFixed(2);
}
export function tone(n?: number | null) {
  return !n || !Number.isFinite(n) ? "" : n > 0 ? "up" : "down";
}
export function signed(n?: number | null) {
  return n == null || !Number.isFinite(n) ? "—" : (n > 0 ? "+" : "") + price(n);
}
export type Period = "日K" | "周K" | "月K" | "年K";
export function candles(bars: Bar[], period: Period) {
  const result: (Bar & { timestamp: number })[] = [];
  let lastKey = -1;
  for (const bar of bars) {
    const day = bar.trade_date;
    const timestamp = Date.parse(dateLabel(day) + "T00:00:00+08:00");
    const key =
      period === "日K"
        ? day
        : period === "周K"
          ? Math.floor((timestamp + 8 * 3600000 + 3 * 86400000) / 604800000)
          : Math.floor(day / (period === "月K" ? 100 : 10000));
    const prev = result[result.length - 1];
    if (!prev || lastKey !== key) {
      result.push({ ...bar, timestamp });
      lastKey = key;
      continue;
    }
    prev.high = Math.max(prev.high, bar.high);
    prev.low = Math.min(prev.low, bar.low);
    prev.close = bar.close;
    prev.volume += bar.volume;
    prev.turnover =
      prev.turnover == null || bar.turnover == null
        ? null
        : prev.turnover + bar.turnover;
    prev.turnover_rate = prev.turnover_rate == null || bar.turnover_rate == null
      ? null : prev.turnover_rate + bar.turnover_rate;
    for (const field of ["pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "total_mv", "circ_mv"] as const)
      prev[field] = bar[field];
    prev.trade_date = day;
    prev.timestamp = timestamp;
  }
  return result;
}

export interface Factor {
  ex_date: number;
  back_adjust_factor: number;
}
export type Adjustment = "不复权" | "前复权" | "后复权";

// Use one consistent basis even when the events were downloaded on different days.
export function adjustBars(bars: Bar[], factors: Factor[], mode: Adjustment) {
  if (mode === "不复权" || !bars.length || !factors.length) return bars;
  const last = bars[bars.length - 1].trade_date;
  const anchor =
    mode === "前复权"
      ? (factors.filter((f) => f.ex_date <= last).at(-1)?.back_adjust_factor ??
        1)
      : 1;
  let next = 0,
    multiplier = 1;
  return bars.map((b) => {
    while (next < factors.length && factors[next].ex_date <= b.trade_date)
      multiplier = factors[next++].back_adjust_factor;
    const scale = multiplier / anchor;
    return {
      ...b,
      open: b.open * scale,
      high: b.high * scale,
      low: b.low * scale,
      close: b.close * scale,
      prev_close: b.prev_close == null ? null : b.prev_close * scale,
    };
  });
}

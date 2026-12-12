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
}
export interface Quote extends Stock {
  asset_type: "INDEX" | "STOCK";
  bars: Bar[];
  exchange: string;
  status: string;
}
export function dateLabel(day: number) {
  return String(day).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
}
export function amount(n: number | string | null | undefined) {
  if (n == null) return "—";
  const v = Number(n);
  if (v >= 1e8) return (v / 1e8).toFixed(2) + "亿";
  if (v >= 1e4) return (v / 1e4).toFixed(2) + "万";
  return String(v);
}
export function price(n?: number | null) {
  return n == null ? "—" : n.toFixed(2);
}
export function tone(n?: number | null) {
  return !n ? "" : n > 0 ? "up" : "down";
}
export function signed(n?: number | null) {
  return n == null ? "—" : (n > 0 ? "+" : "") + price(n);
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
    prev.trade_date = day;
    prev.timestamp = timestamp;
  }
  return result;
}

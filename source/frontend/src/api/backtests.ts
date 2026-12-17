import { jsonRequest } from "./http";
export function api<T = any>(
  path: string,
  body?: unknown,
  method = body ? "POST" : "GET",
) {
  return jsonRequest<T>(
    "/api/backtests" + path,
    {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    path.endsWith("/picks") ? 3605000 : 15000,
  );
}
export const pct = (n: number | null) =>
  n == null ? "—" : (n * 100).toFixed(2) + "%";
export const states: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
};
export const factor = (key: string) => ({
  key,
  direction: 1 as number | string,
  weight: 1,
});
export function blank(key = "", start = 0, end = 0, benchmark = "000300.SH") {
  return {
    id: "",
    name: "未命名策略",
    description: "",
    code: "",
    mode: "form",
    config: {
      form: {
        factors: [factor(key)],
        combine_method: "equal",
        window: 60,
        preprocess: {
          winsorize: "mad",
          neutralize: "none",
          standardize: "zscore",
          industry_scheme: "sw2021",
        },
        selection: {
          top_n: 20,
          buffer_n: null as number | null,
          weighting: "equal",
          max_single_weight: 0.1,
          max_industry_weight: null as number | null,
        },
      },
      universe: {
        kind: "all",
        index_symbol: "000300.SH",
        field: "circ_mv",
        rank_start: 1,
        rank_end: 500,
        exclude_new_days: 60,
        exclude_st: true,
        min_amount: 0,
      },
      execution: {
        start_date: start,
        end_date: end,
        benchmark,
        rebalance: "monthly",
        rebalance_n: 5,
        initial_capital: 1000000,
        price_mode: "open",
        commission_rate: 0.00025,
        min_commission: 5,
        stamp_duty_rate: 0.0005,
        slippage_bps: 5,
        lot_size: 100,
        unfilled_cash_policy: "cash",
        strict_one_word: false,
        frictionless: false,
        timeout: 120,
      },
    },
  };
}

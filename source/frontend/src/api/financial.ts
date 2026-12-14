export const tabs = {
  indicators: [
    "主要指标",
    {
      ROEJQ: "加权净资产收益率",
      ROIC: "投入资本回报率",
      XSMLL: "销售毛利率",
      XSJLL: "销售净利率",
      ZCFZL: "资产负债率",
      TOTALOPERATEREVETZ: "营业总收入同比",
      PARENTNETPROFITTZ: "归母净利润同比",
      KCFJCXSYJLRTZ: "扣非净利润同比",
    },
  ],
  income: [
    "利润表",
    {
      TOTAL_OPERATE_INCOME: "营业总收入",
      OPERATE_INCOME: "营业收入",
      OPERATE_COST: "营业成本",
      RESEARCH_EXPENSE: "研发费用",
      OPERATE_PROFIT: "营业利润",
      NETPROFIT: "净利润",
      PARENT_NETPROFIT: "归母净利润",
      DEDUCT_PARENT_NETPROFIT: "扣非归母净利润",
    },
  ],
  balance: [
    "资产负债表",
    {
      TOTAL_ASSETS: "总资产",
      TOTAL_LIABILITIES: "总负债",
      TOTAL_EQUITY: "股东权益",
      TOTAL_PARENT_EQUITY: "归母权益",
      MONETARYFUNDS: "货币资金",
      INVENTORY: "存货",
      ACCOUNTS_RECE: "应收账款",
      GOODWILL: "商誉",
    },
  ],
  cashflow: [
    "现金流量表",
    {
      NETCASH_OPERATE: "经营现金流净额",
      NETCASH_INVEST: "投资现金流净额",
      NETCASH_FINANCE: "筹资现金流净额",
      CCE_ADD: "现金及等价物净增加额",
      END_CCE: "期末现金及等价物",
    },
  ],
} as const;
export type Kind = keyof typeof tabs;
export type Report = {
  notice: number | null;
  dataset: string;
  fields: Record<string, string | number | null>;
};
export type ResponseData = {
  periods: number[];
  records: Partial<Record<Kind, Report>>;
};
export function summary(report: Report | undefined) {
  const useOperating =
    report?.fields.TOTAL_OPERATE_INCOME == null &&
    report?.fields.OPERATE_INCOME != null;
  return [
    useOperating
      ? (["营业收入", "income", "OPERATE_INCOME"] as const)
      : (["营业总收入", "income", "TOTAL_OPERATE_INCOME"] as const),
    ["营收同比", "indicators", "TOTALOPERATEREVETZ"],
    ["归母净利润", "income", "PARENT_NETPROFIT"],
    ["归母净利润同比", "indicators", "PARENTNETPROFITTZ"],
    ["加权 ROE", "indicators", "ROEJQ"],
  ] as const;
}
export function periodName(n: number) {
  const labels: Record<number, string> = {
    331: "一季报",
    630: "半年报",
    930: "三季报",
    1231: "年报",
  };
  return labels[n % 10000]
    ? Math.floor(n / 10000) + " " + labels[n % 10000]
    : String(n);
}
export function display(report: Report | undefined, key: string, kind: Kind) {
  const value = report?.fields[key];
  if (value == null || value === "" || !Number.isFinite(Number(value)))
    return "—";
  const n = Number(value);
  if (kind === "indicators") return n.toFixed(2) + "%";
  const scale = Math.abs(n) >= 1e8 ? 1e8 : Math.abs(n) >= 1e4 ? 1e4 : 1;
  return (
    (n / scale).toLocaleString("zh-CN", { maximumFractionDigits: 2 }) +
    (scale === 1e8 ? "亿" : scale === 1e4 ? "万" : "") +
    " " +
    (report?.fields.CURRENCY || "币种未明")
  );
}

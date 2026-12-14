<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import { request } from "../api/processes";
const props = defineProps<{ symbol: string }>();
const tabs = {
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
type Kind = keyof typeof tabs;
type Report = {
  notice: number | null;
  dataset: string;
  fields: Record<string, string | number | null>;
};
type ResponseData = {
  periods: number[];
  records: Partial<Record<Kind, Report>>;
};
const tab = ref<Kind>("indicators"),
  data = ref<ResponseData>(),
  period = ref<number>(),
  loading = ref(false),
  error = ref(""),
  query = ref("");
const current = computed(() => data.value?.records[tab.value]);
const currency = computed(() => {
  const raw = current.value?.fields.CURRENCY;
  const code = typeof raw === "string" ? raw.trim() : "";
  if (!code) return "来源未注明";
  const names = new Map([
    ["CNY", "人民币"],
    ["USD", "美元"],
    ["HKD", "港元"],
  ]);
  return names.has(code) ? names.get(code) + " " + code : code;
});
const fields = computed(() =>
  Object.entries(current.value?.fields ?? {}).filter(([key]) =>
    key.includes(query.value.trim().toUpperCase()),
  ),
);
function date(n: number) {
  return String(n).replace(/(....)(..)(..)/, "$1-$2-$3");
}
function format(v: string | number | null | undefined) {
  if (v == null || v === "" || !Number.isFinite(Number(v))) return "—";
  const n = Number(v);
  if (tab.value === "indicators") return n.toFixed(2) + "%";
  const scale = Math.abs(n) >= 1e8 ? 1e8 : Math.abs(n) >= 1e4 ? 1e4 : 1;
  return (
    (n / scale).toLocaleString("zh-CN", { maximumFractionDigits: 2 }) +
    (scale === 1e8 ? " 亿" : scale === 1e4 ? " 万" : "")
  );
}
async function load(selected?: number) {
  loading.value = true;
  error.value = "";
  try {
    const result = await request<ResponseData>(
      "financial/reports/" +
        encodeURIComponent(props.symbol) +
        (selected ? "?period=" + selected : ""),
    );
    data.value = result;
    period.value = selected ?? result.periods[0];
  } catch {
    error.value = "财务报表读取失败，请重试";
  } finally {
    loading.value = false;
  }
}
onMounted(() => load());
</script>
<template>
  <section class="financial">
    <header>
      <h2>财务报表</h2>
      <small>东方财富 F10</small>
      <select
        v-if="data?.periods.length"
        v-model="period"
        aria-label="报告期"
        :disabled="loading"
        @change="load(period)"
      >
        <option v-for="p in data.periods" :key="p" :value="p">
          {{ date(p) }}
        </option>
      </select>
      <button :disabled="loading" @click="load()">刷新至最新</button>
    </header>
    <p v-if="loading">正在读取财务报表…</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!data?.periods.length">
      本地暂无该股财务报表。<a href="#/financial">前往财务回补</a>
    </p>
    <template v-else>
      <nav>
        <button
          v-for="(entry, key) in tabs"
          :key="key"
          :aria-pressed="tab === key"
          @click="
            tab = key;
            query = '';
          "
        >
          {{ entry[0] }}
        </button>
      </nav>
      <template v-if="current">
        <p>
          公告日 {{ current.notice ? date(current.notice) : "—" }} ·
          {{
            tab === "balance"
              ? "期末余额"
              : tab === "indicators"
                ? "百分比"
                : "年初至报告期末"
          }}
          · 报表币种：{{ currency }} · 未折算 · 缺失项显示为 —
        </p>
        <div class="metrics">
          <div v-for="(label, key) in tabs[tab][1]" :key="key">
            {{ label }}<strong>{{ format(current.fields[key]) }}</strong>
          </div>
        </div>
        <details>
          <summary>查看原始字段 · {{ current.dataset }}</summary>
          <input
            v-model="query"
            placeholder="搜索字段代码"
            aria-label="搜索字段代码"
          />
          <div class="fields">
            <div v-for="[k, v] in fields" :key="k">
              {{ k }}<b>{{ v ?? "—" }}</b>
            </div>
            <p v-if="!fields.length">无匹配字段</p>
          </div>
        </details>
      </template>
      <p v-else>该报告期暂无{{ tabs[tab][0] }}。</p>
    </template>
  </section>
</template>
<style scoped>
.financial {
  margin-top: 16px;
  padding: 20px;
  border: 1px solid #dfe8eb;
  background: white;
  border-radius: 14px;
  font-size: 13px;
  color: #607480;
  min-width: 0;
}
header,
nav {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
h2,
strong {
  color: #152d35;
  font-size: 17px;
  margin: 0;
}
small {
  margin-right: auto;
}
nav,
details {
  margin-top: 18px;
}
button,
select,
input {
  padding: 8px 10px;
  border-radius: 7px;
  border: 1px solid #dfe8eb;
  background: white;
  color: inherit;
  cursor: pointer;
}
button[aria-pressed="true"],
button:hover {
  color: white;
  background: #08775f;
}
.metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 160px), 1fr));
  gap: 18px;
  background: #f6faf9;
  border-radius: 10px;
  padding: 16px;
}
strong {
  display: block;
  margin-top: 6px;
  font-variant-numeric: tabular-nums;
}
summary,
a {
  cursor: pointer;
  color: #08775f;
}
input {
  margin: 12px 0;
  max-width: 100%;
}
.fields {
  max-height: 300px;
  overflow: auto;
}
.fields div {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  overflow-wrap: anywhere;
  padding: 8px 0;
  border-bottom: 1px solid #edf1f2;
}
</style>

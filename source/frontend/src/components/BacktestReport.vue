<script setup lang="ts">
import { ref, onMounted, onUnmounted, computed } from "vue";
import { api, pct, states } from "../api/backtests";
import PortfolioChart from "./PortfolioChart.vue";
const props = defineProps<{ id: string }>();
const emit = defineEmits<{ done: [] }>();
const run = ref<any>(),
  series = ref(),
  tab = ref(0),
  dates = ref<number[]>([]),
  day = ref(0),
  positions = ref<any[]>([]),
  orders = ref<any[]>([]),
  total = ref(0),
  page = ref(1),
  rejected = ref(false),
  symbol = ref(""),
  error = ref("");
const path = "/runs/" + props.id;
const s = computed(() => run.value?.summary);
const errorSummary = computed(() => {
  const detail = String(run.value?.error || "").split("\n").filter(Boolean).at(-1) || "回测中断";
  if (detail.includes("基准缺少交易日")) return `${detail}。请缩短回测区间或补齐该基准指数行情。`;
  if (detail.includes("history_days")) return `${detail}。请检查并扩大策略声明的历史窗口。`;
  if (detail.includes("未加载")) return `${detail}。请将依赖因子加入策略数据需求声明。`;
  return detail;
});
const reasons: Record<string, string> = {
  LIMIT_UP: "涨停买不进",
  LIMIT_DOWN: "跌停卖不出",
  SUSPENDED: "停牌",
  IS_ST: "ST 限制",
  NEW_LISTING: "次新股限制",
  CASH: "资金不足",
  NO_BAR: "行情缺失",
  OUTSIDE: "不在市",
  T_PLUS_1: "当日买入",
};
const actions: Record<string, string> = {
  BUY: "买入",
  SELL: "卖出",
  FORCED_DELIST: "退市强平",
  BUY_REJECTED: "买入拒单",
  SELL_REJECTED: "卖出拒单",
};
const cards = computed(() => [
  ["年化收益", pct(s.value.annual_return)],
  ["累计超额", pct(s.value.excess_return)],
  ["最大回撤", pct(s.value.max_drawdown)],
  [
    "夏普 / 卡玛",
    [s.value.sharpe, s.value.calmar]
      .map((v) => v?.toFixed(2) ?? "—")
      .join(" / "),
  ],
  ["年化换手", pct(s.value.annual_turnover)],
  ["摩擦成本拖累", pct(s.value.cost_drag_return)],
  [
    "拒单次数",
    Object.values<number>(s.value.rejected_counts).reduce((a, b) => a + b, 0),
  ],
]);
let timer = 0,
  alive = true,
  sequence = 0;
async function trades(n = 1) {
  const token = ++sequence;
  try {
    const r = await api(
      path +
        "/trades?only_rejected=" +
        rejected.value +
        "&symbol=" +
        encodeURIComponent(symbol.value) +
        "&page=" +
        n,
    );
    if (token === sequence) {
      orders.value = r.items;
      total.value = r.total;
      page.value = n;
    }
  } catch (e) {
    error.value = String(e);
  }
}
async function holdings() {
  try {
    const d = day.value;
    const result = await api(path + "/holdings?trade_date=" + d);
    if (d === day.value) positions.value = result;
  } catch (e) {
    error.value = String(e);
  }
}
async function poll() {
  try {
    run.value = await api(path);
    if (!alive) return;
    if (["queued", "running"].includes(run.value.state)) {
      timer = window.setTimeout(poll, 650);
      return;
    }
    emit("done");
    if (s.value) {
      series.value = await api(path + "/series");
      dates.value = await api(path + "/holdings");
      day.value = dates.value[0];
      await Promise.all([holdings(), trades()]);
    }
  } catch (e) {
    error.value = String(e);
  }
}
async function cancel() {
  try {
    await api(path + "/cancel", {});
  } catch (e) {
    error.value = String(e);
  }
}
onMounted(poll);
onUnmounted(() => {
  alive = false;
  clearTimeout(timer);
});
</script>
<template>
  <section>
    <p role="alert" v-if="error">{{ error }}</p>
    <template v-if="run">
      <div class="row">
        <h2>{{ run.strategy_name }} · {{ states[run.state] }}</h2>
        <small>{{ new Date(run.started_at).toLocaleString() }}</small>
      </div>
      <p class="notice" v-for="w in run.warnings">{{ w }}</p>
      <div v-if="run.error" class="failure" role="alert">
        <b>回测未完成</b>
        <p>{{ errorSummary }}</p>
        <details><summary>完整技术日志</summary><pre>{{ run.error }}</pre></details>
      </div>
      <div v-else-if="!s" class="row">
        <progress :value="run.step || 0" max="3" />{{
          run.events?.at(-1)?.message
        }}<button @click="cancel">取消</button>
      </div>
      <template v-if="s">
        <div class="cards">
          <div v-for="[name, v] in cards">
            {{ name }}<b>{{ v }}</b>
          </div>
        </div>
        <PortfolioChart v-if="series" :series="series" />
        <div class="row">
          <button
            v-for="(title, i) in [
              '分年绩效',
              '逐期持仓',
              '调仓与拒单明细',
              '参数与日志',
            ]"
            :class="{ active: tab === i }"
            @click="tab = i"
          >
            {{ title }}
          </button>
        </div>
        <div class="scroll" v-if="tab === 0">
          <table>
            <thead>
              <tr>
                <th
                  v-for="k in [
                    '年份',
                    '组合收益',
                    '基准收益',
                    '超额',
                    '最大回撤',
                    '夏普',
                    '换手',
                  ]"
                >
                  {{ k }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in run.yearly">
                <td>{{ r.year }}</td>
                <td
                  v-for="k in [
                    'total_return',
                    'benchmark_return',
                    'excess_return',
                    'max_drawdown',
                  ]"
                >
                  {{ pct(r[k]) }}
                </td>
                <td>{{ r.sharpe?.toFixed(2) ?? "—" }}</td>
                <td>{{ pct(r.turnover) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <template v-if="tab === 1">
          <select v-model="day" @change="holdings" aria-label="持仓日期">
            <option v-for="d in dates" :value="d">{{ d }}</option>
          </select>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th
                    v-for="k in [
                      '证券',
                      '权重',
                      '市值（元）',
                      '收益',
                      '行业',
                      '状态',
                    ]"
                  >
                    {{ k }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="p in positions">
                  <td>{{ p.name }} {{ p.symbol }}</td>
                  <td>{{ pct(p.weight) }}</td>
                  <td>{{ p.value.toFixed(2) }}</td>
                  <td>{{ pct(p.return_pct) }}</td>
                  <td>{{ p.industry || "—" }}</td>
                  <td>{{ p.suspended ? "停牌" : "正常" }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="!positions.length">当日空仓</p>
        </template>
        <template v-if="tab === 2">
          <div class="row">
            <label
              ><input
                type="checkbox"
                v-model="rejected"
                @change="trades()"
              />仅看拒单</label
            ><input
              placeholder="搜索股票代码"
              v-model="symbol"
              @input="trades()"
            /><small>共 {{ total }} 条</small
            ><button :disabled="page === 1" @click="trades(page - 1)">
              上一页</button
            ><button :disabled="page * 100 >= total" @click="trades(page + 1)">
              下一页
            </button>
          </div>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  <th
                    v-for="k in [
                      '成交日',
                      '信号日',
                      '股票',
                      '动作',
                      '原因',
                      '价格',
                      '股数',
                      '成交额',
                      '佣金',
                      '印花税',
                    ]"
                  >
                    {{ k }}
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="t in orders">
                  <td>{{ t.trade_date }}</td>
                  <td>{{ t.signal_date }}</td>
                  <td>{{ t.symbol }}</td>
                  <td>{{ actions[t.action] }}</td>
                  <td>{{ reasons[t.reason] || t.reason }}</td>
                  <td
                    v-for="k in [
                      'price',
                      'shares',
                      'amount',
                      'commission',
                      'stamp_duty',
                    ]"
                  >
                    {{ t[k]?.toFixed(2) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </template>
      <template v-if="tab === 3 || !s">
        <details :open="!!s">
          <summary>{{ s ? "运行日志" : "运行阶段与技术日志" }}</summary>
          <pre>{{ run.events?.map((e: any) => e.message).join("\n") }}
{{ run.logs?.join("\n") }}</pre>
        </details>
        <details>
          <summary>完整参数与源码快照</summary>
          <pre>{{ JSON.stringify(run.params_snapshot, null, 2) }}</pre>
        </details></template
      >
    </template>
  </section>
</template>
<style scoped>
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(116px, 1fr));
  gap: 8px;
  margin: 14px 0;
}
.cards div {
  background: #f4f8f7;
  color: #627978;
  padding: 12px;
  font-size: 12px;
  border-radius: 9px;
}
.cards b {
  display: block;
  color: #163e36;
  font-size: 16px;
}
pre {
  max-height: 340px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 12px;
}
.scroll {
  max-height: 440px;
}
</style>

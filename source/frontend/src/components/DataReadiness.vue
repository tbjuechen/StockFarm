<script setup lang="ts">
import { computed } from "vue";
import { count, type Capabilities } from "../api/processes";

const props = defineProps<{
  capabilities: Capabilities | null;
  online: boolean;
  busy: boolean;
  marketBusy: boolean;
  pipelineBusy: boolean;
  readyDaily: boolean;
  dailyBlocked: boolean;
}>();
const emit = defineEmits<{
  metadata: [];
  daily: [];
  update: [];
  optional: [];
}>();
const data = computed(() => props.capabilities);
const coverage = computed(() => data.value?.stock_coverage);
const aligned = computed(
  () =>
    data.value?.benchmarks.details.filter((row) => row.coverage_through)
      .length ?? 0,
);
const industry = computed(() =>
  data.value?.historical_industries.details.find(
    (row) => row.scheme === "sw2021",
  ),
);
const unavailable = computed(() => !props.online || props.busy);
function day(n?: number | null) {
  return n ? String(n).replace(/^(....)(..)(..)$/, "$1-$2-$3") : "—";
}
const metrics = computed(() => {
  const c = data.value;
  if (!c) return [];
  const d = c.stock_coverage;
  const sw = industry.value;
  const indices = Object.values(c.historical_index_members.indices);
  const latest = c.csi_watchlists;
  return [
    {
      title: "基础元数据",
      value: c.metadata.stocks
        ? count(c.metadata.stocks) + " 只股票"
        : "未同步",
      note:
        "日历 " +
        day(c.metadata.calendar_end) +
        " · 状态 " +
        day(c.metadata.status_date),
      ready: c.metadata.ready && c.metadata.status_date,
    },
    {
      title: "个股日 K",
      value: d.last
        ? day(d.last)
        : c.daily_latest_bar
          ? "仅部分行情"
          : "未导入",
      note: d.last
        ? day(d.first) +
          " 起 · " +
          count(d.days) +
          " 日" +
          (d.missing ? " · 缺 " + d.missing + " 日" : "")
        : c.daily_latest_bar
          ? "量价至 " + day(c.daily_latest_bar)
          : "等待日线与状态核对",
      ready: d.last && !d.missing,
    },
    {
      title: "宽基对齐",
      value: aligned.value + " / " + c.benchmarks.total + " 只",
      note: d.last ? "核对截止日 " + day(d.last) : "按个股日 K 区间核对",
      ready: aligned.value === c.benchmarks.total,
    },
    {
      title: "指数成分",
      value: indices.length
        ? "区间至 " + day(Math.max(...indices.map((i) => i.last_date)))
        : "未导入",
      note:
        "中证快照 " +
        latest.synced +
        "/" +
        latest.total +
        " · " +
        day(latest.last_day),
      ready: indices.length,
    },
    {
      title: "申万行业",
      value: sw?.pit_ready
        ? "有历史区间"
        : sw?.snapshot_stocks
          ? "仅最新快照"
          : "未同步",
      note: sw?.pit_ready
        ? "PIT " +
          count(sw.pit_stocks) +
          " 只 · " +
          day(sw.pit_first_date) +
          " 起"
        : sw
          ? "非 PIT · " + day(sw.snapshot_date)
          : "申万 2021",
      ready: sw?.pit_ready,
    },
    {
      title: "股本与市值",
      value: c.qlib.ready
        ? day(c.qlib.last_date)
        : d.turnover_stocks
          ? "可估算流通市值"
          : "未导入",
      note: c.qlib.ready
        ? "Qlib · " + count(c.qlib.stocks) + " 只"
        : d.last
          ? "当日量与换手率齐全 " + count(d.turnover_stocks) + " 只"
          : "Qlib 历史股本与估值",
      ready: c.qlib.ready || d.turnover_stocks,
    },
    {
      title: "财务报表",
      value: c.financial_pit.report_count
        ? day(c.financial_pit.latest_report_date)
        : "未同步",
      note: "东方财富 F10 · " + count(c.financial_pit.report_count) + " 条",
      ready: c.financial_pit.report_count,
    },
  ];
});
</script>
<template>
  <section class="setup" aria-label="数据就绪总览">
    <header>
      <h2>数据就绪总览</h2>
      <span v-if="!data">正在读取本地覆盖情况…</span
      ><span v-else-if="coverage?.missing" class="warn"
        >日 K 存在缺口，最早缺少 {{ day(coverage.first_missing) }}</span
      ><span v-else-if="coverage?.last && aligned < 7" class="warn"
        >宽基尚未全部对齐，可运行每日增量</span
      >
    </header>
    <div class="metrics">
      <div v-for="m in metrics" :key="m.title">
        <span :class="{ ok: m.ready }">{{ m.title }}</span><b>{{ m.value }}</b
        ><small>{{ m.note }}</small>
      </div>
    </div>
    <details v-if="data">
      <summary>查看 7 只宽基的覆盖明细</summary>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>宽基</th>
              <th>首日</th>
              <th>最新日</th>
              <th>区间缺失</th>
              <th>已对齐至</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in data.benchmarks.details" :key="row.symbol">
              <td>{{ row.name }} · {{ row.symbol }}</td>
              <td>{{ day(row.first_date) }}</td>
              <td>{{ day(row.last_date) }}</td>
              <td>{{ coverage?.last ? row.coverage_missing + " 日" : "—" }}</td>
              <td>{{ day(row.coverage_through) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <small
        >按个股已核对的首末日期与各指数发布区间的交集检查。单个基准缺日不会阻断个股入库。</small
      >
    </details>
  </section>
  <div class="steps">
    <section>
      <h3><i>1</i>基础元数据</h3>
      <p>
        同步交易日历、证券资料与最新状态，建档 7
        只宽基。已有完整离线包可直接进入第二步。
      </p>
      <div>
        <button
          :class="{ primary: !readyDaily }"
          :disabled="unavailable || marketBusy"
          @click="emit('metadata')"
        >
          补元数据
        </button>
      </div>
    </section>
    <section>
      <h3><i>2</i>日 K 与宽基</h3>
      <p>
        首次推荐导入 .sfk
        离线包，也可在线回补。日常增量按需刷新元数据，并补齐宽基缺口。
      </p>
      <div>
        <button
          :class="{ primary: !coverage?.last }"
          :disabled="unavailable || dailyBlocked"
          @click="emit('daily')"
        >
          补日 K</button
        ><button
          :class="{ primary: coverage?.last }"
          :disabled="unavailable || pipelineBusy || !readyDaily"
          @click="emit('update')"
        >
          每日增量
        </button>
      </div>
    </section>
    <section>
      <h3><i>3</i>可选扩展</h3>
      <p>
        按需补充指数成分、行业、历史股本与估值、财务报表。基础看盘无需全部同步。
      </p>
      <div>
        <button :disabled="unavailable" @click="emit('optional')">
          管理扩展数据
        </button>
      </div>
    </section>
  </div>
</template>
<style scoped>
.setup {
  padding: 17px 20px;
  margin-bottom: 12px;
}
header,
h3,
.steps section > div {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
h2,
h3 {
  font-size: 16px;
  margin: 0;
}
header span,
.warn,
small,
p,
summary {
  font-size: 12px;
  color: #6b7e85;
}
.warn {
  color: #a6641c;
}
.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px 20px;
  margin: 14px 0;
}
.metrics > div:first-child {
  grid-column: span 2;
}
.metrics span {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #536b74;
  font-size: 12px;
}
.metrics span:before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #cad5d9;
}
.metrics .ok:before {
  background: #16a17c;
}
b,
small {
  display: block;
  margin: 0;
  overflow-wrap: anywhere;
}
b {
  font-size: 16px;
  margin: 2px 0;
}
details {
  border-top: 1px solid #edf1f2;
  padding-top: 9px;
}
summary {
  color: #08775f;
  cursor: pointer;
}
table {
  min-width: 540px;
  margin: 10px 0;
}
td,
th {
  padding: 7px;
  font-size: 12px;
}
.steps {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 12px;
}
.steps section {
  display: flex;
  flex-direction: column;
  padding: 16px 18px;
}
.steps section > div {
  margin-top: auto;
}
i {
  font-weight: 600;
  font-size: 12px;
  line-height: 23px;
  font-style: normal;
  color: #08775f;
  background: #e1f4ed;
  border-radius: 7px;
  width: 25px;
  text-align: center;
}
p {
  margin: 8px 0 14px;
  font-size: 13px;
}
button {
  border: 1px solid #bddbd3;
  border-radius: 8px;
  padding: 7px 13px;
  font-size: 13px;
}
button.primary {
  border-color: #08775f;
}
@media (max-width: 1000px) {
  .metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .steps {
    grid-template-columns: 1fr;
  }
  .steps section {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 4px 10px;
  }
  .steps section > div {
    grid-column: 2;
    grid-row: 1/3;
    align-self: center;
    margin: 0;
  }
  .steps p {
    margin: 0;
  }
}
@media (max-width: 600px) {
  .steps section {
    display: flex;
  }
  .steps p {
    margin: 4px 0 8px;
  }
  .metrics {
    gap: 12px;
  }
  .setup {
    padding: 14px;
  }
  b {
    font-size: 14px;
  }
}
</style>

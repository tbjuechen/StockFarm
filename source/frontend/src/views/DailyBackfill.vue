<script setup lang="ts">
import { ref, reactive, onMounted, watch } from "vue";
import { request, count } from "../api/processes";
interface Plan {
  trading_days: number;
  completed: number;
  pending: number;
  bars: number;
  suspended: number;
}
const form = reactive({ start: "", end: "", mode: "incremental", qps: 2 });
const first = ref(""),
  last = ref(""),
  info = ref<Plan>(),
  error = ref(""),
  busy = ref(false);
const key = "stockfarm.daily.range";
function dateText(n: number) {
  return String(n).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
}
let seq = 0;
async function preview() {
  const id = ++seq;
  info.value = undefined;
  error.value = "";
  if (!form.start || !form.end || !(form.qps > 0)) return;
  try {
    const result = await request<Plan>("daily/plan", "POST", form);
    if (id === seq) info.value = result;
  } catch (e) {
    if (id === seq) error.value = (e as Error).message;
  }
}
function range(days: number) {
  const d = new Date(last.value);
  d.setUTCDate(d.getUTCDate() - days + 1);
  const start = d.toISOString().slice(0, 10);
  form.start = days && start > first.value ? start : first.value;
  form.end = last.value;
}
onMounted(async () => {
  try {
    const bounds = await request<{ first: number | null; last: number | null }>(
      "daily/bounds",
    );
    if (!bounds.first || !bounds.last) {
      error.value = "请先在进程管理同步交易日历和证券资料";
      return;
    }
    first.value = dateText(bounds.first);
    last.value = dateText(bounds.last);
    range(30);
    const saved = localStorage.getItem(key)?.split(",");
    if (saved && saved[0] >= first.value && saved[1] <= last.value) {
      form.start = saved[0];
      form.end = saved[1];
      form.qps = Number(saved[2]) || 2;
    }
  } catch (e) {
    error.value = (e as Error).message;
  }
});
watch(form, preview);
async function submit() {
  if (!info.value?.pending || busy.value) return;
  if (form.mode === "full" && !confirm("重新下载所选区间，按日覆盖已有数据？"))
    return;
  busy.value = true;
  try {
    await request("daily/backfill", "POST", form);
    localStorage.setItem(key, [form.start, form.end, form.qps].join(","));
    location.hash = "#/processes";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <div>
        <h1>日 K 回补</h1>
        沪深 A 股 · BaoStock · 不复权
      </div>
      <a href="#/coverage">查看覆盖日历 →</a>
    </div>
    <section>
      <nav>
        <button
          v-for="(name, mode) in { incremental: '增量回补', full: '全量回补' }"
          :key="mode"
          :class="{ chosen: form.mode === mode }"
          @click="form.mode = mode"
        >
          {{ name }}
        </button>
      </nav>
      <form @submit.prevent="submit">
        <div class="quick">
          <b>回补区间</b
          ><button
            v-for="(label, n) in {
              30: '近 30 天',
              365: '近一年',
              0: '全部历史',
            }"
            :key="n"
            :disabled="!last"
            type="button"
            @click="range(Number(n))"
          >
            {{ label }}
          </button>
        </div>
        <div class="fields">
          <label
            >开始日期<input
              v-model="form.start"
              type="date"
              required
              :min="first"
              :max="last"
          /></label>
          <label
            >结束日期<input
              v-model="form.end"
              type="date"
              required
              :min="form.start"
              :max="last"
          /></label>
          <label
            >请求频率上限（QPS）<input
              v-model.number="form.qps"
              type="number"
              step="any"
              required
          /></label>
        </div>
        <p>
          从最近的交易日向前下载，每次请求一个交易日的全市场数据。单连接串行请求，实际速度受响应时间影响。
        </p>
        <div class="stats" v-if="info">
          <div
            v-for="(v, k) in {
              交易日: info.trading_days,
              已提交: info.completed,
              本次下载: info.pending,
              '已存日 K': info.bars,
              停牌记录: info.suspended,
            }"
            :key="k"
          >
            {{ k }}<strong>{{ count(v) }}</strong>
          </div>
        </div>
        <p v-if="error" role="alert">{{ error }}</p>
        <footer>
          <div>
            {{
              form.mode === "full"
                ? "逐日重新下载并覆盖，未通过校验的日期保留原数据。"
                : "跳过已提交的交易日。中断后重新发起增量回补即可续传。"
            }}
          </div>
          <button class="primary" :disabled="busy || !info?.pending">
            {{
              busy ? "启动中…" : info?.pending === 0 ? "无需回补" : "开始回补"
            }}
          </button>
        </footer>
      </form>
    </section>
    <p>
      保存开盘价、最高价、最低价、收盘价、昨收、成交量、成交额和换手率。停牌日仅记录交易状态。<a
        href="#/processes"
        >进程管理</a
      >可查看日志或取消任务。
    </p>
  </main>
</template>
<style scoped>
a {
  color: #08775f;
  text-decoration: none;
}
form {
  padding: 24px;
}
.quick,
.fields,
footer,
.stats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 16px;
}
.fields {
  margin: 20px 0;
}
label,
.stats > div {
  flex: 1 1 120px;
  min-width: 0;
  color: #627681;
  font-size: 13px;
}
label {
  flex-basis: 170px;
}
input {
  width: 100%;
  display: block;
  margin-top: 6px;
  border: 1px solid #d7e2e5;
  border-radius: 7px;
  background: white;
  color: #152d35;
  padding: 10px;
  font: inherit;
}
.stats {
  background: #f3f9f7;
  border-radius: 10px;
  padding: 20px;
  margin: 24px 0;
}
strong {
  font-size: 24px;
  margin-top: 5px;
}
p,
footer {
  font-size: 13px;
  color: #627681;
}
footer {
  justify-content: space-between;
}
p[role="alert"] {
  color: #bd423b;
}
</style>

<script setup lang="ts">
import { computed, ref, reactive, onMounted, watch } from "vue";
import { request, count } from "../api/processes";
const props = defineProps<{ busySources: string[] }>();
const unavailable = computed(() => props.busySources.includes(form.source));
const emit = defineEmits<{ close: []; started: [] }>();
const dialog = ref<HTMLDialogElement>();
interface Plan {
  trading_days: number;
  completed: number;
  pending: number;
  bars: number;
  suspended: number;
}
const form = reactive({
  source: "tdx",
  start: "",
  end: "",
  mode: "incremental",
  workers: 1,
  strategy: "day",
});
const qlib = computed(() => form.source === "qlib");
const archive = computed(() => form.source !== "baostock");
function payload() {
  const { source, start, end, mode } = form;
  return archive.value ? { source, start, end, mode } : form;
}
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
  if (
    !form.start ||
    !form.end ||
    (!archive.value && !(Number.isInteger(form.workers) && form.workers > 0))
  )
    return;
  try {
    const result = await request<Plan>("daily/plan", "POST", payload());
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
  dialog.value?.showModal();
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
    range(0);
    const saved = localStorage.getItem(key)?.split(",");
    if (saved?.[4] === "baostock" || saved?.[4] === "qlib")
      form.source = saved[4];
    if (unavailable.value)
      form.source =
        ["tdx", "qlib", "baostock"].find(
          (s) => !props.busySources.includes(s),
        ) ?? form.source;
    if (
      saved &&
      saved.length >= 5 &&
      saved[0] >= first.value &&
      saved[1] <= last.value
    ) {
      form.start = saved[0];
      form.end = saved[1];
      form.workers = Number(saved[2]) || 1;
      form.strategy = saved[3] === "stock" ? "stock" : "day";
    }
  } catch (e) {
    error.value = (e as Error).message;
  }
});
watch(form, preview);
async function submit() {
  if (!info.value?.pending || busy.value || unavailable.value) return;
  if (
    form.mode === "full" &&
    !confirm(
      qlib.value
        ? "重新校验配套全量包并替换区间内匹配的 Qlib 数据？"
        : archive.value
          ? "更新所选区间内的通达信量价数据？已有 BaoStock 数据将保留。"
          : "重新下载所选区间并覆盖已有数据？",
    )
  )
    return;
  busy.value = true;
  try {
    await request("daily/backfill", "POST", payload());
    localStorage.setItem(
      key,
      [form.start, form.end, form.workers, form.strategy, form.source].join(
        ",",
      ),
    );
    emit("started");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <dialog
    ref="dialog"
    aria-labelledby="daily-title"
    @close="emit('close')"
    @click.self="!busy && dialog?.close()"
    @cancel="busy && $event.preventDefault()"
  >
    <div>
      <header>
        <div>
          <h2 id="daily-title">日 K 回补</h2>
          沪深 A 股 · 不复权日线
        </div>
        <button
          type="button"
          aria-label="关闭"
          :disabled="busy"
          @click="dialog?.close()"
        >
          ×
        </button>
      </header>
      <div class="strategies sources" role="group" aria-label="数据源">
        <button
          type="button"
          :disabled="busy || busySources.includes('tdx')"
          :aria-pressed="!qlib && archive"
          @click="form.source = 'tdx'"
        >
          通达信整包 <span>首次推荐</span>
          <small>{{
            busySources.includes("tdx")
              ? "任务占用中"
              : "一次下载全市场 · 仅量价"
          }}</small>
        </button>
        <button
          type="button"
          :disabled="busy || busySources.includes('baostock')"
          :aria-pressed="!archive"
          @click="form.source = 'baostock'"
        >
          BaoStock
          <small>{{
            busySources.includes("baostock")
              ? "任务占用中"
              : "按日或按股 · 含复权因子和估值"
          }}</small>
        </button>
        <button
          type="button"
          :disabled="busy || busySources.includes('qlib')"
          :aria-pressed="qlib"
          @click="form.source = 'qlib'"
        >
          Qlib 配套包<small>{{
            busySources.includes("qlib")
              ? "任务占用中"
              : "复权参考 · 估值与市值"
          }}</small>
        </button>
      </div>
      <p v-if="busySources.length">
        不同来源可并行下载，写入按批次排队。已占用的来源将在任务结束后开放。
      </p>
      <nav>
        <button
          v-for="(name, mode) in { incremental: '增量回补', full: '全量回补' }"
          :key="mode"
          :disabled="busy"
          :class="{ chosen: form.mode === mode }"
          @click="form.mode = mode"
        >
          {{ name }}
        </button>
      </nav>
      <form @submit.prevent="submit">
        <div v-if="!archive" class="strategies">
          <button
            type="button"
            v-for="(label, k) in { day: '按交易日', stock: '按股票' }"
            :key="k"
            :aria-pressed="form.strategy === k"
            :disabled="busy"
            @click="form.strategy = k"
          >
            {{ label }}
            <small>{{
              k === "day" ? "每次下载一天的全市场行情" : "每只股票一个下载任务"
            }}</small>
          </button>
        </div>
        <div class="quick">
          <b>回补区间</b
          ><button
            v-for="(label, n) in {
              30: '近 30 天',
              365: '近一年',
              0: '全部历史',
            }"
            :key="n"
            :disabled="busy || !last"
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
              :disabled="busy"
              required
              :min="first"
              :max="last"
          /></label>
          <label
            >结束日期<input
              v-model="form.end"
              type="date"
              :disabled="busy"
              required
              :min="form.start"
              :max="last"
          /></label>
          <label v-if="!archive"
            >下载 Worker 数<input
              v-model.number="form.workers"
              type="number"
              step="1"
              min="1"
              :disabled="busy"
              required
          /></label>
        </div>
        <p v-if="qlib">
          配套包只补因子和指标，保留现有日
          K。首次或增量不匹配时需下载全量包。日期仅限制导入范围，各指标起始日期不同。
        </p>
        <p v-else-if="archive">
          下载通达信完整 ZIP，日期仅限制导入范围。每 10 只股票提交一次，保留已有
          BaoStock 数据。可用 Qlib 补充因子和估值，停牌状态需用 BaoStock 核对。
        </p>
        <p v-else>
          {{
            form.strategy === "stock"
              ? "每 10 只股票提交一次，最后不足 10 只也会提交。下载完成后核对交易日覆盖。"
              : "优先下载近期交易日，每天独立校验并提交。"
          }}
          每个 Worker 使用独立连接。<span
            v-if="form.workers > 1"
            class="warning"
            >仅在数据源授权并发连接时使用多个 Worker。</span
          >
        </p>
        <div class="stats" v-if="info && !archive">
          <div
            v-for="(v, k) in {
              交易日: info.trading_days,
              已提交: info.completed,
              回补天数: info.pending,
              '已存日 K': info.bars,
              停牌记录: info.suspended,
            }"
            :key="k"
          >
            {{ k }}<strong>{{ count(v) }}</strong>
          </div>
        </div>
        <p class="summary" v-if="qlib && info">
          区间共 {{ count(info.trading_days) }} 个交易日 · 按股票独立记录进度
        </p>
        <p class="summary" v-else-if="archive && info">
          区间共 {{ count(info.trading_days) }} 个交易日 · 跳过已完整回补的
          {{ count(info.completed) }} 天 · 扫描 {{ count(info.pending) }} 天
        </p>
        <p
          v-if="
            !archive && !(Number.isInteger(form.workers) && form.workers > 0)
          "
          role="alert"
        >
          Worker 数必须为正整数
        </p>
        <p v-if="error" role="alert">{{ error }}</p>
        <footer>
          <div>
            {{
              qlib
                ? "每 10 只股票提交一次，不改变全市场检查点。"
                : archive
                  ? form.mode === "full"
                    ? "只更新通达信记录，保留其他来源。"
                    : "仅插入缺失的量价记录，可重复导入。"
                  : form.mode === "full"
                    ? "逐日重新下载并覆盖，未通过校验的日期保留原数据。"
                    : "跳过已提交的交易日。中断后重新发起增量回补即可续传。"
            }}
          </div>
          <button
            class="primary"
            :disabled="busy || unavailable || !info?.pending"
          >
            {{
              busy
                ? "启动中…"
                : info?.pending === 0
                  ? "无需回补"
                  : qlib
                    ? "开始导入"
                    : archive
                      ? "开始整包回补"
                      : "开始回补"
            }}
          </button>
        </footer>
      </form>
    </div>
  </dialog>
</template>
<style scoped>
.strategies.sources {
  grid-template-columns: repeat(auto-fit, minmax(min(145px, 100%), 1fr));
  margin: 20px 24px 0;
}
.sources span {
  font-size: 11px;
  color: #08775f;
  background: #dcf3ea;
  border-radius: 4px;
  padding: 2px 5px;
}
.summary {
  background: #f3f9f7;
  padding: 12px;
  border-radius: 8px;
}
.strategies {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 20px;
}
.strategies button {
  text-align: left;
  padding: 12px 14px;
  border: 1px solid #dce4e7;
  border-radius: 10px;
  color: #37515b;
}
.strategies button[aria-pressed="true"] {
  background: #f0faf6;
  color: #08775f;
  border-color: #3aaa91;
}
.strategies small {
  display: block;
  font-weight: 400;
  margin-top: 3px;
}
.warning {
  color: #ac590a;
}

dialog {
  width: min(740px, 94vw);
  padding: 0;
  border: 0;
  border-radius: 15px;
  color: #152d35;
  box-shadow: 0 20px 80px #0e263447;
}
dialog::backdrop {
  background: #0d202b73;
  backdrop-filter: blur(2px);
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 20px 24px 0;
  color: #637583;
  font-size: 13px;
}
h2 {
  font-size: 19px;
  margin: 0;
  color: #152d35;
}
header button {
  font-size: 24px;
  color: inherit;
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
  flex: 1 1 95px;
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
  font-size: clamp(17px, 2vw, 21px);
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

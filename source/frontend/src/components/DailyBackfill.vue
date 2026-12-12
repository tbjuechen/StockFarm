<script setup lang="ts">
import { ref, reactive, onMounted, watch } from "vue";
import { request, count } from "../api/processes";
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
  start: "",
  end: "",
  mode: "incremental",
  workers: 1,
  strategy: "day",
});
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
    !(Number.isInteger(form.workers) && form.workers > 0)
  )
    return;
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
    if (saved && saved[0] >= first.value && saved[1] <= last.value) {
      form.start = saved[0];
      form.end = saved[1];
      if (saved.length === 4) {
        form.workers = Number(saved[2]) || 1;
        form.strategy = saved[3] === "stock" ? "stock" : "day";
      }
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
    localStorage.setItem(
      key,
      [form.start, form.end, form.workers, form.strategy].join(","),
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
          沪深 A 股 · BaoStock · 不复权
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
        <div class="strategies">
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
              k === "day"
                ? "每次下载一天的全市场行情"
                : "每只股票一个下载任务"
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
          <label
            >下载 Worker 数<input
              v-model.number="form.workers"
              type="number"
              step="1"
              min="1"
              :disabled="busy"
              required
          /></label>
        </div>
        <p>
          {{
            form.strategy === "stock"
              ? "每只股票一次查询所选区间，结果立即暂存到磁盘，下载完成后逐日校验入库。"
              : "优先下载近期交易日，每天独立校验并提交。"
          }}
          每个 Worker 使用独立连接。<span
            v-if="form.workers > 1"
            class="warning"
            >仅在数据源授权并发连接时使用多个 Worker。</span
          >
        </p>
        <div class="stats" v-if="info">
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
        <p
          v-if="!(Number.isInteger(form.workers) && form.workers > 0)"
          role="alert"
        >
          Worker 数必须为正整数
        </p>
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
    </div>
  </dialog>
</template>
<style scoped>
.strategies {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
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

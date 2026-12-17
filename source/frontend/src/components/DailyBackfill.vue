<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { bytes, count, importDaily, request } from "../api/processes";

const props = defineProps<{
  busySources: string[];
  readyDaily: boolean;
  marketBusy: boolean;
}>();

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
  source: "sfk" as "sfk" | "baostock" | "tdx",
  start: "",
  end: "",
  mode: "incremental" as "incremental" | "full",
  workers: 1,
  strategy: "day" as "day" | "stock",
});

// SFK offline upload state
const file = ref<File>();
const replace = ref(false);
const percent = ref(0);
const uploading = ref(false);
let controller: AbortController | undefined;

const first = ref("");
const last = ref("");
const info = ref<Plan>();
const error = ref("");
const busy = ref(false);
const key = "stockfarm.daily.range.v2";

const isSfk = computed(() => form.source === "sfk");
const isTdx = computed(() => form.source === "tdx");
const unavailable = computed(() =>
  isSfk.value
    ? props.marketBusy
    : !props.readyDaily || props.busySources.includes(form.source),
);

function dateText(n: number) {
  return String(n).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
}

function payload() {
  const { source, start, end, mode } = form;
  return isTdx.value ? { source, start, end, mode } : form;
}

let seq = 0;
async function preview() {
  const id = ++seq;
  info.value = undefined;
  error.value = "";
  if (isSfk.value || !props.readyDaily) return;
  if (
    !form.start ||
    !form.end ||
    (!isTdx.value &&
      !(
        Number.isInteger(form.workers) &&
        form.workers > 0 &&
        form.workers <= 8
      ))
  )
    return;
  try {
    const result = await request<Plan>("daily/plan", "POST", payload());
    if (id === seq) info.value = result;
  } catch (e) {
    if (id === seq) error.value = (e as Error).message;
  }
}

function range(years: number) {
  if (!last.value || !first.value) return;
  const d = new Date(last.value);
  if (years) {
    const month = d.getUTCMonth();
    d.setUTCFullYear(d.getUTCFullYear() - years);
    if (d.getUTCMonth() === month) d.setUTCDate(d.getUTCDate() + 1);
  }
  const start = d.toISOString().slice(0, 10);
  form.start = years && start > first.value ? start : first.value;
  form.end = last.value;
}

function selectSfk(event: Event) {
  const input = event.target as HTMLInputElement;
  const selected = input.files?.[0];
  input.value = "";
  replace.value = false;
  file.value = undefined;
  error.value = "";
  if (!selected) return;
  if (!selected.name.toLowerCase().endsWith(".sfk") || !selected.size) {
    error.value = "请选择非空的 .sfk 文件";
    return;
  }
  file.value = selected;
}

onMounted(async () => {
  dialog.value?.showModal();
  if (props.marketBusy && !props.busySources.includes("baostock"))
    form.source = "baostock";
  if (!props.readyDaily) {
    form.source = "sfk";
    return;
  }
  try {
    const bounds = await request<{ first: number | null; last: number | null }>(
      "daily/bounds",
    );
    if (!bounds.first || !bounds.last) {
      form.source = "sfk";
      return;
    }
    first.value = dateText(bounds.first);
    last.value = dateText(bounds.last);
    // Default to 3 years for online BaoStock so first-time users avoid accidental 35-year crawls.
    range(3);
    const saved = localStorage.getItem(key)?.split(",");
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

onUnmounted(() => controller?.abort());

watch(form, preview);

async function submitSfk() {
  if (!file.value || uploading.value || props.marketBusy) return;
  if (
    replace.value &&
    !confirm(
      "将用所选文件替换全部日线、停牌、复权因子和 Qlib 数据，文件中没有的本地行情也会删除。确认覆盖？",
    )
  )
    return;
  controller = new AbortController();
  uploading.value = true;
  percent.value = 0;
  error.value = "";
  try {
    await importDaily(
      file.value,
      replace.value,
      controller.signal,
      (n) => (percent.value = n),
    );
    emit("started");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "上传失败";
  } finally {
    uploading.value = false;
    controller = undefined;
  }
}

async function submitOnline() {
  if (!info.value?.pending || busy.value || unavailable.value) return;
  if (
    form.mode === "full" &&
    !confirm(
      isTdx.value
        ? "更新所选区间内的通达信量价数据？已有 BaoStock 数据将保留。"
        : "重新下载所选区间并覆盖已有数据？",
    )
  )
    return;
  busy.value = true;
  error.value = "";
  try {
    await request("daily/backfill", "POST", payload());
    try {
      localStorage.setItem(
        key,
        [form.start, form.end, form.workers, form.strategy, form.source].join(
          ",",
        ),
      );
    } catch {
      // Browser storage unavailable; submitted task remains valid.
    }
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
    @click.self="!busy && !uploading && dialog?.close()"
    @cancel="(busy || uploading) && $event.preventDefault()"
  >
    <div>
      <header>
        <div>
          <h2 id="daily-title">补日 K</h2>
          沪深 A 股 · 首次建库或补齐历史区间
        </div>
        <button
          type="button"
          aria-label="关闭"
          :disabled="busy || uploading"
          @click="dialog?.close()"
        >
          ×
        </button>
      </header>

      <div class="strategies sources" role="group" aria-label="日 K 来源">
        <button
          type="button"
          :disabled="busy || uploading || marketBusy"
          :aria-pressed="isSfk"
          @click="
            form.source = 'sfk';
            error = '';
          "
        >
          导入 .sfk 离线包 <span>首次推荐</span>
          <small>{{
            marketBusy
              ? "已有互斥任务"
              : "恢复包内证券资料、行情、复权和交易状态"
          }}</small>
        </button>
        <button
          type="button"
          :disabled="
            busy || uploading || !readyDaily || busySources.includes('baostock')
          "
          :aria-pressed="form.source === 'baostock'"
          @click="
            form.source = 'baostock';
            error = '';
          "
        >
          BaoStock 在线回补
          <small>{{
            !readyDaily
              ? "请先完成第 1 步同步元数据"
              : busySources.includes("baostock")
                ? "任务占用中"
                : "含复权、停牌、ST · 自动同步 7 只宽基"
          }}</small>
        </button>
      </div>

      <form v-if="isSfk" @submit.prevent="submitSfk">
        <p>
          请选择可信的 StockFarm
          离线包。导入期间暂停行情查询与下载。完成后运行「每日增量」更新最近交易日并补齐
          7 只宽基。
        </p>
        <label class="picker">
          <input
            type="file"
            accept=".sfk"
            :disabled="uploading"
            @change="selectSfk"
          />
          <b>{{ file?.name || "选择 .sfk 离线文件" }}</b>
          <span>{{
            file ? bytes(file.size) + " · 点击重新选择" : "仅支持 .sfk 格式"
          }}</span>
        </label>
        <label class="option">
          <input
            v-model="replace"
            type="checkbox"
            :disabled="uploading || !file"
          />
          覆盖已有行情
        </label>
        <p :class="{ warning: replace }">
          {{
            replace
              ? "全量替换日线、停牌、复权因子和 Qlib 数据，不自动备份。自选股、历史成分与任务记录保留。"
              : "默认只初始化空日线库。已有行情时，任务会停止并保留原数据。"
          }}
        </p>
        <div v-if="uploading" role="status">
          {{
            percent < 100
              ? "正在上传 " + percent + "%"
              : "上传完成，等待任务确认…"
          }}
          <progress :value="percent" max="100" />
        </div>
        <p v-if="error" role="alert">{{ error }}</p>
        <footer>
          <button v-if="uploading" type="button" @click="controller?.abort()">
            停止上传
          </button>
          <button v-else type="button" @click="dialog?.close()">取消</button>
          <button
            class="primary"
            :class="{ danger: replace }"
            :disabled="!file || uploading || marketBusy"
          >
            {{ uploading ? "提交中…" : replace ? "覆盖并导入" : "开始导入" }}
          </button>
        </footer>
      </form>

      <form v-else @submit.prevent="submitOnline">
        <nav>
          <button
            type="button"
            v-for="(name, mode) in {
              incremental: '增量回补',
              full: '全量回补',
            }"
            :key="mode"
            :disabled="busy"
            :class="{ chosen: form.mode === mode }"
            @click="form.mode = mode as 'incremental' | 'full'"
          >
            {{ name }}
          </button>
        </nav>

        <div v-if="!isTdx" class="strategies">
          <button
            type="button"
            v-for="(label, k) in { day: '按交易日', stock: '按股票' }"
            :key="k"
            :aria-pressed="form.strategy === k"
            :disabled="busy"
            @click="form.strategy = k as 'day' | 'stock'"
          >
            {{ label }}
            <small>{{
              k === "day" ? "每次下载一天的全市场行情" : "每只股票一个下载任务"
            }}</small>
          </button>
        </div>

        <div class="quick">
          <b>回补区间</b>
          <button
            v-for="n in [3, 5, 0]"
            :key="n"
            :disabled="busy || !last"
            type="button"
            @click="range(n)"
          >
            {{ n ? "近 " + n + " 年" : "全部历史" }}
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
          <label v-if="!isTdx"
            >下载 Worker 数<input
              v-model.number="form.workers"
              type="number"
              step="1"
              min="1"
              max="8"
              :disabled="busy"
              required
          /></label>
        </div>

        <p v-if="isTdx" class="warning">
          通达信整包仅导入纯量价用于快速看盘预览，不含
          ST、停牌记录、复权核验与全市场检查点，不用于因子计算与严谨回测。
        </p>
        <p v-else>
          {{
            form.strategy === "stock"
              ? "每 10 只股票提交一次，完成后自动核对交易日并同步 7 只宽基指数。"
              : "优先下载近期交易日，每天独立校验提交，完成后自动同步 7 只宽基指数。"
          }}
          <span v-if="form.workers > 1" class="warning"
            >仅在数据源授权并发连接时使用多个 Worker。</span
          >
        </p>

        <div class="stats" v-if="info && !isTdx">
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
        <p class="summary" v-else-if="isTdx && info">
          区间共 {{ count(info.trading_days) }} 个交易日 · 跳过已完整回补的
          {{ count(info.completed) }} 天 · 扫描 {{ count(info.pending) }} 天
        </p>

        <p
          v-if="
            !isTdx &&
            !(
              Number.isInteger(form.workers) &&
              form.workers > 0 &&
              form.workers <= 8
            )
          "
          role="alert"
        >
          下载 Worker 数须为 1 到 8 的整数
        </p>
        <p v-if="error" role="alert">{{ error }}</p>

        <footer>
          <div>
            {{
              isTdx
                ? form.mode === "full"
                  ? "只更新通达信记录，保留已有 BaoStock 数据。"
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
                  : isTdx
                    ? "开始整包预览导入"
                    : "开始回补"
            }}
          </button>
        </footer>
      </form>

      <details v-if="readyDaily" class="advanced">
        <summary>高级选项 · 通达信整包（仅纯量价预览）</summary>
        <div class="advanced-body">
          <p>
            需要快速浏览历史 K
            线但暂不跑回测时，可切换到通达信整包导入；后续仍需用 BaoStock 或
            <code>.sfk</code> 补齐完整状态与复权。
          </p>
          <button
            type="button"
            class="secondary"
            :disabled="busy || uploading || busySources.includes('tdx')"
            @click="
              form.source = isTdx ? 'baostock' : 'tdx';
              error = '';
            "
          >
            {{
              isTdx
                ? "返回 BaoStock 在线回补"
                : busySources.includes("tdx")
                  ? "通达信任务占用中"
                  : "切换到通达信整包"
            }}
          </button>
        </div>
      </details>
    </div>
  </dialog>
</template>

<style scoped src="./backfill.css"></style>
<style scoped>
.strategies.sources {
  margin: 18px 24px 0;
}
.option input {
  width: 16px;
  height: 16px;
}
footer > div {
  flex: 1 1 240px;
}
@media (max-width: 540px) {
  .strategies.sources {
    grid-template-columns: 1fr;
    margin: 14px 16px 0;
  }
  form {
    padding: 16px;
  }
  .fields label {
    flex-basis: 128px;
  }
  .quick {
    gap: 6px;
  }
  .strategies button {
    padding: 10px;
  }
  .stats {
    gap: 8px;
    padding: 12px;
  }
}
.picker {
  position: relative;
  display: grid;
  text-align: center;
  gap: 4px;
  padding: 20px 12px;
  border: 1px dashed #85b7ab;
  border-radius: 10px;
  background: #f3faf8;
  color: #08775f;
  overflow-wrap: anywhere;
  cursor: pointer;
}
.picker input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
}
.picker span {
  font-size: 12px;
  color: #637583;
}
.option {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-top: 12px;
  font-size: 13px;
}
.option input {
  margin: 0;
  accent-color: #bd423b;
}
.danger {
  background: #ad3833;
}
progress {
  width: 100%;
}
.advanced {
  margin: 0 24px 20px;
  padding-top: 12px;
  border-top: 1px solid #e6efec;
  font-size: 12px;
  color: #637583;
}
.advanced summary {
  cursor: pointer;
  font-weight: 600;
}
.advanced-body {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
}
.advanced-body p {
  margin: 0;
}
.secondary {
  background: #fff;
  color: #08775f;
  border: 1px solid #b4d9d1;
}
</style>

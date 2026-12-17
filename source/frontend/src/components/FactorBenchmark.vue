<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import {
  factors,
  type BenchmarkRecord,
  type BenchmarkSnapshot,
  type BenchmarkTemplate,
} from "../api/factors";
import { bytes } from "../api/processes";
import FactorMeter from "./FactorMeter.vue";
import OptionPicker, { type PickerOption } from "./OptionPicker.vue";

const props = defineProps<{ open: boolean; ready?: boolean }>();
const emit = defineEmits<{ close: [] }>();

const dialog = ref<HTMLDialogElement>();
const data = ref<BenchmarkSnapshot>();
const templateId = ref<"light" | "medium" | "heavy">("medium");
const months = ref<0 | 12 | 36 | 60>(12);
const factorCount = ref<number>(1);
const factorPresets = [1, 10, 50, 100];
const useCache = ref(true);
const includeWrite = ref(true);
const submitting = ref(false);
const resizing = ref(false);
const error = ref("");

let timer: number | undefined;
let seq = 0;

const active = computed(() => data.value?.active ?? null);
const slots = computed(() => data.value?.pool.slots ?? []);
const busySlots = computed(
  () =>
    slots.value.filter((s) => s.state === "busy" || s.state === "benchmark")
      .length,
);
const aliveSlots = computed(() => slots.value.filter((s) => s.alive).length);
const cachedFieldSet = computed(() => new Set(data.value?.cache.fields ?? []));
const monthOptions: PickerOption[] = [
  { value: 12, label: "最近 12 个月" },
  { value: 36, label: "最近 36 个月" },
  { value: 60, label: "最近 60 个月" },
  { value: 0, label: "全部历史", tag: "全量" },
];
const poolOptions = computed<PickerOption[]>(() => {
  const max = Math.max(
    1,
    data.value?.pool.max_pool_size ??
      data.value?.system.cpu_count ??
      data.value?.pool.pool_size ??
      4,
  );
  const cpu = data.value?.system.cpu_count ?? max;
  return Array.from({ length: max }, (_, i) => {
    const n = i + 1;
    return {
      value: n,
      label: `${n} 个 Worker`,
      tag: n === cpu ? "满核" : undefined,
    };
  });
});

function fmtPct(v?: number | null) {
  return v == null ? "—" : v.toFixed(v > 0 && v < 1 ? 2 : 1) + "%";
}

function fmtSec(ms?: number | null) {
  if (ms == null) return "—";
  return ms >= 1000 ? (ms / 1000).toFixed(2) + " s" : Math.round(ms) + " ms";
}

function fmtMonths(m: number) {
  return m === 0 ? "全历史" : `近 ${m} 个月`;
}

function templateCached(t: BenchmarkTemplate) {
  if (!data.value?.cache.fresh) return false;
  const needAdj = t.fields.some((f) => f.startsWith("adj_"));
  if (
    needAdj &&
    (!data.value.cache.months ||
      data.value.cache.mult_ready_months < data.value.cache.months)
  ) {
    return false;
  }
  return t.fields.every((f) =>
    cachedFieldSet.value.has(f.replace(/^adj_/, "")),
  );
}

function breakdown(r: BenchmarkRecord) {
  const total = Math.max(0.1, r.read_ms + r.eval_ms + r.write_ms);
  return {
    read: (r.read_ms / total) * 100,
    eval: (r.eval_ms / total) * 100,
    write: (r.write_ms / total) * 100,
  };
}

function clearPoll() {
  if (timer !== undefined) {
    window.clearTimeout(timer);
    timer = undefined;
  }
}

async function poll() {
  clearPoll();
  if (!props.open) return;
  const current = ++seq;
  try {
    const snap = await factors<BenchmarkSnapshot>("/benchmark/status");
    if (!props.open || current !== seq) return;
    data.value = snap;
    error.value = "";
  } catch (e) {
    if (current === seq) error.value = (e as Error).message;
  } finally {
    if (props.open && current === seq) {
      timer = window.setTimeout(poll, active.value ? 800 : 1200);
    }
  }
}

async function resizePool(value: string | number) {
  const next = Number(value);
  if (!next || resizing.value || next === data.value?.pool.pool_size) return;
  resizing.value = true;
  error.value = "";
  try {
    data.value = await factors<BenchmarkSnapshot>("/benchmark/pool", "PUT", {
      pool_size: next,
    });
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    resizing.value = false;
  }
}

async function startBenchmark() {
  if (submitting.value || active.value) return;
  const count = Math.max(1, Math.min(100, Math.round(factorCount.value || 1)));
  factorCount.value = count;
  submitting.value = true;
  error.value = "";
  try {
    data.value = await factors<BenchmarkSnapshot>("/benchmark/run", "POST", {
      template_id: templateId.value,
      months: months.value,
      factor_count: count,
      include_write: includeWrite.value,
      use_cache: useCache.value,
    });
    clearPoll();
    timer = window.setTimeout(poll, 600);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    submitting.value = false;
  }
}

async function stopBenchmark() {
  if (submitting.value) return;
  submitting.value = true;
  error.value = "";
  try {
    data.value = await factors<BenchmarkSnapshot>("/benchmark/cancel", "POST");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    submitting.value = false;
  }
}

function close() {
  clearPoll();
  if (dialog.value?.open) dialog.value.close();
  emit("close");
}

function onBackdrop(event: MouseEvent) {
  if (event.target === dialog.value) close();
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      if (dialog.value && !dialog.value.open) dialog.value.showModal();
      void poll();
    } else {
      clearPoll();
      if (dialog.value?.open) dialog.value.close();
    }
  },
  { immediate: true, flush: "post" },
);

onUnmounted(() => {
  clearPoll();
});
</script>
<template>
  <dialog
    ref="dialog"
    class="bench-dialog"
    aria-label="因子引擎性能基准与 Worker 负载"
    @cancel.prevent="close"
    @click="onBackdrop"
  >
    <header class="bench-head">
      <div>
        <h2>因子性能基准 &amp; Worker 负载</h2>
        <p class="muted">
          实时观测常驻计算池负载与行情缓存状态，或在隔离临时目录运行压测（不修改正式因子库）。
        </p>
      </div>
      <button type="button" class="close-btn" @click="close">关闭</button>
    </header>

    <p v-if="error" class="bench-error" role="alert">{{ error }}</p>

    <section class="summary-grid" aria-label="系统与计算池概览">
      <article class="stat-card">
        <div class="stat-label">系统负载</div>
        <div class="stat-main">
          <b>{{ fmtPct(data?.system.cpu) }}</b>
          <span class="muted">CPU · {{ data?.system.cpu_count ?? "—" }} 核</span>
        </div>
        <div class="stat-sub">
          内存 {{ fmtPct(data?.system.memory) }} · 总量
          {{ bytes(data?.system.memory_total) }}
        </div>
      </article>

      <article class="stat-card">
        <div class="stat-label">常驻 Worker 池</div>
        <div class="stat-main">
          <b>{{ busySlots }} / {{ data?.pool.pool_size ?? "—" }}</b>
          <span class="muted">忙碌 · 存活 {{ aliveSlots }} 个</span>
        </div>
        <div class="stat-sub">
          队列：运行 {{ data?.queue.running ?? 0 }} · 排队
          {{ data?.queue.queued ?? 0 }} · 等待上游
          {{ data?.queue.blocked ?? 0 }} · 失败 {{ data?.queue.failed ?? 0 }}
        </div>
      </article>

      <article class="stat-card">
        <div class="stat-label">
          行情面板缓存
          <span
            class="pill"
            :class="
              data?.cache.warming
                ? 'running'
                : data?.cache.common_ready
                  ? 'ok'
                  : data?.cache.exists
                    ? 'warn'
                    : 'neutral'
            "
            >{{
              data?.cache.warming
                ? `自动预热 ${data.cache.warming.percent}%`
                : data?.cache.common_ready
                  ? "常用 8 列已就绪"
                  : data?.cache.exists
                    ? "部分缓存"
                    : "待自动预热"
            }}</span
          >
        </div>
        <div class="stat-main">
          <b>{{ bytes(data?.cache.bytes) }}</b>
          <span class="muted">
            {{ data?.cache.months ?? 0 }} 月 · 复权
            {{ data?.cache.mult_ready_months ?? 0 }}/{{
              data?.cache.months ?? 0
            }}
          </span>
        </div>
        <div v-if="data?.cache.warming" class="stat-sub">
          <progress
            :value="data.cache.warming.percent"
            max="100"
            aria-label="自动预热行情缓存进度"
          />
          <div>
            自动补齐常用 8 列与复权：{{ data.cache.warming.month ?? "准备中" }}
            <template v-if="data.cache.warming.total">
              · {{ data.cache.warming.done }}/{{ data.cache.warming.total }} 个月
            </template>
          </div>
        </div>
        <div v-else class="stat-sub">
          已缓存：{{
            data?.cache.fields.length ? data.cache.fields.join("、") : "暂无"
          }}
          <template v-if="data?.cache.missing_common_fields?.length">
            · 待补：{{ data.cache.missing_common_fields.join("、") }}
          </template>
        </div>
      </article>

      <article class="stat-card">
        <div class="stat-label">后端服务进程</div>
        <div class="stat-main">
          <b>{{ bytes(data?.system.service_rss) }}</b>
          <span class="muted">总 RSS</span>
        </div>
        <div class="stat-sub">
          服务 CPU {{ fmtPct(data?.system.service_cpu) }} ·
          {{ data?.pool.busy ? "行情更新中" : "行情空闲" }}
        </div>
      </article>
    </section>

    <section class="block">
      <div class="block-head">
        <div>
          <h3>Worker 槽位实时负载</h3>
          <span class="muted">
            每个 Worker 单核满载（单线程 BLAS），按需拉起常驻复用（空闲
            {{ Math.round(data?.pool.idle_timeout ?? 120) }}s 自动回收）
          </span>
        </div>
        <OptionPicker
          :model-value="data?.pool.pool_size ?? 4"
          :options="poolOptions"
          prefix="常驻池"
          caption="调整常驻 Worker 数"
          align="right"
          :disabled="resizing || !!active || busySlots > 0"
          @update:model-value="resizePool"
        />
      </div>
      <div class="slot-grid">
        <article
          v-for="s in slots"
          :key="s.slot"
          class="slot-card"
          :class="s.state"
        >
          <div class="slot-top">
            <strong>Worker #{{ s.slot }}</strong>
            <span
              class="pill"
              :class="
                s.state === 'busy' || s.state === 'benchmark'
                  ? 'running'
                  : s.state === 'idle'
                    ? 'ok'
                    : 'neutral'
              "
            >
              {{
                s.state === "benchmark"
                  ? "压测中"
                  : s.state === "busy"
                    ? "计算中"
                    : s.state === "idle"
                      ? "常驻空闲"
                      : "按需待启"
              }}
            </span>
          </div>
          <div class="slot-metrics">
            <span>PID {{ s.pid ?? "—" }}</span>
            <span>CPU {{ fmtPct(s.cpu_percent) }}</span>
            <span>内存 {{ bytes(s.rss) }}</span>
            <span v-if="s.threads != null">{{ s.threads }} 线程</span>
          </div>
          <div
            v-if="(s.state === 'busy' || s.state === 'benchmark') && s.factor_key"
            class="slot-job"
          >
            <div class="slot-job-name">
              {{ s.state === "benchmark" ? "临时压测：" : "当前任务："
              }}<code>{{ s.factor_key }}</code>
            </div>
            <FactorMeter
              :stage="s.stage || '计算与校验'"
              :percent="s.percent ?? undefined"
              :summary="s.message ?? undefined"
            />
          </div>
          <div v-else class="muted slot-idle">
            {{
              s.alive
                ? "常驻子进程就绪，待命复用（无需冷启动）"
                : "尚未拉起或空闲超时已回收，触发计算/压测时自动启动"
            }}
          </div>
        </article>
      </div>
    </section>

    <section class="block">
      <div class="block-head">
        <h3>临时压测（三种复杂度模板）</h3>
        <span class="muted">使用只读行情快照与临时目录，结束后自动清理</span>
      </div>

      <div class="template-grid">
        <button
          v-for="t in data?.templates ?? []"
          :key="t.id"
          type="button"
          class="tpl-card"
          :class="{ chosen: templateId === t.id }"
          :disabled="!!active"
          @click="templateId = t.id"
        >
          <div class="tpl-top">
            <span class="level-tag" :class="t.id">{{ t.level }}</span>
            <span
              class="pill"
              :class="!useCache ? 'neutral' : templateCached(t) ? 'ok' : 'warn'"
              :title="
                !useCache
                  ? '已关闭行情缓存，本次压测将强制从 daily.db 直读'
                  : templateCached(t)
                    ? '所需字段与复权已在 _market.db 命中'
                    : '压测将从 daily.db 只读加载缺失字段'
              "
              >{{
                !useCache
                  ? "强制直读"
                  : templateCached(t)
                    ? "缓存命中"
                    : "直读行情"
              }}</span
            >
          </div>
          <div class="tpl-name">{{ t.name }}</div>
          <code class="tpl-formula">{{ t.formula }}</code>
          <p class="tpl-desc">{{ t.description }}</p>
          <div class="tpl-meta">
            回看 {{ t.history }} 日 · 字段 {{ t.fields.join(", ") }}
          </div>
        </button>
      </div>

      <div class="controls">
        <OptionPicker
          :model-value="months"
          :options="monthOptions"
          prefix="范围"
          caption="选择压测历史范围"
          :disabled="!!active"
          @update:model-value="months = Number($event) as 0 | 12 | 36 | 60"
        />
        <div class="field">
          <span>因子数</span>
          <input
            v-model.number="factorCount"
            type="number"
            min="1"
            max="100"
            class="count-input"
            aria-label="压测因子数"
            :disabled="!!active"
          />
          <div class="preset-group" role="group" aria-label="快捷因子数">
            <button
              v-for="n in factorPresets"
              :key="n"
              type="button"
              class="preset-btn"
              :class="{ active: factorCount === n }"
              :disabled="!!active"
              @click="factorCount = n"
            >
              {{ n }}
            </button>
          </div>
        </div>
        <label class="check-label">
          <input
            v-model="useCache"
            type="checkbox"
            :disabled="!!active"
          />
          使用行情缓存
        </label>
        <label class="check-label">
          <input
            v-model="includeWrite"
            type="checkbox"
            :disabled="!!active"
          />
          含压缩落盘校验
        </label>
        <div class="control-actions">
          <button
            v-if="!active"
            type="button"
            class="primary"
            :disabled="submitting || ready === false || data?.pool.busy"
            @click="startBenchmark"
          >
            {{ submitting ? "启动中…" : "开始临时压测" }}
          </button>
          <button
            v-else
            type="button"
            class="stop"
            :disabled="submitting"
            @click="stopBenchmark"
          >
            {{ submitting ? "停止中…" : "停止压测" }}
          </button>
        </div>
      </div>

      <div v-if="active" class="live-bench">
        <div class="live-head">
          <div>
            <strong>{{ active.template_name }}</strong>
            <span class="muted">
              · 模拟 {{ active.factor_count }} 个因子 ·
              {{ fmtMonths(active.months) }} · {{ active.pool_workers }} Worker
              池<template v-if="active.use_cache === false"> · 禁用缓存</template>
              · 已耗时 {{ fmtSec(active.elapsed_ms) }}
            </span>
          </div>
          <div class="live-peaks">
            <span>峰值内存 <b>{{ bytes(active.peak_rss) }}</b></span>
            <span>峰值 CPU <b>{{ fmtPct(active.peak_cpu) }}</b></span>
          </div>
        </div>
        <FactorMeter
          :stage="`压测总进度 · 已完成 ${active.done_factors}/${active.factor_count} 个因子`"
          :percent="active.overall_percent"
          :summary="`分片 ${active.done_shards}/${active.total_shards} · 月份 ${active.done_months}/${active.total_months}（各常驻 Worker 实时负载见上方槽位卡片）`"
        />
      </div>
    </section>

    <section class="block">
      <div class="block-head">
        <h3>本次会话压测记录</h3>
        <span class="muted">便于横向对比轻/中/重模板与缓存命中差异</span>
      </div>
      <div v-if="data?.history.length" class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>模板 / 配置</th>
              <th>数据源</th>
              <th>总耗时</th>
              <th>吞吐</th>
              <th>阶段耗时拆解（读 / 算 / 写）</th>
              <th>资源峰值</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in data.history" :key="r.id">
              <td>
                <div class="rec-title">
                  <span class="level-tag" :class="r.template_id">{{ r.level }}</span>
                  <strong>{{ r.template_name.replace(/^[^·]+·\s*/, "") }}</strong>
                  <span v-if="r.state !== 'succeeded'" class="pill warn">
                    {{ r.state === "cancelled" ? "已停止" : "失败" }}
                  </span>
                </div>
                <div class="muted">
                  {{ r.factor_count }} 个因子 · {{ fmtMonths(r.months) }}
                  <template v-if="r.actual_months">（共 {{ r.actual_months }} 月 · {{ r.stocks }} 股）</template>
                  · {{ r.pool_workers }} Worker 池 · {{ r.include_write ? "含落盘" : "纯内存" }}
                </div>
              </td>
              <td>
                <span
                  v-if="r.state === 'succeeded'"
                  class="pill"
                  :class="
                    r.cache_hit
                      ? 'ok'
                      : r.use_cache === false
                        ? 'neutral'
                        : 'warn'
                  "
                  :title="
                    r.cache_hit
                      ? '读取 _market.db 列式行情缓存'
                      : r.use_cache === false
                        ? '手动关闭行情缓存，直接读取 daily.db'
                        : '缓存未命中，直接读取 daily.db'
                  "
                  >{{
                    r.cache_hit
                      ? "缓存命中"
                      : r.use_cache === false
                        ? "强制直读"
                        : "直读日 K"
                  }}</span
                >
                <span v-else class="muted">—</span>
              </td>
              <td class="num">
                <strong>{{ fmtSec(r.duration_ms) }}</strong>
              </td>
              <td class="num">
                <template v-if="r.state === 'succeeded'">
                  <div>{{ r.factors_per_sec }} 因子/s · {{ r.months_per_sec }} 月/s</div>
                  <div class="muted">{{ r.kcells_per_sec }} k 单元/s</div>
                </template>
                <span v-else class="muted">{{ r.error || "—" }}</span>
              </td>
              <td>
                <template v-if="r.state === 'succeeded'">
                  <div class="bar-track" :title="`读 ${r.read_ms}ms / 算 ${r.eval_ms}ms / 写 ${r.write_ms}ms`">
                    <span
                      class="seg-read"
                      :style="{ width: breakdown(r).read + '%' }"
                    />
                    <span
                      class="seg-eval"
                      :style="{ width: breakdown(r).eval + '%' }"
                    />
                    <span
                      class="seg-write"
                      :style="{ width: breakdown(r).write + '%' }"
                    />
                  </div>
                  <div class="legend-nums">
                    <span class="c-read">读 {{ fmtSec(r.read_ms) }}</span>
                    <span class="c-eval">算 {{ fmtSec(r.eval_ms) }}</span>
                    <span class="c-write">写 {{ fmtSec(r.write_ms) }}</span>
                  </div>
                </template>
                <span v-else class="muted">—</span>
              </td>
              <td class="num">
                <div>{{ bytes(r.peak_rss) }}</div>
                <div class="muted">CPU {{ fmtPct(r.peak_cpu) }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="muted empty-hint">
        暂无压测记录。在上方选择一个复杂度模板，点击「开始临时压测」即可查看耗时拆解与吞吐。
      </p>
    </section>
  </dialog>
</template>
<style scoped>
.bench-dialog {
  width: min(1040px, 94vw);
  max-height: 90dvh;
  overflow: auto;
  padding: 22px 24px;
  border: 1px solid #d9e6e4;
  border-radius: 14px;
  background: #f8fbfb;
  color: #16333b;
  box-shadow: 0 18px 48px #102a3128;
}
.bench-dialog::backdrop {
  background: #0d232966;
}
.bench-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
  margin-bottom: 14px;
}
.bench-head h2 {
  margin: 0;
  font-size: 19px;
}
.bench-head p {
  margin: 4px 0 0;
}
.close-btn {
  background: #fff;
  color: #355059;
  border: 1px solid #cfdedd;
  border-radius: 8px;
  padding: 6px 12px;
  cursor: pointer;
}
.bench-error {
  margin: 0 0 12px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #ffeded;
  color: #a62c31;
  font-size: 13px;
}
.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.stat-card {
  background: #fff;
  border: 1px solid #e1ecea;
  border-radius: 10px;
  padding: 12px 14px;
}
.stat-label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: #5d757e;
  margin-bottom: 6px;
}
.stat-main {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}
.stat-main b {
  font-size: 18px;
  font-variant-numeric: tabular-nums;
  color: #12313a;
}
.stat-sub {
  margin-top: 6px;
  font-size: 12px;
  color: #617881;
  line-height: 1.45;
  word-break: break-word;
}
.block {
  background: #fff;
  border: 1px solid #e1ecea;
  border-radius: 12px;
  padding: 15px 16px;
  margin-bottom: 14px;
  overflow: visible;
}
.block:last-child {
  margin-bottom: 0;
}
.block-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.block-head h3 {
  margin: 0;
  font-size: 15px;
}
.slot-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 10px;
}
.slot-card {
  border: 1px solid #e3eceb;
  border-radius: 10px;
  padding: 11px 12px;
  background: #fbfdfd;
}
.slot-card.busy,
.slot-card.benchmark {
  border-color: #b4d8d0;
  background: #f3fbf8;
}
.slot-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}
.slot-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  font-size: 12px;
  color: #46626b;
  font-variant-numeric: tabular-nums;
}
.slot-job {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid #e3efec;
}
.slot-job-name {
  font-size: 12px;
  margin-bottom: 6px;
}
.slot-idle {
  margin-top: 8px;
  font-size: 12px;
}
.pill {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}
.pill.ok {
  background: #def6ea;
  color: #08775f;
}
.pill.running {
  background: #eaf1ff;
  color: #175ed0;
}
.pill.warn {
  background: #fff4df;
  color: #9a5b08;
}
.pill.neutral {
  background: #edf1f4;
  color: #5b707a;
}
.template-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.tpl-card {
  text-align: left;
  padding: 12px;
  border: 1px solid #dce8e6;
  border-radius: 10px;
  background: #fcfefe;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: inherit;
  transition:
    border-color 0.16s ease,
    background-color 0.16s ease,
    box-shadow 0.16s ease,
    transform 0.16s ease;
}
.tpl-card:not(:disabled):hover {
  filter: none;
  border-color: #9ec8ba;
  background: #f5fbf9;
  box-shadow: 0 3px 10px #0d3b3010;
  transform: translateY(-1px);
}
.tpl-card.chosen {
  border-color: #08775f;
  background: #effaf7;
  box-shadow: 0 0 0 1px #08775f33;
}
.tpl-card:disabled {
  cursor: not-allowed;
  opacity: 0.72;
}
.tpl-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.level-tag {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
}
.level-tag.light {
  background: #e4f7f1;
  color: #07745c;
}
.level-tag.medium {
  background: #e6f0ff;
  color: #1c58bd;
}
.level-tag.heavy {
  background: #fdecec;
  color: #b13138;
}
.tpl-name {
  font-weight: 600;
  font-size: 13px;
}
.tpl-formula {
  display: block;
  padding: 6px 8px;
  border-radius: 6px;
  background: #eef5f4;
  font-size: 11px;
  color: #193b44;
  overflow-wrap: anywhere;
}
.tpl-desc {
  margin: 0;
  font-size: 12px;
  color: #5a727b;
  line-height: 1.45;
}
.tpl-meta {
  margin-top: auto;
  font-size: 11px;
  color: #6b818a;
}
.controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 16px;
  padding: 10px 14px;
  border-radius: 10px;
  background: #f5faf9;
  border: 1px solid #e1ecea;
}
.controls .field,
.controls .check-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: #36525b;
  white-space: nowrap;
}
.count-input {
  height: 34px;
  box-sizing: border-box;
  padding: 0 8px;
  border-radius: 8px;
  border: 1px solid #dfe7e2;
  background: #fff;
  color: #345448;
  font-size: 12px;
  width: 60px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.preset-group {
  display: inline-flex;
  border: 1px solid #dfe7e2;
  border-radius: 8px;
  overflow: hidden;
  background: #fff;
}
.preset-btn {
  height: 32px;
  padding: 0 9px;
  border: none;
  border-right: 1px solid #e7eeea;
  background: transparent;
  color: #50655a;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}
.preset-btn:hover:not(:disabled) {
  filter: none;
  background: #f3f7f4;
}
.preset-btn:last-child {
  border-right: none;
}
.preset-btn.active {
  background: #edf5ef;
  color: #317254;
  font-weight: 600;
}
.preset-btn:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}
.stat-sub progress,
.slot-job :deep(progress),
.live-bench :deep(progress) {
  min-width: 0;
  width: 100%;
}
.check-label input {
  accent-color: #08775f;
}
.control-actions {
  margin-left: auto;
}
.control-actions button {
  height: 34px;
  padding: 0 16px;
}
.live-bench {
  margin-top: 14px;
  padding: 13px;
  border-radius: 10px;
  border: 1px solid #bfe0d8;
  background: #f2fbf8;
}
.live-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}
.live-peaks {
  display: flex;
  gap: 14px;
  font-size: 12px;
  color: #46636c;
  font-variant-numeric: tabular-nums;
}
.live-peaks b {
  color: #08775f;
}
.bench-workers {
  margin-top: 10px;
  display: grid;
  gap: 6px;
}
.stat-sub progress {
  min-width: 0;
  width: 100%;
  margin: 4px 0;
}
.bench-worker-row {
  display: grid;
  grid-template-columns: 78px 86px 78px 72px minmax(120px, 1fr) 128px;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  padding: 6px 8px;
  background: #fff;
  border-radius: 7px;
  border: 1px solid #e1efeb;
  overflow: hidden;
}
.bench-worker-row progress {
  min-width: 0;
  width: 100%;
}
.bw-name {
  font-weight: 600;
}
.bw-phase {
  color: #49656e;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.table-wrap {
  overflow-x: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
th,
td {
  text-align: left;
  padding: 9px 8px;
  border-bottom: 1px solid #ebf1f2;
  vertical-align: middle;
}
th {
  color: #5b727b;
  font-weight: 600;
  white-space: nowrap;
}
.num {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.rec-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.bar-track {
  display: flex;
  width: 170px;
  height: 8px;
  border-radius: 999px;
  overflow: hidden;
  background: #e9eff1;
  margin-bottom: 4px;
}
.seg-read {
  background: #2f80ed;
}
.seg-eval {
  background: #0d9c7d;
}
.seg-write {
  background: #e0912d;
}
.legend-nums {
  display: flex;
  gap: 8px;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.c-read {
  color: #2166c2;
}
.c-eval {
  color: #08775f;
}
.c-write {
  color: #a66414;
}
.empty-hint {
  margin: 4px 0 0;
}
@media (max-width: 820px) {
  .summary-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .template-grid {
    grid-template-columns: 1fr;
  }
  .bench-worker-row {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .control-actions {
    margin-left: 0;
    width: 100%;
  }
}
@media (max-width: 520px) {
  .summary-grid {
    grid-template-columns: 1fr;
  }
}
</style>

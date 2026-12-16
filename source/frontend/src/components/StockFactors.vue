<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import { factors, type FactorResult } from "../api/factors";
import type { Diagnosis, FactorRow } from "../api/diagnosis";

const props = defineProps<{ symbol: string }>();
const pool = ref("auto"),
  horizon = ref(5),
  page = ref(0);
const report = ref<Diagnosis>(),
  busy = ref(false),
  error = ref("");
const mode = ref("智能解读"),
  category = ref("全部");
const selected = ref<FactorRow>();
const dialog = ref<HTMLDialogElement>();
const categories = ["全部", "经典指标", "学术因子", "自研因子"];
const exposure = ["低", "偏低", "中等", "偏高", "高"];
const normalize = (s: string) => s.toLowerCase().replace(/\s/g, "");
function kind(row: FactorRow) {
  return (
    report.value?.examples.find((e) => normalize(e[2]) === normalize(row.formula))?.[3] ??
    "自研因子"
  );
}
const rows = computed(
  () =>
    report.value?.items.filter(
      (r) => category.value === "全部" || kind(r) === category.value,
    ) ?? [],
);
const test = computed(() => selected.value?.test);
const picks = computed(() => report.value?.highlights ?? []);
const summary = computed(() => report.value?.summary);
const cachedCount = computed(
  () => report.value?.cached ?? report.value?.total ?? 0,
);
const verdict = computed(() => {
  const score = summary.value?.weighted_excess;
  return score == null
    ? "证据不足"
    : score > 0
      ? "偏多"
      : score < 0
        ? "偏空"
        : "中性";
});
const series = ref<(number | null)[]>([]);
const trendError = ref("");
const sparkPoints = computed(() => {
  const values = series.value;
  const valid = values.filter((v): v is number => v != null);
  if (!valid.length) return [];
  const min = Math.min(...valid),
    range = Math.max(...valid) - min;
  const step = values.length > 1 ? 172 / (values.length - 1) : 0;
  return values.map((v, i) =>
    v == null
      ? null
      : {
          x: values.length > 1 ? 4 + i * step : 90,
          y: range ? 52 - ((v - min) / range) * 48 : 28,
        },
  );
});
const spark = computed(() =>
  sparkPoints.value
    .map((p, i) =>
      p == null
        ? ""
        : (sparkPoints.value[i - 1] == null ? "M" : "L") +
          p.x.toFixed(1) +
          "," +
          p.y.toFixed(1),
    )
    .join(" "),
);
const sparkDots = computed(() =>
  sparkPoints.value.filter(
    (p, i, list): p is { x: number; y: number } =>
      p != null && list[i - 1] == null && list[i + 1] == null,
  ),
);
function percent(v?: number | null, digits = 3) {
  return v == null
    ? "—"
    : (v > 0 && digits === 3 ? "+" : "") + (v * 100).toFixed(digits) + "%";
}
function date(n: number) {
  return String(n).replace(/(....)(..)(..)/, "$1-$2-$3");
}
function quality(r: FactorRow) {
  const t = r.test;
  return !t
    ? "暂无评价"
    : t.score == null
      ? "暂不评级"
      : ["较弱", "待观察", "一般", "较好"][t.score];
}
function label(r: FactorRow) {
  if (r.value == null) return "无暴露数据";
  if (!report.value?.price_release) return "缺回测基准";
  if (!r.test) return "样本不足";
  return r.test.signal ?? "无法分组";
}
let detailRequest = 0;
async function show(r: FactorRow) {
  const request = ++detailRequest;
  selected.value = r;
  trendError.value = "";
  series.value = [];
  await nextTick();
  if (disposed || request !== detailRequest) return;
  dialog.value?.showModal();
  const start = report.value?.series_start;
  if (!start || r.value == null) return;
  try {
    const query = new URLSearchParams({
      symbol: props.symbol,
      release_id: r.current_release,
      start: String(start),
    });
    const data = await factors<FactorResult>("/" + r.key + "/values?" + query);
    if (!disposed && request === detailRequest) series.value = data.items.map((x) => x.value);
  } catch (e) {
    if (!disposed && request === detailRequest) trendError.value = String(e);
  }
}
const progress = ref(""),
  notice = ref("");
let disposed = false;
onUnmounted(() => {
  disposed = true;
});
async function fillSources() {
  const pending = [...(report.value?.pending ?? [])].reverse();
  progress.value = "正在准备常用因子和回测基准…";
  const jobs = await factors<{ key: string; job_id: string }[]>(
    "/diagnosis/prepare", "POST",
  );
  for (const item of pending) {
    if (disposed) return;
    const job = await factors<{ job_id: string }>(
      "/" + item.key + "/jobs",
      "POST",
      { version_id: item.version_id, mode: "incremental" },
    );
    jobs.push({ key: item.key, job_id: job.job_id });
  }
  for (const job of jobs) {
    progress.value = "正在等待 " + job.key + " 更新完成…";
    while (!disposed) {
      const state = await factors<{
        state: string;
        error?: string;
        progress?: { stage?: string; percent?: number | null; message?: string };
      }>("/jobs/" + job.job_id);
      if (state.state === "succeeded") break;
      if (
        state.state === "failed" ||
        state.state === "cancelled" ||
        (state.state === "blocked" && /失败|取消/.test(state.error || ""))
      )
        throw new Error(state.error || "请到因子研究检查任务状态");
      if (state.progress) {
        const pct =
          state.progress.percent != null ? ` ${state.progress.percent}%` : "";
        const detail = state.progress.message
          ? `（${state.progress.message}）`
          : "";
        progress.value = `正在处理 ${job.key} · ${state.progress.stage || "计算中"}${pct}${detail}`;
      }
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
}
async function load(fill = false) {
  if (busy.value) return;
  busy.value = true;
  error.value = notice.value = "";
  progress.value = "读取已保存的诊断结果…";
  try {
    if (fill) {
      await fillSources();
      if (disposed) return;
      progress.value = "正在补充当前股票池的 3 种持有期，已完成因子会保留…";
    }
    const query = new URLSearchParams({
      pool: pool.value,
      horizon: String(horizon.value),
      page: String(page.value),
    });
    const path =
      "/diagnosis/stock/" + encodeURIComponent(props.symbol) + "?" + query;
    report.value = await factors<Diagnosis>(path, fill ? "POST" : "GET");
    if (page.value > 0 && page.value * 12 >= cachedCount.value) {
      page.value = 0;
    }
    if (fill)
      notice.value = report.value.filled
        ? "已补充 " + report.value.filled + " 个因子，可直接切换股票和持有期。"
        : report.value.filled_pairs
          ? "已补齐 " + report.value.filled_pairs + " 对因子相关性，已更新综合评价。"
          : "本次未重算因子。";
  } catch (e) {
    error.value = String(e);
  } finally {
    busy.value = false;
  }
}
watch([pool, horizon, page], () => load(), { immediate: true });
</script>
<template>
  <div class="analysis" aria-label="个股因子分析">
    <section v-if="summary && !busy && !error" class="lead">
      <div>
        <div class="eyebrow">综合技术面 · {{ horizon }} 日</div>
        <h3>{{ report?.pools.find((p) => p.id === report?.pool)?.name }} · 等权</h3>
        <b class="verdict" :data-tone="verdict">{{ verdict }}</b>
      </div>
      <div class="numbers">
        <div>
          看多因子<b class="gain">{{ summary.positive }} 个</b>
        </div>
        <div>
          看空因子<b class="loss">{{ summary.negative }} 个</b>
        </div>
      </div>
      <div class="basis">
        <div>
          加权历史超额
          <b :data-tone="verdict">{{ percent(summary.weighted_excess) }}</b>
        </div>
        <details class="summary-method">
          <summary>组合口径 · 已排除 {{ summary.excluded }} 项</summary>
          <small>仅组合 |秩相关| 低于 {{ summary.threshold }} 的信号，按星级 × 本组同向比例加权。</small>
        </details>
      </div>
    </section>
    <template v-if="summary && !busy && !error">
      <section class="strip">
        <b>{{ horizon }} 日观察</b>
        <button v-for="pick in picks" :key="pick.key" @click="show(pick)">
          <span :data-tone="pick.test?.signal">{{
            pick.test?.signal === "偏空" ? "风险因素" : "有利因素"
          }}</span>
          {{ pick.name }}
          <b :data-tone="pick.test?.signal">{{ percent(pick.test?.excess) }}</b>
        </button>
        <span v-if="!picks.length">暂无满足方向和稳定性条件的信号</span>
        <small>全池各选一项，超额不累加</small>
      </section>
    </template>
    <section class="diagnostics">
      <div class="line">
        <h2>
          因子诊断 <small v-if="report">{{ report.total }} 项</small>
        </h2>
        <select
          v-if="report"
          v-model="pool"
          aria-label="回测股票池"
          :disabled="busy"
          @change="page = 0"
        >
          <option value="auto">
            推荐 · {{ pool === "auto" ? report.pools.find((p) => p.id === report?.pool)?.name : "自动选池" }}
          </option>
          <option v-for="p in report.pools" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select>
        <div class="actions">
          <button :disabled="busy" @click="load()">刷新</button>
          <button
            class="primary"
            :disabled="
              busy || !report || (!report.presets && !report.missing && !report.missing_pairs && !report.pending.length)
            "
            @click="load(true)"
          >
            补充因子数据
          </button>
        </div>
      </div>
      <div class="line">
        <small v-if="report?.date && !busy && !error"
          >{{ report.source === "qlib" ? "Qlib" : "BaoStock" }} · {{ date(report.date) }} · {{ report.pool === "all" ? "历史证券列" : "池内匹配" }} {{ report.count }} 只{{
            report.snapshot ? " · 固定成分 " + date(report.snapshot) : ""
          }}</small
        >
        <div class="tabs">
          <small>持有期</small
          ><button
            v-for="n in [1, 5, 10]"
            :key="n"
            :disabled="busy"
            :aria-pressed="horizon === n"
            @click="horizon = n"
          >
            {{ n }} 日
          </button>
        </div>
      </div>
      <p v-if="busy" role="status">{{ progress }}</p>
      <p v-else-if="error" role="alert">{{ error }}</p>
      <template v-else-if="report">
        <p v-if="report.presets">
          补充将自动准备 {{ report.presets }} 项缺失的常用因子或回测基准，计算入库后继续回测。首次计算请保持页面打开。
        </p>
        <p v-if="report.missing">
          补充将保存所选池内全部股票的 1、5、10 日结果，跳过已有项。
        </p>
        <p v-else-if="summary && !notice">
          已保存 3 种持有期 · 切换个股直接读取
        </p>
        <p v-if="notice" role="status">{{ notice }}</p>
        <p v-if="report.message">
          {{ report.message }} <a href="#/factors">因子研究 →</a>
        </p>
        <p v-if="report.skipped">
          {{ report.skipped }}
          个因子待更新。补充会先提交引擎增量任务，再保存本池评价。
        </p>
        <details v-if="report.items.length" class="display-options">
          <summary>筛选与显示 · {{ category }} · {{ mode }}</summary>
          <div class="option-tabs">
            <div class="tabs">
              <button
                v-for="c in categories"
                :key="c"
                :aria-pressed="category === c"
                @click="category = c"
              >
                {{ c }}
              </button>
            </div>
            <div class="tabs">
              <button
                v-for="m in ['智能解读', '研究模式', '原始分位']"
                :key="m"
                :aria-pressed="mode === m"
                @click="mode = m"
              >
                {{ m }}
              </button>
            </div>
          </div>
          <p>
            蓝格表示{{
              mode === "研究模式"
                ? "分段 Rank IC 与训练方向一致"
                : "分段超额与本组平均超额同向"
            }}。历史超额相对当期有效样本等权均值，未扣成本。{{
              report.snapshot ? "固定成分回看有存活偏差。" : ""
            }}
          </p>
        </details>
        <p v-if="!rows.length && report.items.length">本页没有匹配因子。</p>
        <div v-if="rows.length && mode === '智能解读'" class="mobile-factors">
          <button
            v-for="r in rows"
            :key="r.key"
            class="factor-card"
            :class="{ chosen: r.key === selected?.key }"
            @click="show(r)"
          >
            <span class="card-heading">
              <b>{{ r.name }}</b>
              <span class="pill" :data-tone="r.test?.signal">{{ label(r) }}</span>
            </span>
            <span class="card-metrics">
              <span>
                <small>{{ horizon }} 日历史超额</small>
                <b :data-tone="r.test?.signal">{{ percent(r.test?.excess) }}</b>
              </span>
              <span><small>因子质量</small><b>{{ quality(r) }}</b></span>
              <span>
                <small>本组稳定性</small>
                <b>{{ r.test?.matches ? r.test.matches.filter(Boolean).length + "/8" : "—" }}</b>
              </span>
            </span>
            <span class="card-footer">
              <small>{{ kind(r) }} · 暴露 {{ r.bucket ? exposure[r.bucket - 1] : "—" }} · {{ percent(r.percentile, 0) }}</small>
              <small>{{ r.excluded ? "未纳入组合" : r.included ? "已纳入组合" : "查看详情" }} ›</small>
            </span>
          </button>
        </div>
        <p v-if="rows.length && mode !== '智能解读'" class="scroll-hint">
          左右滑动查看完整数据，点击因子查看详情
        </p>
        <div
          v-if="rows.length"
          class="scroll-table diagnosis-table"
          :class="{ intelligent: mode === '智能解读' }"
          tabindex="0"
          aria-label="因子诊断数据表"
        >
          <table>
            <thead>
              <tr>
                <th>因子名称</th>
                <th>{{ mode === "研究模式" ? "Rank IC" : "因子质量" }}</th>
                <th>{{ mode === "原始分位" ? "当前值" : "个股暴露" }}</th>
                <th>{{ mode === "原始分位" ? "池内分位" : "当前信号" }}</th>
                <th>{{ horizon }} 日历史超额</th>
                <th>{{ mode === "研究模式" ? "因子稳定性" : "本组稳定性" }}</th>
                <th>跑赢比例</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="r in rows"
                :key="r.key"
                :class="{ chosen: r.key === selected?.key }"
                @click="show(r)"
              >
                <td>
                  <button @click.stop="show(r)">{{ r.name }}</button>
                  <small :data-kind="kind(r)">{{ kind(r) }}</small>
                </td>
                <td v-if="mode === '研究模式'">
                  {{ r.test?.ic.toFixed(4) ?? "—" }}
                </td>
                <td v-else>
                  <span v-if="r.test?.score != null" class="stars"
                    >{{ "★".repeat(r.test.score + 1)
                    }}<i>{{ "★".repeat(3 - r.test.score) }}</i></span
                  >
                  {{ quality(r) }}
                </td>
                <td>
                  {{
                    mode === "原始分位"
                      ? (r.value?.toFixed(4) ?? "—")
                      : (r.bucket ? exposure[r.bucket - 1] + " " : "") +
                        percent(r.percentile, 0)
                  }}
                </td>
                <td v-if="mode === '原始分位'">
                  {{ percent(r.percentile, 1) }}
                </td>
                <td v-else>
                  <span class="pill" :data-tone="r.test?.signal">{{
                    label(r)
                  }}</span>
                  <small v-if="r.excluded"> · 未纳入</small>
                </td>
                <td
                  :class="{
                    gain: (r.test?.excess ?? 0) > 0,
                    loss: (r.test?.excess ?? 0) < 0,
                  }"
                >
                  {{ percent(r.test?.excess) }}
                </td>
                <td>
                  <template
                    v-for="bits in [
                      mode === '研究模式' ? r.test?.same : r.test?.matches,
                    ]"
                  >
                    <span v-if="bits" class="bars"
                      ><i
                        v-for="(hit, j) in bits"
                        :key="j"
                        :class="{ hit }"
                      ></i>
                      {{ bits.filter(Boolean).length }}/8</span
                    ><span v-else>—</span>
                  </template>
                </td>
                <td>{{ percent(r.test?.win, 1) }}</td>
                <td>›</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="line" v-if="cachedCount > 12">
          <button :disabled="busy || !page" @click="page--">上一页</button>第
          {{ page + 1 }} 页 · 按页筛选<button
            :disabled="busy || (page + 1) * 12 >= cachedCount"
            @click="page++"
          >
            下一页
          </button>
        </div>
      </template>
    </section>
    <dialog ref="dialog" aria-label="因子详细分析">
      <template v-if="selected">
        <div class="line dialog-header">
          <h2>{{ selected.name }} · {{ horizon }} 日</h2>
          <button @click="dialog?.close()">关闭 ×</button>
        </div>
        <p>
          {{ selected.key }} · v{{ selected.revision }} · 有效
          {{ selected.coverage }} 只 · 公式内的截面运算沿用原发布范围
        </p>
        <code>{{ selected.formula }}</code>
        <p v-if="selected.included">已纳入综合评价</p>
        <p v-else-if="selected.excluded">
          未纳入组合 · 与「{{ selected.excluded.by }}」共同有效 {{ selected.excluded.samples }} 只，
          {{ selected.excluded.rho == null ? "相关性无法可靠估计" : "秩相关 " + selected.excluded.rho.toFixed(3) }}，保留较强信号。
        </p>
        <div class="trend" v-if="series.length">
          <svg viewBox="0 0 180 56" role="img" aria-label="近期因子走势">
            <path :d="spark" fill="none" stroke="#07816d" stroke-width="2" />
            <circle
              v-for="(dot, i) in sparkDots"
              :key="i"
              :cx="dot.x"
              :cy="dot.y"
              r="2.5"
              fill="#07816d"
            />
          </svg>
          近 {{ series.length }} 日 · 当前值 {{ selected.value?.toFixed(4) }}
        </div>
        <p v-if="trendError">{{ trendError }}</p>
        <template v-if="test">
          <p>
            训练 IC {{ test.train_ic.toFixed(4) }} · 训练方向
            {{ test.direction > 0 ? "正" : test.direction < 0 ? "负" : "未定" }}
            · 留出期 {{ test.observations }} 次 · 平均 Rank IC
            {{ test.ic.toFixed(4) }} · 因子同向
            {{ test.same.filter(Boolean).length }}/8 · 本组同向
            {{
              test.matches ? test.matches.filter(Boolean).length + "/8" : "—"
            }}
          </p>
          <div class="line">
            <span
              v-for="(g, i) in test.groups"
              :key="i"
              :class="{ chosen: selected.bucket === i + 1 }"
              >Q{{ i + 1 }}　{{ percent(g) }}</span
            >
          </div>
          <div class="scroll-table">
            <table>
              <thead>
                <tr>
                  <th>信号日至退出日</th>
                  <th>Rank IC</th>
                  <th>本组平均超额</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="s in test.segments" :key="s.start">
                  <td class="segment-dates">
                    <span>{{ date(s.start) }}</span><span> — </span><span>{{ date(s.end) }}</span>
                  </td>
                  <td>{{ s.ic.toFixed(4) }}</td>
                  <td>{{ percent(s.excess) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p>
            近 1260 个交易日内，前 60% 确定方向，后 40%
            分八段。收盘分五组，次日开盘进入，持有
            {{ horizon }} 日后开盘退出。每
            {{ horizon }} 日取样，剔除缺失成交价，未模拟涨跌停、手续费和滑点。
          </p>
          <p>
            试评根据以下条件加星。方向调整后 IC 超过 0.02、至少 5 段 IC 同向、方向调整后 Q5
            减 Q1 为正，各加一星，基础一星。留出期不足 40
            次或方向未定不评级。已评级且本组至少 5
            段同向才按历史超额标记偏多或偏空。历史表现不代表未来收益。
          </p>
        </template>
        <p v-else>
          {{ report?.message || "有效观测不足，无法分八段评价。" }}
        </p>
        <p>
          因子发布 {{ selected.current_release }} · 开盘价发布
          {{ report?.price_release ?? "无" }}
        </p>
      </template>
    </dialog>
  </div>
</template>

<style scoped>
.analysis {
  container-type: inline-size;
  color: #173942;
  margin: 16px 0;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.analysis section {
  margin-bottom: 14px;
}
.lead {
  display: grid;
  grid-template-columns: 1fr 1.25fr 1.7fr;
  align-items: center;
  padding: 17px 20px;
  gap: 22px;
  border-color: #d4e9e1;
  background: linear-gradient(130deg, #effaf6, white 60%);
}
.eyebrow {
  color: #07816d;
  font-weight: 600;
}
small {
  font-size: 12px;
  color: #647985;
  font-weight: 400;
}
h3 {
  margin: 12px 0 4px;
  font-size: 17px;
  overflow-wrap: anywhere;
}
.verdict {
  font-size: 23px;
}
.strip,
.line,
.tabs,
.bars {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.strip small {
  margin-left: auto;
}
.numbers {
  display: grid;
  grid-template-columns: 1fr 1fr;
  background: #f3f7f6;
  border-radius: 10px;
  padding: 12px;
  font-size: 12px;
  color: #61757d;
}
.numbers b {
  display: block;
  font-size: 20px;
  margin-top: 4px;
  color: #173942;
}
.stars {
  color: #ed9822;
  letter-spacing: 1px;
}
.stars i {
  font-style: normal;
  color: #d2dddf;
}
.analysis .gain,
[data-tone="偏多"] {
  color: #da4141;
  font-weight: 650;
}
.analysis .loss,
[data-tone="偏空"] {
  color: #00836f;
  font-weight: 650;
}
.trend {
  text-align: center;
  color: #647985;
  font-size: 11px;
}
.trend svg {
  max-height: 100px;
  width: 100%;
  display: block;
}
.basis {
  font-size: 12px;
  line-height: 1.75;
}
.basis b {
  font-size: 18px;
  margin-left: 8px;
}
.basis button,
td button {
  padding: 0;
  font-weight: 600;
}
.strip {
  padding: 13px 20px;
  gap: 14px;
}
.strip button,
td button {
  color: inherit;
}
.strip button span,
.pill,
td small,
.eyebrow small {
  display: inline-block;
  padding: 4px 8px;
  border-radius: 5px;
  background: #ecf2ff;
  color: #466699;
  font-size: 12px;
}
.eyebrow small,
td small {
  font-size: 11px;
  margin-left: 4px;
}
td small[data-kind="经典指标"] {
  background: #eff3f5;
  color: #536974;
}
td small[data-kind="自研因子"] {
  background: #f3eeff;
  color: #7650ba;
}
.pill {
  min-width: 68px;
}
.strip [data-tone="偏多"],
.pill[data-tone="偏多"] {
  background: #fff0ef;
  color: #cc3a3a;
}
.strip [data-tone="偏空"],
.pill[data-tone="偏空"] {
  background: #e3f6ee;
  color: #00836f;
}
.line {
  padding: 14px 20px 6px;
  justify-content: space-between;
}
.line:last-child {
  padding-bottom: 14px;
}
.line h2 {
  font-size: 18px;
  margin: 0 auto 0 0;
}
select {
  border: 1px solid #dae6e5;
  background: white;
  border-radius: 7px;
  padding: 7px;
  color: #315766;
  max-width: 180px;
}
.tabs {
  background: #f1f5f5;
  border-radius: 8px;
  padding: 3px;
  gap: 0;
}
.tabs small {
  padding: 0 6px;
}
.tabs button {
  border-radius: 6px;
  color: #536b76;
  padding: 7px 12px;
}
.tabs [aria-pressed="true"] {
  background: white;
  box-shadow: 0 1px 4px #09352915;
  color: #087c69;
  font-weight: 650;
}
.diagnostics p,
dialog p {
  margin: 8px 20px 14px;
  color: #59717f;
  font-size: 12px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.scroll-table {
  overflow: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
  white-space: nowrap;
}
td,
th {
  border-top: 1px solid #e9efee;
  text-align: center;
  padding: 12px 10px;
}
td:first-child,
th:first-child {
  text-align: left;
  padding-left: 20px;
}
td:first-child button {
  max-width: 195px;
  white-space: normal;
  text-align: left;
  overflow-wrap: anywhere;
}
th {
  font-weight: 500;
  background: #f6f9f9;
  color: #657b83;
  padding-block: 10px;
}
.diagnostics tbody tr {
  cursor: pointer;
}
.diagnostics tbody tr:hover,
.chosen {
  background: #eff9f6;
}
.chosen {
  box-shadow: inset 3px 0 #07816d;
}
.bars {
  justify-content: center;
  gap: 3px;
  flex-wrap: nowrap;
}
.bars i {
  height: 13px;
  width: 9px;
  border-radius: 2px;
  background: #dce5e7;
}
.bars i.hit {
  background: #4985a2;
}
dialog {
  border: 1px solid #dfe6e9;
  border-radius: 14px;
  max-height: 88vh;
  width: min(760px, 95vw);
  padding: 8px 0;
  color: inherit;
}
dialog::backdrop {
  background: #132b3560;
}
dialog code {
  display: block;
  background: #f1f7f6;
  padding: 14px 20px;
  overflow-wrap: anywhere;
  color: #08775f;
}
dialog table {
  min-width: 0;
}
dialog .line span {
  padding: 6px;
}
.actions,
.option-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.summary-method summary,
.display-options summary {
  cursor: pointer;
  color: #59717f;
  font-size: 12px;
}
.summary-method small {
  display: block;
  margin-top: 4px;
}
.display-options {
  margin: 10px 20px 14px;
}
.option-tabs {
  margin-top: 10px;
}
.display-options p {
  margin: 10px 0 0;
}
.mobile-factors,
.scroll-hint {
  display: none;
}
.factor-card {
  display: grid;
  gap: 12px;
  width: 100%;
  border: 1px solid #dfe9e6;
  border-radius: 10px;
  padding: 12px;
  background: white;
  color: inherit;
  text-align: left;
}
.factor-card:hover {
  border-color: #9fc9bc;
}
.card-heading,
.card-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
.card-heading > b {
  font-size: 14px;
  overflow-wrap: anywhere;
}
.card-heading .pill {
  flex-shrink: 0;
  min-width: auto;
}
.card-metrics {
  display: grid;
  grid-template-columns: 1.3fr 1fr 1fr;
  gap: 8px;
}
.card-metrics small,
.card-metrics b {
  display: block;
}
.card-metrics b {
  margin-top: 4px;
  font-size: 14px;
}
.card-footer small {
  margin: 0;
  font-size: 11px;
}
.card-footer > small:last-child {
  flex-shrink: 0;
}
@container (max-width:980px) {
  .lead {
    grid-template-columns: 1fr 1.4fr;
  }
  .basis {
    grid-column: 1 / -1;
  }
  .trend {
    max-width: 180px;
  }
  .strip small {
    margin-left: 0;
  }
}
@container (max-width:560px) {
  .lead {
    grid-template-columns: 1fr 1fr;
    padding: 14px 12px;
    gap: 12px;
  }
  h3 {
    margin-top: 6px;
    font-size: 15px;
  }
  .verdict {
    font-size: 20px;
  }
  .numbers {
    padding: 10px;
    gap: 8px;
  }
  .numbers b {
    font-size: 18px;
  }
  .basis {
    border-top: 1px solid #dcece6;
    padding-top: 8px;
  }
  .summary-method {
    margin-top: 3px;
  }

  .line,
  .strip {
    padding: 12px;
  }
  .tabs button {
    padding: 7px;
  }
  .diagnostics p {
    margin: 8px 12px;
  }
  .strip {
    gap: 7px;
  }
  .diagnostics > .line h2 {
    flex: 1;
    min-width: 120px;
  }
  .actions {
    width: 100%;
  }
  .actions .primary {
    flex: 1;
  }
  .display-options {
    margin-inline: 12px;
  }
  .mobile-factors {
    display: grid;
    gap: 10px;
    padding: 0 12px 12px;
  }
  .diagnosis-table.intelligent {
    display: none;
  }
  .scroll-hint {
    display: block;
  }
  .diagnosis-table :is(td, th):first-child {
    position: sticky;
    left: 0;
    z-index: 1;
    background: #f6f9f9;
    box-shadow: 2px 0 5px #17394210;
    padding-left: 12px;
  }
  .diagnosis-table td:first-child button {
    width: 110px;
  }
  .diagnosis-table td:first-child small {
    display: block;
    width: fit-content;
    margin: 4px 0 0;
  }
  .dialog-header h2 {
    flex: 1;
    font-size: 16px;
  }
  dialog :is(td, th) {
    padding-inline: 8px;
    font-size: 12px;
  }
  dialog :is(td, th):first-child {
    padding-left: 12px;
  }
  .segment-dates span {
    display: block;
  }
  .segment-dates span:nth-child(2) {
    display: none;
  }
}
</style>

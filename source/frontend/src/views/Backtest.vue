<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from "vue";
import PythonEditor from "../components/PythonEditor.vue";
import BacktestReport from "../components/BacktestReport.vue";
import { api, blank, factor, pct, states } from "../api/backtests";
import { jsonRequest } from "../api/http";
const previousTitle = document.title;
document.title = "策略回测 · StockFarm";
onUnmounted(() => {
  document.title = previousTitle;
});
const cap = ref<any>(),
  sdk = ref<any>(),
  library = ref<Record<string, { name: string }>>({}),
  templates = ref<{ name: string; code: string }[]>([]),
  strategies = ref<ReturnType<typeof blank>[]>([]),
  history = ref<any[]>([]),
  selected = ref(""),
  draft = ref(blank()),
  busy = ref(false),
  error = ref(""),
  message = ref(""),
  collapsed = ref(false);
const validation = ref<any>(null);
const savedDraft = ref("");
function draftState() {
  return JSON.stringify(draft.value);
}
function confirmDiscard() {
  return draftState() === savedDraft.value || confirm("当前策略有未保存的修改，确定切换并放弃这些修改吗？");
}
const form = computed(() => draft.value.config.form),
  u = computed(() => draft.value.config.universe),
  ex = computed(() => draft.value.config.execution),
  sel = computed(() => form.value.selection);
const keys = computed(() => Object.keys(library.value));
const ready = computed(
  () =>
    cap.value?.daily_ready &&
    keys.value.length &&
    cap.value.benchmarks.available.length,
);
const modal = ref<HTMLDialogElement>(),
  picks = ref<any>(),
  groups = ref<any[]>([]),
  gid = ref<number | null>(null),
  groupName = ref("今日选股"),
  mode = ref("append");
const costs = [
  ["initial_capital", "初始资金（元）"],
  ["commission_rate", "双边佣金率"],
  ["min_commission", "最低佣金（元）"],
  ["stamp_duty_rate", "卖出印花税率"],
  ["slippage_bps", "滑点（bps）"],
  ["lot_size", "每手股数"],
  ["timeout", "超时（秒）"],
] as const;
const indices: Record<string, string> = {
  "000300.SH": "沪深 300",
  "000905.SH": "中证 500",
  "000906.SH": "中证 800",
  "000852.SH": "中证 1000",
  "000001.SH": "上证指数",
  "000016.SH": "上证 50",
  "399001.SZ": "深证成指",
  "399006.SZ": "创业板指",
};
function dateText(n: number) {
  if (!n) return "";
  return String(n).replace(/^(....)(..)(..)$/, "$1-$2-$3");
}
function setDate(k: "start_date" | "end_date", event: Event) {
  ex.value[k] = Number(
    (event.target as HTMLInputElement).value.replaceAll("-", ""),
  );
}
async function action(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = message.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = String(e);
  } finally {
    busy.value = false;
  }
}
function fresh(force = false) {
  if (!force && savedDraft.value && !confirmDiscard()) return;
  const b = cap.value.benchmarks;
  draft.value = blank(
    keys.value[0],
    cap.value.ready_start || 0,
    cap.value.complete_through || 0,
    b.aligned.includes("000300.SH")
      ? "000300.SH"
      : b.aligned[0] || b.available[0],
  );
  history.value = [];
  selected.value = "";
  message.value = error.value = "";
  savedDraft.value = draftState();
}
async function refresh() {
  const id = draft.value.id;
  if (!id) return;
  try {
    const data = await api("/runs?strategy_id=" + id);
    if (id === draft.value.id) history.value = data.items;
  } catch (e) {
    error.value = String(e);
  }
}
async function open(item: ReturnType<typeof blank>) {
  if (!confirmDiscard()) return;
  draft.value = JSON.parse(JSON.stringify(item));
  draft.value.config.form ??= blank(keys.value[0]).config.form;
  selected.value = "";
  history.value = [];
  await refresh();
  selected.value = history.value[0]?.id || "";
  savedDraft.value = draftState();
}
onMounted(() =>
  action(async () => {
    const [caps, items, saved, examples, environment] = await Promise.all([
      jsonRequest<any>("/api/capabilities?summary=true", {}, 30000),
      api("/factors"),
      api("/strategies"),
      api("/templates"),
      api("/sdk"),
    ]);
    cap.value = caps;
    library.value = items;
    strategies.value = saved;
    templates.value = examples;
    sdk.value = environment;
    fresh();
    if (saved.length) await open(saved[0]);
  }),
);
function switchMode(mode: string) {
  draft.value.mode = mode;
  if (mode === "python" && !draft.value.code)
    draft.value.code = templates.value[0].code;
}
function template(e: Event) {
  const el = e.target as HTMLSelectElement;
  if (el.value) draft.value.code = templates.value[Number(el.value)].code;
  el.value = "";
}
function cleanForm() {
  const result = JSON.parse(JSON.stringify(form.value));
  for (const key of ["buffer_n", "max_industry_weight"])
    if (result.selection[key] === "") result.selection[key] = null;
  return result;
}
async function convert() {
  draft.value.code = (
    await api("/generate-code", {
      form: cleanForm(),
      rebalance: ex.value.rebalance,
    })
  ).code;
  if (draft.value.id) {
    draft.value.id = "";
    draft.value.name += " · Python";
    selected.value = "";
    history.value = [];
  }
  switchMode("python");
}
async function save() {
  const { id, name, code, mode, description, config } = draft.value;
  const payload = JSON.parse(JSON.stringify(config));
  payload.form = mode === "python" ? null : cleanForm();
  const result = await api(
    "/strategies" + (id ? "/" + id : ""),
    { name, code, mode, description, config: payload },
    id ? "PUT" : "POST",
  );
  draft.value.id = result.id;
  savedDraft.value = draftState();
  strategies.value = await api("/strategies");
  message.value = "策略已保存";
  return result.id;
}
async function run() {
  if (draft.value.mode === "python") {
    await validatePython();
    if (!validation.value?.valid) throw new Error(validation.value?.error || "Python 策略验证失败");
  }
  const strategy_id = await save();
  selected.value = (await api("/runs", { strategy_id })).run_id;
  await refresh();
}
async function validatePython() {
  validation.value = await api("/validate", { code: draft.value.code });
  if (!validation.value.valid) {
    const where = validation.value.line ? `（第 ${validation.value.line} 行，第 ${validation.value.column || 1} 列）` : "";
    throw new Error((validation.value.error || "策略验证失败") + where);
  }
  message.value = "策略语法与静态依赖检查通过";
}
async function today() {
  const id = await save();
  picks.value = await api("/strategies/" + id + "/picks", {});
  groups.value = (await jsonRequest<any[]>("/api/watchlists")).filter(
    (g) => g.code == null,
  );
  gid.value = null;
  mode.value = "append";
  modal.value?.showModal();
}
async function push() {
  const r = await api("/picks/push-watchlist", {
    group_id: gid.value,
    group_name: groupName.value,
    symbols: picks.value.picks.map((r: any) => r.symbol),
    mode: mode.value,
  });
  modal.value?.close();
  message.value = "自选分组已更新，共 " + r.count + " 只股票";
}
async function remove() {
  if (!confirm("删除当前策略？历史回测会保留。")) return;
  await api("/strategies/" + draft.value.id, undefined, "DELETE");
  strategies.value = await api("/strategies");
  fresh(true);
}
</script>
<template>
  <main class="bt">
    <div class="heading">
      <div>
        <h1>策略回测</h1>
        日频组合研究 · 收盘决策，下一交易日撮合
      </div>
      <button v-if="cap" @click="collapsed = !collapsed">
        {{ collapsed ? "展开" : "收起" }}策略库
      </button>
    </div>
    <p role="alert" v-if="error">{{ error }}</p>
    <template v-if="cap">
      <div v-if="!ready" class="notice">
        <span v-if="!cap.daily_ready"
          >日 K 尚未就绪，请在<a href="#/processes">进程管理</a>补齐行情。
        </span>
        <span v-if="!keys.length"
          >尚无已发布因子，前往<a href="#/factors">因子研究</a>计算并发布。
        </span>
        <span v-if="!cap.benchmarks.available.length"
          >请在<a href="#/processes">进程管理</a>运行每日增量以补齐宽基。</span
        >
      </div>
      <div class="workspace" :class="{ collapsed }">
        <section v-if="!collapsed" class="library">
          <div class="row">
            <h2>我的策略</h2>
            <button @click="fresh()" :disabled="busy">＋ 新建策略</button>
          </div>
          <button
            v-for="item in strategies"
            class="entry"
            :class="{ active: item.id === draft.id }"
            @click="action(() => open(item))"
          >
            {{ item.name }}
            <small>{{ item.mode === "form" ? "表单" : "Python" }}</small>
          </button>
          <p v-if="!strategies.length">保存后可在这里切换策略</p>
          <h2>历史回测</h2>
          <p v-if="!history.length">暂无回测记录</p>
          <button
            v-for="r in history"
            class="entry"
            :class="{ active: selected === r.id }"
            @click="selected = r.id"
          >
            <span>{{ new Date(r.started_at).toLocaleString() }}</span>
            <small>{{ states[r.state] }}</small>
            <div v-if="r.summary">
              年化 {{ pct(r.summary.annual_return) }} · 超额
              {{ pct(r.summary.excess_return) }}
            </div>
          </button>
        </section>
        <div class="body">
          <section>
            <div class="row">
              <input
                class="name"
                aria-label="策略名称"
                v-model="draft.name"
                maxlength="100"
              /><button
                v-for="m in ['form', 'python']"
                :class="{ active: draft.mode === m }"
                @click="switchMode(m)"
              >
                {{ m === "form" ? "多因子表单" : "Python" }}</button
              ><button v-if="draft.id" class="stop" @click="action(remove)">
                删除策略
              </button>
            </div>
            <template v-if="draft.mode === 'form'">
              <div class="row">
                <h2>因子合成</h2>
                <select v-model="form.combine_method" aria-label="合成方式">
                  <option value="equal">等权</option>
                  <option value="custom">自定义权重</option>
                  <option value="icir">滚动 ICIR</option></select
                ><label v-if="form.combine_method === 'icir'"
                  >窗口<input
                    type="number"
                    min="2"
                    v-model.number="form.window"
                /></label>
              </div>
              <div class="row" v-for="(f, i) in form.factors" :key="i">
                <select class="grow" aria-label="已发布因子" v-model="f.key">
                  <option v-if="!keys.length" value="">暂无已发布因子</option>
                  <option v-for="key in keys" :value="key">
                    {{ library[key].name }} · {{ key }}
                  </option>
                </select>
                <select v-model="f.direction" aria-label="因子方向">
                  <option :value="1">正向 +1</option>
                  <option :value="-1">反向 -1</option>
                  <option value="auto">自动</option>
                </select>
                <input
                  v-if="form.combine_method === 'custom'"
                  aria-label="权重"
                  type="number"
                  min="0"
                  v-model.number="f.weight"
                />
                <button
                  :disabled="form.factors.length === 1"
                  @click="form.factors.splice(i, 1)"
                >
                  移除
                </button>
              </div>
              <button
                :disabled="form.factors.length >= keys.length"
                @click="
                  form.factors.push(
                    factor(
                      keys.find((k) => !form.factors.some((f) => f.key === k))!,
                    ),
                  )
                "
              >
                ＋ 添加因子
              </button>
              <div class="fields">
                <label
                  >去极值<select v-model="form.preprocess.winsorize">
                    <option value="mad">MAD</option>
                    <option value="quantile">分位数</option>
                    <option value="none">关闭</option>
                  </select></label
                >
                <label
                  >中性化<select v-model="form.preprocess.neutralize">
                    <option value="none">关闭</option>
                    <option value="size">市值</option>
                    <option value="industry">行业</option>
                    <option value="industry_size">行业与市值</option>
                  </select></label
                >
                <label
                  >标准化<select v-model="form.preprocess.standardize">
                    <option value="zscore">Z-score</option>
                    <option value="rank">排名</option>
                    <option value="none">关闭</option>
                  </select></label
                >
                <label
                  >持仓权重<select v-model="sel.weighting">
                    <option value="equal">等权</option>
                    <option value="score">正打分</option>
                    <option value="inv_vol">波动率倒数</option>
                  </select></label
                >
                <label
                  >选股数量<input
                    type="number"
                    min="1"
                    max="500"
                    v-model.number="sel.top_n"
                /></label>
                <label
                  >缓冲排名<input
                    type="number"
                    placeholder="可选"
                    v-model.number="sel.buffer_n"
                /></label>
                <label
                  >单股上限（比例）<input
                    type="number"
                    min=".01"
                    max="1"
                    step=".01"
                    v-model.number="sel.max_single_weight"
                /></label>
                <label
                  >行业上限（比例）<input
                    type="number"
                    placeholder="可选"
                    min=".01"
                    max="1"
                    step=".01"
                    v-model.number="sel.max_industry_weight"
                /></label>
              </div>
              <p
                class="notice"
                v-if="
                  (sel.max_industry_weight ||
                    form.preprocess.neutralize.includes('industry')) &&
                  !cap.historical_industries.ready
                "
              >
                {{
                  cap.historical_industries.snapshot_available
                    ? "行业使用最新快照按季度兜底（非 PIT）"
                    : "请先导入行业数据"
                }}
              </p>
            </template>
            <template v-else>
              <div class="row">
                <select aria-label="加载模板" @change="template">
                  <option value="">加载示例模板</option>
                  <option v-for="(t, i) in templates" :value="i">
                    {{ t.name }}
                  </option></select
                ><small>仅运行可信的本地代码</small>
              </div>
              <div class="editor">
                <PythonEditor
                  v-model="draft.code"
                  :readonly="false"
                  :numpy="{}"
                  :operators="{}"
                  :factors="Object.fromEntries(Object.entries(library).map(([k, v]) => [k, v.name]))"
                  :benchmarks="indices"
                />
                <div class="row">
                  <button :disabled="busy" @click="action(validatePython)">验证策略</button>
                  <small v-if="sdk">Python {{ sdk.python }} · {{ sdk.modules.join("、") }} · {{ sdk.limits }}</small>
                  <small v-if="validation?.dynamic_dependencies">包含动态依赖，当前会采用完整历史兼容加载。</small>
                </div>
                <details>
                  <summary>ctx API 速查</summary>
                  <p>
                    on_bar 每日运行。返回 None 时，调仓日继续调用
                    on_rebalance。返回 {} 清仓。
                  </p>
                  <code
                    >ctx.date<br />ctx.is_rebalance_day<br />ctx.universe<br />ctx.factor(key).rank()<br />ctx.factor_history(key,
                    20)<br />ctx.price("adj_close", 20)<br />ctx.market_cap()<br />ctx.industry()<br />ctx.benchmark_ma()<br />ctx.positions<br />ctx.cash_weight<br />ctx.equity<br />ctx.select_top(score,
                    20)<br />ctx.log("信号")</code
                  >
                </details>
              </div>
            </template>
            <details v-if="draft.mode === 'python'" class="sdk-docs">
              <summary>策略数据需求声明</summary>
              <p>history_days 会保留信号日之前声明范围内的历史。动态依赖也应列入声明。</p>
              <pre>STRATEGY_REQUIREMENTS = {
    "factors": ["momentum"], "history_days": 252,
    "market_cap": False, "industries": []
}</pre>
            </details>
            <h2>选股域与调仓</h2>
            <div class="fields">
              <label
                >选股域<select v-model="u.kind">
                  <option value="all">沪深全 A</option>
                  <option value="index">历史指数成分</option>
                  <option value="market_cap">动态市值</option>
                </select></label
              >
              <label v-if="u.kind === 'index'"
                >成分池<select v-model="u.index_symbol">
                  <option
                    v-for="k in Object.keys(indices).slice(0, 4)"
                    :value="k"
                  >
                    {{ indices[k] }}
                  </option>
                </select></label
              >
              <template v-if="u.kind === 'market_cap'"
                ><label
                  >市值口径<select v-model="u.field">
                    <option value="circ_mv">流通市值</option>
                    <option value="total_mv">总市值</option>
                  </select></label
                ><label
                  >排名从<input
                    type="number"
                    v-model.number="u.rank_start" /></label
                ><label
                  >排名至<input
                    type="number"
                    v-model.number="u.rank_end" /></label
              ></template>
              <label
                >调仓周期<select v-model="ex.rebalance">
                  <option value="daily">每日</option>
                  <option value="weekly">每周首日</option>
                  <option value="monthly">每月首日</option>
                  <option value="every_n">每 N 日</option>
                </select></label
              >
              <label v-if="ex.rebalance === 'every_n'"
                >交易日间隔<input type="number" v-model.number="ex.rebalance_n"
              /></label>
              <label v-for="k in ['start_date', 'end_date'] as const"
                >{{ k === "start_date" ? "开始日期" : "结束日期"
                }}<input
                  type="date"
                  :value="dateText(ex[k])"
                  :min="dateText(cap.ready_start || 0)"
                  :max="dateText(cap.complete_through || 0)"
                  @change="setDate(k, $event)"
              /></label>
              <label
                >最低上市天数<input
                  type="number"
                  v-model.number="u.exclude_new_days" /></label
              ><label
                >最低成交额（元）<input
                  type="number"
                  v-model.number="u.min_amount"
              /></label>
              <label
                >基准指数<select v-model="ex.benchmark">
                  <option v-for="k in cap.benchmarks.available" :value="k">
                    {{ indices[k] }}
                  </option>
                </select></label
              >
              <label
                ><span
                  ><input type="checkbox" v-model="u.exclude_st" /> 排除
                  ST</span
                ></label
              >
            </div>
            <details>
              <summary>
                A 股执行参数 ·
                {{
                  ex.frictionless
                    ? "无摩擦理论对照"
                    : ex.price_mode === "open"
                      ? "次日开盘成交"
                      : "次日收盘成交"
                }}
              </summary>
              <div class="fields">
                <label
                  >撮合时点<select v-model="ex.price_mode">
                    <option value="open">开盘</option>
                    <option value="close">收盘</option>
                  </select></label
                >
                <label
                  >涨停剩余资金<select v-model="ex.unfilled_cash_policy">
                    <option value="cash">留现金</option>
                    <option value="redistribute">重分配</option>
                    <option value="backfill_next">按排名候补</option>
                  </select></label
                >
                <label v-for="[key, title] in costs"
                  >{{ title
                  }}<input
                    type="number"
                    min="0"
                    step="any"
                    v-model.number="ex[key]"
                /></label>
              </div>
              <div class="row">
                <label
                  ><input
                    type="checkbox"
                    v-model="ex.strict_one_word"
                  />仅一字板限制</label
                ><label
                  ><input
                    type="checkbox"
                    v-model="ex.frictionless"
                  />无摩擦理论对照</label
                >
              </div>
            </details>
            <div class="row actions">
              <button
                class="primary"
                :disabled="!ready || busy"
                @click="action(run)"
              >
                运行回测</button
              ><button
                :disabled="busy || (!keys.length && draft.mode === 'form')"
                @click="
                  action(async () => {
                    await save();
                  })
                "
              >
                保存策略</button
              ><button
                v-if="draft.mode === 'form'"
                :disabled="busy || !keys.length"
                @click="action(convert)"
              >
                转为 Python 策略</button
              ><button :disabled="busy || !ready" @click="action(today)">
                今日选股</button
              ><small>{{ busy ? "处理中…" : message }}</small>
            </div>
          </section>
          <BacktestReport
            v-if="selected"
            :key="selected"
            :id="selected"
            @done="refresh"
          />
        </div>
      </div>
    </template>
    <dialog ref="modal">
      <template v-if="picks">
        <div class="row">
          <h2>今日选股清单 · {{ picks.as_of }}</h2>
          <button @click="modal?.close()">关闭</button>
        </div>
        <p v-for="w in picks.warnings" class="notice">{{ w }}</p>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th
                  v-for="name in [
                    '股票',
                    '目标权重',
                    '得分',
                    '行业',
                    '流通市值（亿）',
                    '收盘',
                    '涨跌幅',
                    '交易提醒',
                  ]"
                >
                  {{ name }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in picks.picks">
                <td>{{ r.name }} {{ r.symbol }}</td>
                <td>{{ pct(r.target_weight) }}</td>
                <td>{{ r.score?.toFixed(3) ?? "—" }}</td>
                <td>{{ r.industry || "—" }}</td>
                <td>{{ r.circ_mv ? (r.circ_mv / 1e8).toFixed(2) : "—" }}</td>
                <td>{{ r.close }}</td>
                <td>{{ pct(r.pct_chg) }}</td>
                <td>{{ r.tradeable_hint || "—" }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!picks.picks.length">本期没有入选股票</p>
        <details>
          <summary>剔除明细（最多 50 条）</summary>
          <div v-for="r in picks.filtered_out">
            {{ r.symbol }} · {{ r.reason }}
          </div>
        </details>
        <div class="row">
          <select aria-label="自选分组" v-model="gid">
            <option :value="null">按名称推送</option>
            <option v-for="g in groups" :value="g.id">
              {{ g.name }}
            </option></select
          ><input
            v-if="gid === null"
            placeholder="自定义分组名"
            v-model="groupName"
          /><select aria-label="推送方式" v-model="mode">
            <option value="append">追加去重</option>
            <option value="replace">覆盖成员</option></select
          ><button
            class="primary"
            :disabled="busy || !picks.picks.length"
            @click="action(push)"
          >
            一键推送至自选股
          </button>
        </div>
        <p role="alert" v-if="error">{{ error }}</p>
      </template>
    </dialog>
  </main>
</template>
<style>
.bt {
  min-width: 0;
  padding: 0 clamp(12px, 2vw, 32px) 36px;
  max-width: 1600px;
  width: 100%;
  margin: auto;
  margin-top: 0;
}
.bt .workspace {
  display: grid;
  grid-template-columns: 218px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
.bt .workspace.collapsed {
  grid-template-columns: minmax(0, 1fr);
}
.bt section {
  padding: 18px;
  min-width: 0;
  margin-bottom: 16px;
}
.bt .body,
.bt .grow,
.bt .editor > * {
  min-width: 0;
}
.bt .grow,
.bt .name {
  flex: 1;
}
.bt .name {
  font-weight: 600;
  font-size: 16px;
  min-width: 140px;
}
.bt h2 {
  font-size: 15px;
  margin: 12px 0;
}
.bt .row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0;
}
.bt .row h2 {
  margin: 0 auto 0 0;
}
.bt .row + .fields,
.bt .fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
  gap: 12px;
  margin: 14px 0;
}
.bt label {
  color: #5e747b;
  font-size: 13px;
}
.bt .fields label {
  display: grid;
  gap: 4px;
  align-items: center;
  min-width: 0;
}
.bt :is(select, input:not([type="checkbox"])) {
  min-width: 0;
  max-width: 100%;
  color: #203f43;
  border: 1px solid #d5e1df;
  background: white;
  border-radius: 7px;
  padding: 7px 9px;
  font: inherit;
  height: 37px;
}
.bt .fields :is(input:not([type="checkbox"]), select) {
  width: 100%;
}
.bt .row input[type="number"] {
  width: 94px;
}
.bt input[type="checkbox"] {
  accent-color: #08775f;
}
.bt button {
  padding: 7px 10px;
  border-radius: 7px;
  font-size: 13px;
}
.bt button.active {
  background: #e0f4ee;
  color: #09634f;
}
.bt .primary {
  padding: 10px 18px;
}
.bt .entry {
  display: block;
  width: 100%;
  text-align: left;
  color: #405d64;
  overflow-wrap: anywhere;
}
.bt .entry small {
  font-size: 11px;
  background: #f0f5f5;
  border-radius: 5px;
  padding: 2px 4px;
}
.bt .entry div,
.bt .library p {
  font-size: 12px;
  color: #70858c;
}
.bt .library {
  padding: 12px;
  max-height: 80vh;
  overflow: auto;
}
.bt .actions {
  border-top: 1px solid #e5eceb;
  padding-top: 14px;
  margin: 15px 0 0;
}
.bt details {
  margin: 12px 0;
}
.bt summary {
  cursor: pointer;
  color: #326459;
  font-weight: 550;
}
.bt .editor {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
}
.bt .editor .python {
  flex: 1 1 320px;
}
.bt .editor details[open] {
  width: 220px;
  max-width: 100%;
}
.bt .editor details {
  font-size: 13px;
}
.bt .notice {
  padding: 12px 16px;
  background: #fff6e1;
  color: #895821;
  border-radius: 9px;
  margin-bottom: 14px;
}
.bt a {
  color: #08775f;
}
.bt [role="alert"] {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.bt table {
  min-width: max-content;
}
.bt td,
.bt th {
  padding: 10px 13px;
}
.bt dialog {
  border: none;
  border-radius: 14px;
  width: min(940px, 94vw);
  max-height: 90dvh;
  color: inherit;
  padding: 20px;
}
.bt dialog::backdrop {
  background: #132d3566;
}
.bt dialog .scroll {
  max-height: 45vh;
}
@media (max-width: 1000px) {
  .bt .workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .bt .library {
    max-height: 200px;
  }
}
@media (max-width: 520px) {
  .bt section {
    padding: 12px;
  }
  .bt .fields,
  .bt .row + .fields {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .bt .fields input {
    font-size: 12px !important;
  }
  .bt .heading {
    flex-wrap: wrap;
  }
  .bt .row {
    gap: 5px;
  }
  .bt .grow {
    flex-basis: 100%;
  }
  .bt dialog {
    padding: 12px;
  }
}
</style>

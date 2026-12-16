<script setup lang="ts">
import { parseLibrary } from "../api/library";
import { ApiError, requestKey } from "../api/http";
import OperatorPicker from "../components/OperatorPicker.vue";
import OptionPicker, { type PickerOption } from "../components/OptionPicker.vue";
import FormulaEditor from "../components/FormulaEditor.vue";
import { defineAsyncComponent } from "vue";
const PythonEditor = defineAsyncComponent(
  () => import("../components/PythonEditor.vue"),
);

import FactorMeter from "../components/FactorMeter.vue";
import FactorBenchmark from "../components/FactorBenchmark.vue";
import ReferenceList from "../components/ReferenceList.vue";
import VersionPicker from "../components/VersionPicker.vue";
import TopologyGraph from "../components/TopologyGraph.vue";
import { topology, type Topology } from "../api/factors";
import {
  bytes,
  factorStatus,
  request,
  type FactorStatus,
  type Run,
} from "../api/processes";
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import {
  factors,
  type Version,
  type Readiness,
  type Validation,
  type FactorResult,
  type FactorCatalog,
  type FactorDetail,
  type LibraryDocument,
  type LibraryImportResult,
  type LibraryEntry,
  type OperatorDebugResult,
} from "../api/factors";

const examples = ref<string[][]>([]);

const exampleOptions = computed<PickerOption[]>(() =>
  examples.value.map(([id, title, expr]) => ({
    value: id,
    label: title,
    tag: id === "ma_5" || id === "ma_20" ? "仅研究" : undefined,
    hint: expr,
  })),
);

function fillExample(value: string | number) {
  const example = examples.value.find(([id]) => id === String(value));
  if (example) [key.value, name.value, formula.value] = example;
}

const status = ref<Readiness>();
const versions = ref<Version[]>([]);
const selected = ref("");
const current = computed(() =>
  versions.value.find((v) => v.id === selected.value),
);
const search = ref("");
const archived = ref(false);
const libraryField = ref(false);
const derived = ref(false);
const isField = (id: string) => id.startsWith("field_");
const latest = computed(() =>
  versions.value.filter(
    (v, i, all) => all.findIndex((o) => o.key === v.key) === i,
  ),
);
const list = computed(() =>
  latest.value.filter(
    (v) =>
      isField(v.key) === libraryField.value &&
      !!v.archived === archived.value &&
      (v.key + v.name).toLowerCase().includes(search.value.toLowerCase()),
  ),
);
const targets = computed(() =>
  latest.value.filter(
    (v) =>
      current.value &&
      !v.archived &&
      v.bindings[current.value.key] &&
      v.bindings[current.value.key] !== current.value.default_version_id,
  ),
);
const name = ref("20 日动量"),
  key = ref("momentum_20"),
  formula = ref("RET(adj_close, 20)"),
  auto = ref(true);
const editing = ref(true),
  busy = ref(false),
  error = ref(""),
  notice = ref(""),
  benchmarkOpen = ref(false);
const report = ref<Validation>(),
  syntax = ref(""),
  formulaError = ref<{ message: string; start: number; end: number } | null>(null);
const mode = ref<"market" | "series">("market"),
  ticker = ref("600000.SH"),
  day = ref(""),
  start = ref(""),
  end = ref("");
const result = ref<FactorResult>(),
  graph = ref<Topology>(),
  offset = ref(0),
  formulaEditor = ref<InstanceType<typeof FormulaEditor>>();
const pageSize = 50;
const active = (v: Version) =>
  ["running", "queued", "blocked", "committing"].includes(v.state);
const labels: Record<string, string> = {
  running: "计算中",
  queued: "排队中",
  committing: "发布中",
  blocked: "等待上游",
  failed: "失败",
  cancelled: "已取消",
  succeeded: "已发布",
};
const groups: Record<string, Record<string, string>> = {
  行情: {
    open: "开盘价（元）",
    high: "最高价（元）",
    low: "最低价（元）",
    close: "收盘价（元）",
    prev_close: "昨收价（元）",
    pct_chg: "涨跌幅（小数）",
    is_st: "ST 标记（1 为是）",
  },
  后复权: {
    adj_open: "后复权开盘价",
    adj_high: "后复权最高价",
    adj_low: "后复权最低价",
    adj_close: "后复权收盘价",
  },
  量能: {
    volume: "成交量（股）",
    amount: "成交额（元）",
    turnover_rate: "换手率（小数）",
    turnover_rate_f: "自由流通换手率（小数）",
    volume_ratio: "量比",
  },
  估值与分红: {
    pe: "市盈率",
    pe_ttm: "滚动市盈率",
    pb: "市净率",
    ps: "市销率",
    ps_ttm: "滚动市销率",
    pcf_ncf_ttm: "滚动市现率（净现金流）",
    dv_ratio: "股息率（小数）",
    dv_ttm: "滚动股息率（小数）",
  },
  股本与市值: {
    total_share: "总股本（股）",
    float_share: "流通股本（股）",
    free_share: "自由流通股本（股）",
    total_mv: "总市值（元）",
    circ_mv: "流通市值（元）",
  },
};
const group = ref("行情");
const templates = ref<string[][]>([]);
const factorSources = ref<Record<string, string>>({ academic: "学术因子", classic: "经典指标", custom: "自研因子" });
const operatorSources = ref<Record<string, string>>({ system: "系统算子", custom: "自定义算子" });
const sourceType = ref<"academic" | "classic" | "custom">("custom");
const libraryDialog = ref<HTMLDialogElement>();
const libraryInput = ref<HTMLInputElement>();
const libraryFile = ref<LibraryDocument>();
const libraryFilename = ref("");
const librarySize = ref(0);
const libraryDragging = ref(false);
const libraryMessage = ref("");
const libraryError = ref("");
const libraryBusy = ref(false);
let libraryReadSeq = 0;
function openLibrary() {
  libraryMessage.value = "";
  libraryError.value = "";
  libraryDragging.value = false;
  libraryDialog.value?.showModal();
}
function clearLibraryFile() {
  libraryReadSeq += 1;
  libraryFile.value = undefined;
  libraryFilename.value = "";
  librarySize.value = 0;
  libraryError.value = "";
  libraryMessage.value = "";
  if (libraryInput.value) libraryInput.value.value = "";
}
async function loadLibraryFile(file?: File) {
  const seq = ++libraryReadSeq;
  libraryFile.value = undefined;
  libraryError.value = "";
  libraryMessage.value = "";
  libraryFilename.value = file?.name ?? "";
  librarySize.value = file?.size ?? 0;
  if (!file) return;
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error("JSON 文件不能超过 2 MiB");
    const parsed = parseLibrary(await file.text());
    if (seq === libraryReadSeq) libraryFile.value = parsed;
  } catch (error) {
    if (seq === libraryReadSeq) {
      libraryError.value =
        error instanceof SyntaxError
          ? "JSON 格式错误，请检查文件"
          : (error as Error).message;
    }
  }
}
async function readLibrary(event: Event) {
  const input = event.target as HTMLInputElement;
  await loadLibraryFile(input.files?.[0]);
}
async function dropLibrary(event: DragEvent) {
  libraryDragging.value = false;
  if (libraryBusy.value) return;
  const file = event.dataTransfer?.files?.[0];
  if (!file) return;
  if (libraryInput.value) libraryInput.value.value = "";
  await loadLibraryFile(file);
}
async function libraryAction(action: "import" | "initialize" | "export" | "defaults") {
  if (libraryBusy.value) return;
  libraryBusy.value = true;
  libraryError.value = "";
  libraryMessage.value = "";
  try {
    if (action === "export" || action === "defaults") {
      const exported = await factors<LibraryDocument>(action === "export" ? "/library" : "/library/defaults");
      const url = URL.createObjectURL(new Blob([JSON.stringify(exported, null, 2) + "\n"], { type: "application/json" }));
      const link = window.document.createElement("a");
      link.href = url;
      link.download = action === "export" ? "stockfarm-library.json" : "stockfarm-default-library.json";
      window.document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      libraryMessage.value = "JSON 已导出";
    } else {
      if (action === "import" && !libraryFile.value) throw new Error("请先选择 JSON 文件");
      const result = await factors<LibraryImportResult>(`/library/${action}`, "POST", action === "import" ? libraryFile.value : undefined);
      await Promise.all([refresh(), loadOps()]);
      libraryMessage.value = `已导入 ${result.imported} 个因子或字段、${result.operators} 个自定义算子，跳过 ${result.skipped.length} 个已有定义。行情就绪后执行计算。`;
      notice.value = libraryMessage.value;
    }
  } catch (error) {
    libraryError.value = (error as Error).message;
  } finally {
    libraryBusy.value = false;
  }
}

const templateOptions = computed<PickerOption[]>(() =>
  templates.value.map(([id, title, expr]) => ({
    value: id,
    label: title,
    hint: expr,
  })),
);

const sourceOptions = computed<PickerOption[]>(() =>
  Object.entries(factorSources.value).map(([id, label]) => ({
    value: id,
    label,
  })),
);

function applyTemplate(value: string | number) {
  const rule = templates.value.find(([id]) => id === String(value));
  if (!rule) return;
  if (
    (formula.value || name.value || key.value !== "field_") &&
    !confirm("用模板替换当前草稿？")
  )
    return;
  key.value = "field_" + rule[0];
  name.value = rule[1];
  formula.value = rule[2];
}
type Rule = { source: string; params: string[]; label: string };
const custom = ref<Record<string, Rule>>({});
const builtins = ref<Record<string, Rule & { kind: string }>>({});
const referenceCatalog = ref<FactorCatalog>({
  references: {},
  operator_references: {},
});
const factorReferences = ref<Version[]>([]);
const selectedSymbol = ref("");
const symbolDialog = ref<HTMLDialogElement>();
const referenceFactors = computed(() => [
  ...new Map(factorReferences.value.map((v) => [v.key, v])).values(),
]);
const symbolReferences = computed(
  () => referenceCatalog.value.references?.[selectedSymbol.value] ?? [],
);
const selectedOperatorReferences = computed(
  () =>
    referenceCatalog.value.operator_references?.[
      selectedOp.value.toLowerCase()
    ] ?? [],
);
const ops = computed(() =>
  Object.fromEntries(
    Object.entries(builtins.value).map(([id, r]) => [
      id.toUpperCase(),
      r.label,
    ]),
  ),
);
const selectedSystem = computed(
  () => builtins.value[selectedOp.value.toLowerCase()],
);
const categories: Record<string, string> = {
  point: "数学",
  cross: "截面",
  ref: "历史引用",
  lag: "历史差分",
  pair: "双序列统计",
  rolling: "滚动窗口",
};
const manager = ref<HTMLDialogElement>();
const selectedOp = ref(""),
  code = ref(""),
  description = ref(""),
  message = ref("");
const readonlyOp = computed(() => Object.hasOwn(ops.value, selectedOp.value));
const allOps = computed(
  () =>
    Object.fromEntries([
      ...Object.entries(ops.value),
      ...Object.entries(custom.value).map(([k, v]) => [
        k.toUpperCase(),
        v.label,
      ]),
    ]) as Record<string, string>,
);
const numpy = ref<Record<string, number>>({});
const editorFields = computed(() => Object.assign({}, ...Object.values(groups)));
const editorFactors = computed(() => Object.fromEntries(latest.value.filter((v) => !v.archived).map((v) => [v.key, v.name])));
const editorOperators = computed(() => ({ ...allOps.value, ...Object.fromEntries(Object.keys(numpy.value).map((key) => [key, "NumPy 函数"])) }));
const editorSignatures = computed(() => Object.fromEntries([
  ...Object.entries(builtins.value).map(([key, rule]) => [key, rule.params]),
  ...Object.entries(custom.value).map(([key, rule]) => [key, rule.params]),
  ...Object.entries(numpy.value).map(([key, count]) => [key, Array.from({length: count}, (_, i) => i ? "y" : "x")]),
]));
async function loadOps() {
  const data = await factors<{
    examples: string[][];
    derived_fields: LibraryEntry[];
    factor_sources: Record<string, string>;
    operator_sources: Record<string, string>;
    custom?: Record<string, Rule>;
    system: typeof builtins.value;
    numpy: Record<string, number>;
    references: Record<string, string[]>;
    operator_references: Record<string, string[]>;
  }>("/catalog");
  examples.value = data.examples;
  templates.value = data.derived_fields.map((item) => [item.key.replace(/^field_/, ""), item.name, item.formula]);
  factorSources.value = data.factor_sources;
  operatorSources.value = data.operator_sources;
  custom.value = data.custom ?? {};
  builtins.value = data.system;
  numpy.value = data.numpy ?? {};
  referenceCatalog.value = data;
}
async function loadFactorReferences(key: string) {
  const data = await factors<FactorDetail>(`/${encodeURIComponent(key)}`);
  if (current.value?.key === key)
    factorReferences.value = data.references ?? data.dependents ?? [];
}
function selectOp(id: string) {
  selectedOp.value = id;
  const rule = custom.value[id.toLowerCase()];
  description.value = allOps.value[id] ?? "均线偏离度";
  code.value =
    rule?.source ??
    selectedSystem.value?.source ??
    "def bias(x, n):\n    average = MA(x, n)\n    return x / average - 1";
  message.value = "";
  debugResult.value = undefined;
  debugError.value = "";
}
const debugSymbol = ref("600000.SH");
const debugField1 = ref("adj_close");
const debugField2 = ref("volume");
const debugWindow = ref(20);
const debugLimit = ref<0 | 250 | 750>(0);
const debuggingOp = ref(false);
const debugResult = ref<OperatorDebugResult>();
const debugError = ref("");
const debugLimitOptions: PickerOption[] = [
  { value: 0, label: "全部历史", tag: "全量" },
  { value: 250, label: "最近 1 年（250 日）" },
  { value: 750, label: "最近 3 年（750 日）" },
];
const debugFieldOptions = computed<PickerOption[]>(() =>
  [
    "adj_close",
    "adj_open",
    "adj_high",
    "adj_low",
    "close",
    "volume",
    "amount",
    "turnover_rate",
    "pct_chg",
    "pe_ttm",
    "pb",
  ].map((f) => ({
    value: f,
    label: editorFields.value[f] ?? f,
    hint: f,
  })),
);
const debugParams = computed<string[]>(() => {
  if (readonlyOp.value && selectedSystem.value) {
    return selectedSystem.value.params;
  }
  const matched = code.value.match(/^\s*def\s+[A-Za-z_]\w*\s*\(([^)]*)\)/m);
  if (matched) {
    const list = matched[1]
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    if (list.length) return list;
  }
  return ["x", "n"];
});
const debugSeriesParams = computed(() =>
  debugParams.value.filter((p) => p !== "n").slice(0, 2),
);
const debugHasWindow = computed(() => debugParams.value.includes("n"));
function fmtMs(ms: number) {
  if (ms >= 1000) return (ms / 1000).toFixed(2) + " s";
  if (ms >= 10) return ms.toFixed(1) + " ms";
  return ms.toFixed(2) + " ms";
}
function fmtRate(v: number) {
  if (v >= 1_000_000) return (v / 1_000_000).toFixed(2) + "M";
  if (v >= 1_000) return (v / 1_000).toFixed(1) + "k";
  return v.toFixed(0);
}
function fmtVal(v: number | null) {
  if (v == null || !Number.isFinite(v)) return "—";
  const abs = Math.abs(v);
  if (abs >= 1e6 || (abs > 0 && abs < 1e-4)) return v.toExponential(3);
  return v.toFixed(4);
}
async function runOpDebug() {
  if (debuggingOp.value) return;
  const symbol = debugSymbol.value.trim().toUpperCase();
  if (!symbol) {
    debugError.value = "请输入股票代码，例如 600000.SH";
    return;
  }
  debugSymbol.value = symbol;
  const win = Math.max(1, Math.min(1250, Math.round(debugWindow.value || 20)));
  debugWindow.value = win;
  const fields = debugSeriesParams.value.map((_, i) =>
    i === 0 ? debugField1.value : debugField2.value,
  );
  debuggingOp.value = true;
  debugError.value = "";
  try {
    debugResult.value = await factors<OperatorDebugResult>(
      "/catalog/operators/debug",
      "POST",
      {
        symbol,
        operator: readonlyOp.value ? selectedOp.value : undefined,
        source: readonlyOp.value ? undefined : code.value,
        fields,
        window: win,
        limit_days: debugLimit.value,
      },
    );
  } catch (e) {
    debugResult.value = undefined;
    debugError.value = (e as Error).message;
  } finally {
    debuggingOp.value = false;
  }
}
function copyOp() {
  const id = selectedOp.value;
  const args = selectedSystem.value.params.join(", ");
  const label = description.value;
  selectOp("");
  description.value = label + "副本";
  code.value =
    "def my_" +
    id.toLowerCase() +
    "(" +
    args +
    "):\n    return " +
    id +
    "(" +
    args +
    ")";
}
async function openOps() {
  await loadOps();
  selectOp("MA");
  manager.value?.showModal();
}
const savingOp = ref(false);
async function saveOp() {
  if (savingOp.value) return;
  savingOp.value = true;
  try {
    const id = await factors<string>("/catalog/operators", "POST", {
      source: code.value,
      label: description.value.trim(),
      base: custom.value[selectedOp.value.toLowerCase()]?.source,
    });
    await loadOps();
    selectOp(id.toUpperCase());
    message.value = "已保存，可在算子目录插入";
  } catch (e) {
    message.value = (e as Error).message;
  } finally {
    savingOp.value = false;
  }
}
const directory = ref<"字段" | "衍生字段" | "算子" | "因子">("字段");
const entries = computed(() =>
  directory.value === "字段"
    ? groups[group.value]
    : directory.value === "算子"
      ? allOps.value
      : Object.fromEntries(
          latest.value
            .filter(
              (v) =>
                isField(v.key) === (directory.value === "衍生字段") &&
                v.default_version_id &&
                !v.archived &&
                v.key !== key.value,
            )
            .map((v) => [v.key, v.name]),
        ),
);
const formatDate = (date: number | null | undefined) =>
  date ? String(date).replace(/^(....)(..)(..)$/, "$1-$2-$3") : "—";
const toNumber = (d: string) => (d ? Number(d.replaceAll("-", "")) : undefined);
const coverage = computed(() => result.value?.coverage.at(-1));
const chart = computed(() => {
  const rows = result.value?.items ?? [];
  const nums = rows.flatMap((r) => (r.value === null ? [] : [r.value]));
  if (!nums.length) return { path: "", dots: [] as { x: number; y: number }[] };
  const low = Math.min(...nums),
    high = Math.max(...nums);
  const coords = rows.map((r, i) =>
    r.value === null
      ? null
      : {
          x: rows.length === 1 ? 400 : (i * 800) / Math.max(1, rows.length - 1),
          y: high === low ? 60 : 110 - ((r.value - low) * 100) / (high - low),
        },
  );
  const path = coords
    .map((p, i) =>
      p ? (i && coords[i - 1] ? "L" : "M") + p.x + "," + p.y : "",
    )
    .join(" ");
  const dots = coords.filter(
    (p, i): p is { x: number; y: number } =>
      p !== null && !coords[i - 1] && !coords[i + 1],
  );
  return { path, dots };
});
let resultGeneration = 0;
const oldTitle = document.title;
let timer: number,
  debounce: number,
  generation = 0;
const progress = ref<Record<string, FactorStatus>>({});
function meter(v: Version) {
  return v.run_id && active(v) ? progress.value[v.run_id] : undefined;
}
async function refresh() {
  const [s, rows] = await Promise.all([
    factors<Readiness>("/readiness"),
    factors<{ items: Version[] }>(),
  ]);
  status.value = s;
  versions.value = rows.items;
  if (rows.items.some((v) => active(v) && v.run_id)) {
    const page = await request<{ items: Run[] }>(
      "processes/history?scope=active&limit=100",
    ).catch(() => ({ items: [] as Run[] }));
    progress.value = Object.fromEntries(
      page.items.map((r) => [r.id, factorStatus(r)]),
    );
  } else {
    progress.value = {};
  }
  if (!day.value) day.value = formatDate(s.latest_available).replace("—", "");
}
async function run(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await action();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function validate() {
  const g = ++generation;
  try {
    const data = await factors<Validation>("/validate", "POST", {
      key: key.value || null,
      formula: formula.value,
    });
    if (g === generation) {
      report.value = data;
      syntax.value = "";
      formulaError.value = null;
    }
    return data;
  } catch (e) {
    if (g === generation) {
      report.value = undefined;
      syntax.value = (e as Error).message;
      const detail = e instanceof ApiError ? e.detail : null;
      formulaError.value = detail && Number.isInteger(detail.start)
        ? { message: detail.message || (e as Error).message, start: detail.start!, end: detail.end ?? detail.start! + 1 }
        : null;
    }
    return null;
  }
}
watch([key, formula], () => {
  generation++;
  resultGeneration++;
  report.value = undefined;
  syntax.value = "";
  formulaError.value = null;
  result.value = undefined;
  clearTimeout(debounce);
  if (editing.value && formula.value)
    debounce = window.setTimeout(validate, 320);
});
watch([mode, ticker, day, start, end], () => {
  resultGeneration++;
  result.value = undefined;
  offset.value = 0;
});
function insert(token: string) {
  formulaEditor.value?.insertToken(token);
}
function edit(v?: Version, field = false) {
  libraryField.value = derived.value = v ? isField(v.key) : field;
  archived.value = !!v?.archived;
  search.value = "";
  directory.value = "字段";
  selected.value = v?.id ?? "";
  editing.value = true;
  name.value = v?.name ?? "";
  key.value = v?.key ?? (field ? "field_" : "");
  formula.value = v?.formula ?? "";
  auto.value = v ? !!v.auto_update : true;
  sourceType.value = v?.source_type ?? "custom";
  result.value = undefined;
  notice.value = "";
  error.value = "";
  report.value = undefined;
  syntax.value = "";
  clearTimeout(debounce);
  if (v) {
    void nextTick(() => {
      clearTimeout(debounce);
      void validate();
    });
  }
}
function parameters() {
  if (mode.value === "market") return { day: toNumber(day.value) };
  const symbol = ticker.value
    .toUpperCase()
    .trim()
    .replace(/^(\d{6})$/, (_, s) => s + (s.startsWith("6") ? ".SH" : ".SZ"));
  if (!symbol) throw new Error("请输入证券代码");
  return { symbol, start: toNumber(start.value), end: toNumber(end.value) };
}
async function query(next = 0, paging = false) {
  const request = ++resultGeneration;
  const v = current.value!;
  const params = new URLSearchParams({
    version_id: v.id,
    limit: String(pageSize),
    offset: String(next),
  });
  for (const [k, t] of Object.entries(parameters()))
    if (t) params.set(k, String(t));
  if (paging && result.value?.release_id)
    params.set("release_id", result.value.release_id);
  const response = await factors<FactorResult>(
    "/" + v.key + "/values?" + params,
  );
  if (
    request !== resultGeneration ||
    current.value?.id !== v.id ||
    editing.value
  )
    return;
  result.value = response;
  offset.value = next;
}
async function show(v: Version | undefined) {
  if (!v) return;
  graph.value = undefined;
  factorReferences.value = [];
  void loadFactorReferences(v.key).catch((e) => {
    error.value = String(e);
  });
  libraryField.value = derived.value = isField(v.key);
  editing.value = false;
  selected.value = v.id;
  result.value = undefined;
  offset.value = 0;
  error.value = "";
  if (v.current_release) await query();
}
async function loadTopology() {
  const v = current.value;
  if (!v) return;
  const data = await topology(v.key, v.id);
  if (current.value?.id === v.id) graph.value = data;
}
async function navigateTopology(key: string, id?: string) {
  const v =
    versions.value.find((v) => v.id === id) ??
    versions.value.find((v) => v.key === key);
  if (!v) throw new Error("依赖版本不存在，请刷新列表");
  await show(v);
  await loadTopology();
}
function referenceItems(keys: string[]) {
  return keys.map((key) => {
    const v = latest.value.find((v) => v.key === key);
    return {
      key,
      name: v?.name ?? key,
      kind: isField(key) ? "衍生字段" : "因子",
    };
  });
}
const symbolLabel = computed(
  () =>
    Object.values(groups).find((group) => selectedSymbol.value in group)?.[
      selectedSymbol.value
    ] ?? selectedSymbol.value,
);
function closeSymbolBackdrop(event: MouseEvent) {
  if (event.target !== symbolDialog.value) return;
  const box = symbolDialog.value.getBoundingClientRect();
  if (
    event.clientX < box.left ||
    event.clientX > box.right ||
    event.clientY < box.top ||
    event.clientY > box.bottom
  )
    symbolDialog.value.close();
}
function inspectSymbol(kind: string, key: string) {
  if (kind === "operator") {
    selectOp(key.toUpperCase());
    manager.value?.showModal();
  } else {
    selectedSymbol.value = key;
    symbolDialog.value?.showModal();
  }
}
function openReference(key: string) {
  const v = latest.value.find((v) => v.key === key);
  if (!v) return;
  manager.value?.close();
  symbolDialog.value?.close();
  void run(() => show(v));
}
async function tryFormula() {
  if (!(await validate())) return;
  const request = ++resultGeneration;
  result.value = undefined;
  const response = await factors<FactorResult>("/preview", "POST", {
    key: key.value || null,
    formula: formula.value,
    ...parameters(),
  });
  if (request === resultGeneration) result.value = response;
}
let submitted = "",
  token = "";
async function save() {
  if (isField(key.value) !== derived.value || key.value === "field_")
    throw new Error(
      "衍生字段标识须以 field_ 开头并填写后缀，普通因子不能使用此前缀",
    );
  const info = await validate();
  if (!info) return;
  const v = current.value;
  const payload = {
    name: name.value.trim(),
    key: key.value,
    formula: formula.value,
    bindings: info.bindings,
    auto_update: auto.value,
    source_type: sourceType.value,
    base: v?.id,
  };
  const serialized = JSON.stringify(payload);
  if (serialized !== submitted) {
    submitted = serialized;
    token = requestKey();
  }
  const job = await factors<{ version_id: string }>(
    v ? "/" + v.key + "/versions" : "",
    "POST",
    payload,
    token,
  );
  await refresh();
  const created = versions.value.find((x) => x.id === job.version_id);
  if (created) await show(created);
  notice.value = "已登记计算任务，可在进程管理中查看进度。";
}
async function cleanup() {
  const preview = await factors<{
    bytes: number;
    releases: number;
    files: number;
  }>("/maintenance/gc", "POST");
  if (!preview.bytes && !preview.releases && !preview.files) {
    notice.value = "暂无可回收的过期结果或待删文件。";
    return;
  }
  const mb = (preview.bytes / 1048576).toFixed(2);
  if (
    !confirm(
      `预计清理 ${preview.releases} 个过期发布、${preview.files} 个待删文件，约 ${mb} MB，确认执行？`,
    )
  )
    return;
  const done = await factors<{
    bytes: number;
    releases: number;
    files: number;
  }>("/maintenance/gc?execute=true", "POST");
  await refresh();
  notice.value = `已回收 ${done.releases} 个过期发布与 ${done.files} 个文件（约 ${(done.bytes / 1048576).toFixed(2)} MB）。`;
}
async function command(path: string, method: string, body?: unknown) {
  await factors(path, method, body);
  await refresh();
  if (!current.value) edit(undefined, derived.value);
}
async function remove(v: Version) {
  const all = v.id === v.default_version_id || !v.default_version_id;
  if (
    confirm(
      all
        ? "删除 " + v.name + " 和全部版本的计算结果？"
        : "删除此版本及其计算结果？",
    )
  )
    await command("/" + v.key + (all ? "" : "/versions/" + v.id), "DELETE");
}
let alive = true;
function schedulePoll() {
  const interval =
    versions.value.some(active) || status.value?.cache_warming
      ? 1000
      : status.value?.busy
        ? 3000
        : 15000;
  timer = window.setTimeout(async () => {
    if (!alive) return;
    if (!document.hidden && !busy.value) {
      const before = current.value?.current_release;
      try {
        await refresh();
        if (!alive) return;
        if (
          !editing.value &&
          (mode.value !== "series" || ticker.value.trim()) &&
          current.value?.current_release &&
          before !== current.value.current_release
        )
          await query();
      } catch (e) {
        error.value = (e as Error).message;
      }
    }
    if (alive) schedulePoll();
  }, interval);
}
onMounted(async () => {
  document.title = "因子研究 · StockFarm";
  await run(async () => {
    await Promise.all([refresh(), loadOps()]);
    if (list.value.length) await show(list.value[0]);
    else await validate();
  });
  if (alive) schedulePoll();
});
onUnmounted(() => {
  alive = false;
  document.title = oldTitle;
  clearTimeout(timer);
  clearTimeout(debounce);
});
</script>
<template>
  <main class="wrap research">
    <dialog ref="libraryDialog" class="library-dialog" @cancel="libraryBusy && $event.preventDefault()">
      <div class="row between"><h2>因子库 JSON</h2><button :disabled="libraryBusy" @click="libraryDialog?.close()">关闭</button></div>
      <p class="muted">导入因子、衍生字段和自定义算子。同名因子或字段保留已有定义，自定义算子同名且内容不同时会提示冲突。</p>
      <p class="muted">系统算子随应用发布。JSON 只记录参数和类型以检查兼容性，不会替换系统实现。计算结果和行情数据不包含在 JSON 中。</p>
      <div class="row library-actions">
        <button :disabled="libraryBusy" @click="libraryAction('export')">导出当前库</button>
        <button :disabled="libraryBusy" @click="libraryAction('defaults')">下载默认 JSON</button>
        <button :disabled="libraryBusy" @click="libraryAction('initialize')">初始化默认库</button>
      </div>
      <p class="muted">默认库包含 10 个因子和 10 个衍生字段，可重复初始化。缺少行情时先登记，行情就绪后计算。</p>
      <div class="library-upload">
        <span class="library-upload-title">导入 JSON 文件</span>
        <div
          class="library-dropzone"
          :class="{
            dragging: libraryDragging,
            loaded: !!libraryFile,
            invalid: !!libraryFilename && !!libraryError,
            disabled: libraryBusy,
          }"
          @dragenter.prevent="!libraryBusy && (libraryDragging = true)"
          @dragover.prevent="!libraryBusy && (libraryDragging = true)"
          @dragleave.self="libraryDragging = false"
          @drop.prevent="dropLibrary"
        >
          <input
            ref="libraryInput"
            class="library-file-input"
            type="file"
            accept=".json,application/json"
            aria-label="选择 JSON 文件"
            :disabled="libraryBusy"
            @change="readLibrary"
          />
          <button
            type="button"
            class="dropzone-trigger"
            :disabled="libraryBusy"
            @click="libraryInput?.click()"
          >
            <span class="dropzone-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="20" height="20" fill="none">
                <path
                  d="M12 16V4m0 0-4 4m4-4 4 4M4 17v1a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-1"
                  stroke="currentColor"
                  stroke-width="1.8"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
            </span>
            <span class="dropzone-copy">
              <strong v-if="libraryFilename">{{ libraryFilename }}</strong>
              <strong v-else>点击选择或拖拽 JSON 文件到此处</strong>
              <span class="dropzone-hint">
                <template v-if="libraryFilename">
                  {{ bytes(librarySize) }} ·
                  {{
                    libraryFile
                      ? "已校验就绪，点击下方按钮导入"
                      : libraryError
                        ? "校验未通过，点击重新选择"
                        : "正在解析…"
                  }}
                </template>
                <template v-else>支持 .json 格式，大小不超过 2 MiB</template>
              </span>
            </span>
            <span class="dropzone-cta">
              {{ libraryFilename ? "更换文件" : "选择文件" }}
            </span>
          </button>
          <button
            v-if="libraryFilename"
            type="button"
            class="dropzone-clear"
            aria-label="清除已选文件"
            :disabled="libraryBusy"
            @click="clearLibraryFile"
          >
            ×
          </button>
        </div>
      </div>
      <section v-if="libraryFile" class="library-preview">
        <strong>{{ libraryFilename }}</strong>
        <p>{{ libraryFile.factors.length }} 个因子 · {{ libraryFile.derived_fields.length }} 个衍生字段 · {{ libraryFile.operators.length }} 个算子</p>
        <div class="library-preview-list"><span v-for="item in [...libraryFile.factors, ...libraryFile.derived_fields]" :key="item.key">{{ item.name }} <code>{{ item.key }}</code></span></div>
        <button class="primary" :disabled="libraryBusy" @click="libraryAction('import')">导入所选 JSON</button>
      </section>
      <p v-if="libraryBusy" role="status">正在处理…</p>
      <p v-if="libraryError" role="alert">{{ libraryError }}</p>
      <p v-else-if="libraryMessage" role="status">{{ libraryMessage }}</p>
    </dialog>
    <dialog
      ref="symbolDialog"
      class="symbol-dialog"
      @click="closeSymbolBackdrop"
    >
      <div class="symbol-heading">
        <span class="symbol-icon" aria-hidden="true">F</span>
        <div>
          <span class="symbol-eyebrow">行情字段</span>
          <h2>{{ symbolLabel }}</h2>
        </div>
        <button
          class="dialog-close"
          aria-label="关闭字段详情"
          @click="symbolDialog?.close()"
        >
          ×
        </button>
      </div>
      <code class="symbol-key">{{ selectedSymbol }}</code>
      <ReferenceList
        :items="referenceItems(symbolReferences)"
        @select="openReference"
      />
    </dialog>
    <dialog ref="manager" class="op-manager">
      <div class="row between">
        <h2>算子管理</h2>
        <button @click="manager?.close()">关闭</button>
      </div>
      <div class="row">
        <OperatorPicker
          :items="allOps"
          :system="ops"
          :sources="operatorSources"
          :value="selectedOp"
          @select="selectOp"
        />
        <button @click="selectOp('')">＋ 自定义算子</button>
      </div>
      <label
        >说明<input v-model="description" :readonly="readonlyOp" maxlength="80"
      /></label>
      <p v-if="selectedSystem" class="muted">
        {{ categories[selectedSystem.kind] }} ·
        <code>{{ selectedOp }}({{ selectedSystem.params.join(", ") }})</code
        ><br v-if="['rolling', 'pair'].includes(selectedSystem.kind)" />{{
          ["rolling", "pair"].includes(selectedSystem.kind)
            ? "引擎先截取最近 n 个交易日，再将窗口传给函数。"
            : ""
        }}
      </p>
      <div class="code-title">
        {{ readonlyOp ? "系统算子 · 只读源码" : "Python 函数" }}
      </div>
      <PythonEditor
        v-if="code || selectedOp || manager?.open"
        :key="selectedOp"
        v-model="code"
        :readonly="readonlyOp"
        :operators="ops"
        :numpy="numpy"
      />
      <p v-if="!readonlyOp" class="muted">
        支持一至两个序列参数，可在末尾添加窗口
        n。可用局部变量、四则运算和系统算子。输入 np. 查看可用的 NumPy
        函数，最后一行用 return 返回结果。已注册版本保留展开结果。
      </p>
      <button v-else @click="copyOp">复制为自定义算子</button>
      <section class="op-debug" aria-label="算子单股调试与吞吐测算">
        <div class="op-debug-head">
          <div>
            <h3>单股历史调试 &amp; 吞吐测算</h3>
            <span class="muted">直接编译当前源码并在单股历史行情上试算（不保存修改）</span>
          </div>
        </div>
        <div class="op-debug-controls">
          <div class="op-debug-field">
            <span>股票</span>
            <input
              v-model.trim="debugSymbol"
              class="op-debug-symbol"
              placeholder="600000.SH"
              aria-label="调试股票代码"
              @keyup.enter="runOpDebug"
            />
          </div>
          <OptionPicker
            v-if="debugSeriesParams.length >= 1"
            :model-value="debugField1"
            :options="debugFieldOptions"
            :prefix="debugSeriesParams[0]"
            caption="选择第一个输入字段"
            @update:model-value="debugField1 = String($event)"
          />
          <OptionPicker
            v-if="debugSeriesParams.length >= 2"
            :model-value="debugField2"
            :options="debugFieldOptions"
            :prefix="debugSeriesParams[1]"
            caption="选择第二个输入字段"
            @update:model-value="debugField2 = String($event)"
          />
          <div v-if="debugHasWindow" class="op-debug-field">
            <span>n</span>
            <input
              v-model.number="debugWindow"
              type="number"
              min="1"
              max="1250"
              class="op-debug-window"
              aria-label="调试窗口长度"
            />
          </div>
          <OptionPicker
            :model-value="debugLimit"
            :options="debugLimitOptions"
            prefix="范围"
            caption="选择调试历史范围"
            @update:model-value="debugLimit = Number($event) as 0 | 250 | 750"
          />
          <button
            type="button"
            class="primary op-debug-run"
            :disabled="debuggingOp || status?.ready === false"
            @click="runOpDebug"
          >
            {{ debuggingOp ? "测算中…" : "运行调试" }}
          </button>
        </div>

        <p v-if="debugError" class="op-debug-error" role="alert">
          {{ debugError }}
        </p>

        <div v-if="debugResult" class="op-debug-out">
          <div class="op-debug-formula">
            <code>{{ debugResult.call }}</code>
            <template v-if="debugResult.expanded !== debugResult.call">
              <span class="muted">→</span>
              <code>{{ debugResult.expanded }}</code>
            </template>
            <span class="op-pill" :class="debugResult.cross ? 'warn' : 'ok'">
              {{
                debugResult.cross
                  ? `全市场截面 · ${debugResult.cache_hit ? "缓存命中" : "直读"}${debugResult.capped ? "（限近 250 日）" : ""}`
                  : "单股时序"
              }}
            </span>
          </div>

          <div class="op-debug-grid">
            <article class="op-stat">
              <div class="op-stat-label">求值耗时</div>
              <div class="op-stat-val">{{ fmtMs(debugResult.eval_ms) }}</div>
              <div class="op-stat-sub">
                读 {{ fmtMs(debugResult.read_ms) }} ·
                {{ debugResult.iterations }} 次均值
              </div>
            </article>
            <article class="op-stat">
              <div class="op-stat-label">计算吞吐</div>
              <div class="op-stat-val">
                {{ fmtRate(debugResult.days_per_sec) }} 日/s
              </div>
              <div class="op-stat-sub">
                {{ debugResult.kcells_per_sec }} k 单元/s ·
                {{ debugResult.eval_stocks }} 股
              </div>
            </article>
            <article class="op-stat">
              <div class="op-stat-label">历史覆盖</div>
              <div class="op-stat-val">
                {{ debugResult.valid_days }} / {{ debugResult.total_days }} 日
              </div>
              <div class="op-stat-sub">
                {{ formatDate(debugResult.first_date) }} ~
                {{ formatDate(debugResult.last_date) }} · 回看
                {{ debugResult.history }} 日
              </div>
            </article>
            <article class="op-stat">
              <div class="op-stat-label">数值分布</div>
              <div class="op-stat-val">
                {{
                  debugResult.stats
                    ? `均值 ${fmtVal(debugResult.stats.mean)}`
                    : "无有效值"
                }}
              </div>
              <div class="op-stat-sub">
                <template v-if="debugResult.stats">
                  [{{ fmtVal(debugResult.stats.min) }},
                  {{ fmtVal(debugResult.stats.max) }}] · σ
                  {{ fmtVal(debugResult.stats.std) }}
                </template>
                <template v-else>
                  {{
                    Object.entries(debugResult.reasons)
                      .map(([k, v]) => `${k} ${v}`)
                      .join(" · ") || "—"
                  }}
                </template>
              </div>
            </article>
          </div>

          <div v-if="debugResult.items.length" class="op-debug-table-wrap">
            <table class="op-debug-table">
              <thead>
                <tr>
                  <th>交易日</th>
                  <th class="num">输出值（{{ debugResult.symbol }}）</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in debugResult.items" :key="row.day">
                  <td>{{ formatDate(row.day) }}</td>
                  <td class="num">{{ fmtVal(row.value) }}</td>
                  <td>
                    <span
                      class="op-pill"
                      :class="row.reason ? 'warn' : 'ok'"
                      >{{ row.reason ?? "有效" }}</span
                    >
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </section>
      <ReferenceList
        v-if="selectedOp"
        :items="referenceItems(selectedOperatorReferences)"
        :unavailable="
          readonlyOp
            ? undefined
            : '历史版本只保存了自定义算子的展开结果，暂无独立调用记录。'
        "
        @select="openReference"
      />
      <p class="muted">来源 · {{ readonlyOp ? operatorSources.system : operatorSources.custom }}</p>
      <div class="op-actions">
        <button v-if="!readonlyOp" class="primary" @click="saveOp">
          保存算子
        </button>
        <span v-if="message" class="op-status" role="status">{{ message }}</span>
      </div>
    </dialog>
    <FactorBenchmark
      :open="benchmarkOpen"
      :ready="status?.ready"
      @close="benchmarkOpen = false"
    />
    <header class="heading">
      <div>
        <h1>因子研究</h1>
        沪深 A 股 · 日频 · 本地计算
      </div>
      <div class="row">
        <span
          v-if="status"
          class="badge"
          :class="{ succeeded: status.ready }"
          >{{
            status.ready
              ? "行情就绪至 " + formatDate(status.latest_available)
              : "行情待补齐"
          }}</span
        ><span
          v-if="status?.cache_warming"
          class="badge running"
          title="后台自动预热 8 个核心量价字段与复权乘数，遇新计算任务会自动让路"
          >自动预热缓存 {{ status.cache_warming.percent }}%<template
            v-if="status.cache_warming.total"
          >
            ({{ status.cache_warming.done }}/{{
              status.cache_warming.total
            }}
            月)</template
          ></span
        ><button
          class="outline"
          :disabled="busy"
          @click="benchmarkOpen = true"
        >
          性能基准</button
        ><button
          class="outline"
          :disabled="busy"
          @click="run(openOps)"
        >
          算子管理</button
        ><button class="outline" :disabled="busy" @click="openLibrary">JSON 导入导出</button
        ><button class="outline" :disabled="busy" @click="run(cleanup)">
          清理存储</button
        ><button
          class="outline"
          :disabled="busy"
          @click="edit(undefined, true)"
        >
          ＋ 新建衍生字段</button
        ><button class="primary" :disabled="busy" @click="edit()">
          ＋ 新建因子
        </button>
      </div>
    </header>
    <div v-if="status && !status.ready" class="warning">
      {{ status.message }}。{{
        status.gaps.length
          ? "缺少 " +
            status.gaps.length +
            " 天，首个缺口 " +
            formatDate(status.gaps[0])
          : "仍可编辑和校验公式。"
      }}
      <a href="#/daily">前往日 K 回补 →</a>
    </div>
    <div class="workspace">
      <section class="library">
        <div class="row tabs">
          <button
            v-for="field in [false, true]"
            :key="String(field)"
            :class="{ chosen: libraryField === field }"
            @click="
              libraryField = field;
              archived = false;
              search = '';
            "
          >
            {{ field ? "衍生字段" : "因子" }}
          </button>
        </div>
        <div class="row between">
          <h2>
            {{ libraryField ? "衍生字段库" : "因子库" }}
            <small>{{ list.length }}</small>
          </h2>
          <button @click="archived = !archived">
            {{ archived ? "返回全部" : "已归档" }}
          </button>
        </div>
        <input
          v-model="search"
          placeholder="搜索名称或标识"
          aria-label="搜索因子"
        />
        <p v-if="!list.length" class="muted">
          {{
            search
              ? "没有匹配的因子"
              : archived
                ? "没有归档因子"
                : libraryField
                  ? "暂无规则，点击新建衍生字段。"
                  : "注册后，因子会出现在这里。"
          }}
        </p>
        <button
          class="entry"
          v-for="v in list"
          :key="v.id"
          :disabled="busy"
          :class="{ selected: v.key === current?.key }"
          @click="run(() => show(v))"
        >
          <div class="entry-head">
            <span class="entry-name" :title="v.name">{{ v.name }}</span
            ><span class="badge" :class="v.state">{{
              v.stale && v.current_release && !active(v)
                ? "待更新"
                : labels[v.state]
            }}</span>
          </div>
          <div class="entry-meta">
            <span class="badge source-badge">{{
              factorSources[v.source_type ?? "custom"]
            }}</span>
            <code :title="v.key">{{ v.key }}</code>
          </div><FactorMeter
            v-if="meter(v)"
            :stage="meter(v)!.stage"
            :percent="meter(v)!.percent"
            :summary="meter(v)!.summary"
          />
          <div v-if="v.coverage" class="muted">
            {{ formatDate(v.last_date) }} · 有效 {{ v.coverage.valid }} /
            {{ v.coverage.expected }}
          </div>
        </button>
      </section>
      <div class="work">
        <section class="panel">
          <template v-if="editing">
            <div class="row between">
              <h2>
                {{
                  current
                    ? "发布新版本"
                    : derived
                      ? "新建衍生字段"
                      : "公式编辑器"
                }}
              </h2>
              <button v-if="current" @click="run(() => show(current!))">
                返回详情
              </button>
              <label v-else class="row"
                ><input
                  type="checkbox"
                  v-model="auto"
                />行情更新后自动计算</label
              >
            </div>
            <div class="editor-pickers">
              <OptionPicker
                v-if="!derived && !current"
                model-value=""
                :options="exampleOptions"
                prefix="常用公式"
                placeholder="选择后填入编辑器，确认后再注册"
                caption="填入常用公式"
                @update:model-value="fillExample"
              />
              <OptionPicker
                v-if="derived && !current"
                model-value=""
                :options="templateOptions"
                prefix="规则模板"
                placeholder="自定义，或选择模板填入公式"
                caption="填入衍生字段模板"
                @update:model-value="applyTemplate"
              />
              <OptionPicker
                :model-value="sourceType"
                :options="sourceOptions"
                prefix="来源"
                caption="选择因子来源"
                @update:model-value="
                  sourceType = String($event) as 'academic' | 'classic' | 'custom'
                "
              />
            </div>
            <div class="pair">
              <label
                >{{ derived ? "字段名称" : "因子名称"
                }}<input
                  v-model="name"
                  :disabled="!!current"
                  :placeholder="derived ? '例如 成交均价' : '例如 20 日动量'"
                  maxlength="80"
              /></label>
              <label
                >{{ derived ? "唯一标识（保留 field_ 前缀）" : "唯一标识"
                }}<input
                  v-model.trim="key"
                  :disabled="!!current"
                  placeholder="momentum_20"
                  maxlength="64"
              /></label>
            </div>
            <label
              >{{ derived ? "生产规则（发布后可在其他公式中引用）" : "计算公式"
              }}<FormulaEditor
                ref="formulaEditor"
                v-model="formula"
                :fields="editorFields"
                :factors="Object.fromEntries(latest.filter((v) => v.key !== key && !v.archived).map((v) => [v.key, v.name]))"
                :operators="editorOperators"
                :signatures="editorSignatures"
                :error="formulaError"
              />
            </label>
            <div class="muted feedback" :class="{ off: syntax }">
              {{
                syntax ||
                (report
                  ? "校验通过 · 回看 " +
                    report.history +
                    " 个交易日 · " +
                    (report.cross ? "全市场截面" : "个股时序") +
                    " · " +
                    Object.keys(report.bindings).length +
                    " 个上游"
                  : "输入后自动校验")
              }}
            </div>
            <div class="row tabs">
              <button
                v-for="tab in ['字段', '衍生字段', '算子', '因子'] as const"
                :key="tab"
                :class="{ chosen: directory === tab }"
                @click="directory = tab"
              >
                {{ tab }}</button><small>点击插入</small>
            </div>
            <div v-if="directory === '字段'" class="row tabs field-groups">
              <button
                v-for="(_, category) in groups"
                :key="category"
                :class="{ chosen: group === category }"
                @click="group = String(category)"
              >
                {{ category }}
              </button>
            </div>
            <div class="row chips">
              <button
                v-for="(label, id) in entries"
                :key="id"
                :title="label"
                @click="insert(String(id))"
              >
                <code>{{ id }}</code> {{ label }}</button
              ><span v-if="!Object.keys(entries).length" class="muted">{{
                directory === "衍生字段"
                  ? "暂无可引用的已发布衍生字段"
                  : "暂无已发布的其他因子"
              }}</span>
            </div>
          </template>
          <template v-else-if="current">
            <div class="row between">
              <h2>
                {{ current.name }}
                <span class="badge" :class="current.state">{{
                  labels[current.state]
                }}</span>
              </h2>
              <VersionPicker
                :model-value="current.id"
                :items="versions.filter((v) => v.key === current?.key)"
                @update:model-value="
                  (id) => run(() => show(versions.find((v) => v.id === id)))
                "
              />
            </div>
            <FactorMeter
              v-if="meter(current)"
              :stage="meter(current)!.stage"
              :percent="meter(current)!.percent"
              :summary="meter(current)!.summary"
            />
            <p class="muted">
              {{ current.key }} ·
              {{ current.auto_update ? "自动更新" : "手动更新" }} ·
              {{
                current.last_date
                  ? "已发布至 " + formatDate(current.last_date)
                  : "尚无发布"
              }}
            </p>
            <button
              v-if="!graph"
              class="topology-open"
              @click="run(loadTopology)"
            >
              <span aria-hidden="true">◇</span> 查看依赖拓扑
              <span aria-hidden="true">↗</span>
            </button>
            <TopologyGraph
              v-if="graph"
              :key="graph.root.version_id"
              :graph="graph"
              @select="(k, v) => run(() => navigateTopology(k, v))"
              @inspect="inspectSymbol"
              @close="graph = undefined"
            />
            <p class="muted">来源 · {{ factorSources[current.source_type ?? "custom"] }}</p>
            <FormulaEditor :model-value="current.formula" :fields="editorFields" :factors="editorFactors" :operators="editorOperators" :signatures="editorSignatures" readonly />
            <ReferenceList
              :items="referenceItems(referenceFactors.map((v) => v.key))"
              @select="openReference"
            />
            <div class="row" v-if="Object.keys(current.bindings).length">
              引用
              <button
                v-for="(id, k) in current.bindings"
                :key="id"
                @click="run(() => show(versions.find((v) => v.id === id)))"
              >
                {{ k }} · v{{ versions.find((v) => v.id === id)?.revision }}
              </button>
            </div>
            <div class="row controls">
              <button
                v-if="active(current)"
                class="stop"
                @click="
                  run(() =>
                    command('/jobs/' + current!.job_id + '/cancel', 'POST'),
                  )
                "
              >
                取消任务
              </button>
              <template v-else>
                <button
                  v-if="
                    latest.find((v) => v.key === current?.key)?.id ===
                    current.id
                  "
                  @click="edit(current)"
                >
                  编辑新版
                </button>
                <button
                  @click="
                    run(() =>
                      command('/' + current!.key + '/jobs', 'POST', {
                        version_id: current!.id,
                        mode: 'incremental',
                      }),
                    )
                  "
                >
                  增量更新
                </button>
                <button
                  @click="
                    run(() =>
                      command('/' + current!.key + '/jobs', 'POST', {
                        version_id: current!.id,
                        mode: 'full',
                      }),
                    )
                  "
                >
                  全量重算
                </button>
                <button
                  @click="
                    run(() =>
                      command('/' + current!.key, 'PATCH', {
                        auto_update: !current!.auto_update,
                      }),
                    )
                  "
                >
                  {{ current.auto_update ? "关闭" : "开启" }}自动更新
                </button>
                <button
                  @click="
                    run(() =>
                      command('/' + current!.key, 'PATCH', {
                        archived: !current!.archived,
                      }),
                    )
                  "
                >
                  {{ current.archived ? "恢复" : "归档" }}
                </button>
                <button class="stop" @click="run(() => remove(current!))">
                  删除
                </button>
              </template>
              <a href="#/processes">进程管理 ↗</a>
            </div>
            <div v-if="targets.length" class="warning">
              仍引用旧版的下游 {{ targets.map((v) => v.name).join("、") }}
              <button
                @click="
                  run(() =>
                    command(
                      '/' + current!.key + '/upgrade-dependents',
                      'POST',
                      targets.map((v) => v.key),
                    ),
                  )
                "
              >
                批量升级
              </button>
            </div>
            <p role="alert" v-if="current.error">{{ current.error }}</p>
          </template>
          <hr />
          <div class="row tabs">
            <button
              :class="{ chosen: mode === 'market' }"
              @click="mode = 'market'"
            >
              市场截面</button
            ><button
              :class="{ chosen: mode === 'series' }"
              @click="mode = 'series'"
            >
              个股序列
            </button>
          </div>
          <div class="row dates">
            <input
              v-if="mode === 'market'"
              type="date"
              aria-label="交易日期"
              v-model="day"
            />
            <template v-else>
              <input
                v-model="ticker"
                aria-label="股票代码"
                placeholder="600000.SH"
              />
              <input
                type="date"
                aria-label="起始日期"
                v-model="start"
              />至<input type="date" aria-label="结束日期" v-model="end" />
            </template>
            <template v-if="editing"
              ><button
                class="outline"
                :disabled="busy || !status?.ready || !formula"
                @click="run(tryFormula)"
              >
                试算
              </button>
              <button
                class="primary"
                :disabled="
                  busy ||
                  !status?.ready ||
                  !formula ||
                  !key ||
                  !name ||
                  !!syntax
                "
                @click="run(save)"
              >
                注册并计算
              </button></template
            >
            <button
              v-else
              class="primary"
              :disabled="busy || !current?.current_release"
              @click="run(() => query())"
            >
              查询结果
            </button>
          </div>
          <p v-if="editing && mode === 'series'" class="muted">
            不填日期时试算最近 60 个交易日。
          </p>
          <p v-if="busy" class="muted">处理中…</p>
          <p v-if="error" role="alert">{{ error }}</p>
          <p v-else-if="notice" class="muted">{{ notice }}</p>
        </section>
        <section v-if="result">
          <div class="row between summary">
            <h2>{{ editing ? "试算结果" : "计算结果" }}</h2>
            <span class="muted" v-if="coverage"
              >{{ formatDate(coverage.day) }} · 有效 {{ coverage.valid }} /
              {{ coverage.expected }}</span
            >
          </div>
          <div v-if="!result.items.length" class="empty">所选区间没有记录</div>
          <template v-else>
            <svg
              v-if="
                mode === 'series' && (chart.path.trim() || chart.dots.length)
              "
              viewBox="0 0 800 120"
              aria-label="本页因子曲线"
            >
              <path
                v-if="chart.path.trim()"
                :d="chart.path"
                fill="none"
                stroke="#08775f"
                stroke-width="2"
              />
              <circle
                v-for="(dot, i) in chart.dots"
                :key="i"
                :cx="dot.x"
                :cy="dot.y"
                r="3.5"
                fill="#08775f"
              />
            </svg>
            <div class="scroll">
              <table>
                <thead>
                  <tr>
                    <th>交易日</th>
                    <th>证券代码</th>
                    <th>因子值</th>
                    <th>缺失原因</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="r in result.items.slice(0, editing ? 500 : pageSize)"
                    :key="r.security_id + r.day"
                  >
                    <td>{{ formatDate(r.day) }}</td>
                    <td>
                      <a :href="'#/stock/' + r.symbol">{{ r.symbol }}</a>
                    </td>
                    <td>
                      {{
                        r.value === null ? "—" : Number(r.value.toPrecision(8))
                      }}
                    </td>
                    <td>{{ r.reason || "—" }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="!editing && result.total" class="row summary">
              第 {{ offset + 1 }} – {{ offset + result.items.length }} 条，共
              {{ result.total }} 条
              <button
                :disabled="busy || !offset"
                @click="run(() => query(Math.max(0, offset - pageSize), true))"
              >
                上一页
              </button>
              <button
                :disabled="busy || offset + pageSize >= result.total"
                @click="run(() => query(offset + pageSize, true))"
              >
                下一页
              </button>
            </div>
            <p
              class="muted summary"
              v-if="editing && result.items.length > 500"
            >
              试算仅展示前 500 行，注册后可分页查询。
            </p>
          </template>
        </section>
      </div>
    </div>
  </main>
</template>
<style scoped>
.research {
  min-width: 0;
}
.workspace {
  display: grid;
  grid-template-columns: 255px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}
.row {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  align-items: center;
}
.between {
  justify-content: space-between;
}
h2 {
  font-size: 18px;
  margin: 0;
}
.library,
.panel,
.summary {
  padding: 20px;
}
.work {
  display: grid;
  gap: 16px;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
.entry {
  display: block;
  text-align: left;
  width: 100%;
  margin-top: 10px;
  padding: 11px 12px;
  border: 1px solid #e4ecea;
  border-radius: 10px;
  background: #fff;
  color: inherit;
  overflow-wrap: anywhere;
  transition:
    border-color 0.16s ease,
    background-color 0.16s ease,
    box-shadow 0.16s ease,
    transform 0.16s ease;
}
.entry:not(:disabled):hover {
  filter: none;
  border-color: #a8d4c5;
  background: #f6fbf9;
  box-shadow: 0 3px 10px #0d3b3012;
  transform: translateY(-1px);
}
.entry.selected {
  border-color: #6abaa4;
  background: #eef8f4;
  box-shadow: 0 2px 8px #08775f14;
}
.entry.selected:not(:disabled):hover {
  border-color: #4aa88e;
  background: #e8f6f0;
}
.entry-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: nowrap;
}
.entry-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.entry-head .badge,
.entry-meta .badge {
  flex-shrink: 0;
  white-space: nowrap;
}
.entry-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 6px 0 4px;
  min-width: 0;
}
.entry-meta code {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.entry-meta .source-badge {
  margin: 0;
}
.entry code {
  font-size: 12px;
  color: #607881;
}
label {
  display: block;
  font-size: 13px;
  color: #576976;
}
input:not([type="checkbox"]),
textarea,
select,
pre {
  font: inherit;
  border: 1px solid #d8e3e4;
  background: white;
  color: #183732;
  border-radius: 8px;
  min-width: 0;
  padding: 9px 12px;
}
input:focus,
textarea:focus {
  outline: 2px solid #9fd6c6;
}
input[type="checkbox"] {
  accent-color: #08775f;
}
.library input,
.pair input,
textarea {
  width: 100%;
  margin-top: 6px;
}
.library input {
  margin: 14px 0 4px;
}
.pair {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
  margin: 14px 0 16px;
}
.editor-pickers {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-top: 14px;
}
textarea,
pre {
  background: #f6faf9;
  font:
    15px/1.7 ui-monospace,
    monospace;
  resize: vertical;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.feedback {
  min-height: 22px;
  margin-bottom: 12px;
}
.feedback.off {
  color: #bd423b;
}
.tabs button {
  color: #637583;
  padding: 5px 0;
  margin-right: 10px;
  border-bottom: 2px solid transparent;
}
.tabs .chosen {
  color: #08775f;
  border-color: currentColor;
}
.symbol-dialog {
  width: min(480px, calc(100vw - 32px));
  box-sizing: border-box;
  max-height: min(640px, 85dvh);
  overflow: auto;
  border: 1px solid #e0e8e3;
  border-radius: 16px;
  padding: 24px;
  color: #273e36;
  background: #fff;
  box-shadow:
    0 24px 80px #153b2926,
    0 4px 20px #153b2912;
}
.symbol-dialog::backdrop {
  background: #182d253b;
  backdrop-filter: blur(3px);
}
.symbol-heading {
  display: flex;
  align-items: center;
  gap: 12px;
}
.symbol-icon {
  display: grid;
  place-items: center;
  width: 42px;
  height: 42px;
  border-radius: 12px;
  background: #ecf5ef;
  border: 1px solid #d9eade;
  color: #4f8069;
  font:
    22px Georgia,
    serif;
}
.symbol-eyebrow {
  display: block;
  color: #8b9b92;
  font-size: 11px;
  margin-bottom: 4px;
}
.symbol-heading h2 {
  font-size: 18px;
  font-weight: 600;
}
.symbol-key {
  display: inline-block;
  margin-top: 16px;
  color: #698075;
  font-size: 12px;
  padding: 5px 8px;
  background: #f5f8f6;
  border: 1px solid #eaf0ec;
  border-radius: 5px;
}
.dialog-close {
  margin-left: auto;
  align-self: flex-start;
  border-radius: 7px;
  width: 30px;
  height: 30px;
  font-size: 22px;
  line-height: 1;
  color: #899b91;
  padding: 0;
}
.dialog-close:hover {
  background: #f0f5f2;
  color: #315e48;
}
.topology-open {
  display: inline-flex;
  gap: 8px;
  align-items: center;
  padding: 7px 11px;
  border: 1px solid #dce7e1;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 500;
  background: #f8fbf9;
  margin: 0 0 4px;
}
.topology-open:hover {
  border-color: #a9c7b6;
  background: #f0f7f3;
}
.op-manager {
  width: min(860px, 94vw);
  max-height: 90dvh;
  overflow: auto;
  box-sizing: border-box;
  border: none;
  border-radius: 14px;
  padding: 22px;
  color: inherit;
}
.op-manager::backdrop {
  background: #14372f55;
}
.op-manager label,
.op-manager p {
  display: block;
  margin: 16px 0;
  line-height: 1.6;
}
.op-manager input {
  width: 100%;
  box-sizing: border-box;
}
.code-title {
  font-size: 13px;
  font-weight: 600;
  color: #496461;
  margin-top: 16px;
}
.field-groups {
  margin-top: 10px;
}
.chips {
  margin-top: 12px;
  gap: 7px;
  max-height: 160px;
  overflow: auto;
}
.chips button {
  background: #f2f6f6;
  color: #60757b;
  font-size: 12px;
  padding: 5px 8px;
  border-radius: 6px;
}
.chips code {
  color: #08694f;
  font-size: 13px;
  margin-right: 3px;
}
hr {
  border: 0;
  border-top: 1px solid #eaf0ef;
  margin: 20px 0 14px;
}
.dates {
  margin-top: 14px;
}
.dates input {
  max-width: 150px;
}
.outline {
  border: 1px solid #aecfc6;
  border-radius: 8px;
  padding: 9px 18px;
}
.warning {
  margin: 0 0 16px;
  background: #fff5dc;
  color: #805813;
  padding: 12px 16px;
  border-radius: 9px;
}
a {
  color: #08775f;
  text-decoration: none;
}
.controls {
  margin: 18px 0;
}
table {
  min-width: 480px;
}
td,
th {
  padding: 10px 18px;
}
td:nth-child(3),
th:nth-child(3) {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.scroll {
  max-height: 460px;
}
.scroll th {
  position: sticky;
  top: 0;
}
svg {
  width: 94%;
  margin: 0 3% 10px;
  background: repeating-linear-gradient(#eaf1ef 0 1px, transparent 1px 25%);
}
@media (max-width: 1000px) {
  .workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .library {
    max-height: 250px;
    overflow: auto;
  }
}
@media (max-width: 600px) {
  .pair {
    grid-template-columns: 1fr;
  }
  .library,
  .panel,
  .summary {
    padding: 14px;
  }
  .dates input {
    max-width: 100%;
  }
  .heading {
    gap: 10px;
  }
}
</style>

<style scoped>
.library-dialog { width: min(700px, calc(100vw - 32px)); max-height: 85vh; overflow: auto; box-sizing: border-box; padding: 24px; border: 1px solid #d8e3e4; border-radius: 16px; color: #203a40; }
.library-dialog::backdrop { background: #15312c66; }
.library-actions { flex-wrap: wrap; gap: 8px; }
.library-upload { display: grid; gap: 8px; margin: 18px 0; }
.library-upload-title { font-size: 13px; font-weight: 500; color: #47606b; }
.library-dropzone {
  position: relative;
  display: flex;
  align-items: center;
  border: 1.5px dashed #bfd5cd;
  border-radius: 12px;
  background: #f7fbf9;
  transition: border-color 0.15s, background-color 0.15s, box-shadow 0.15s;
}
.library-dropzone:hover:not(.disabled),
.library-dropzone.dragging {
  border-color: #08775f;
  background: #edf7f3;
  box-shadow: 0 0 0 3px #08775f14;
}
.library-dropzone.loaded {
  border-style: solid;
  border-color: #9bcbb9;
  background: #f2faf6;
}
.library-dropzone.invalid {
  border-style: solid;
  border-color: #df9a95;
  background: #fdf6f6;
}
.library-dropzone.disabled {
  opacity: 0.65;
  cursor: not-allowed;
}
.library-file-input {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  border: 0;
}
.dropzone-trigger {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 16px;
  border: none;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}
.dropzone-trigger:disabled {
  cursor: not-allowed;
}
.dropzone-icon {
  flex-shrink: 0;
  width: 38px;
  height: 38px;
  display: grid;
  place-items: center;
  border-radius: 10px;
  background: #e3f3ec;
  color: #08775f;
}
.library-dropzone.invalid .dropzone-icon {
  background: #fae8e7;
  color: #bd423b;
}
.dropzone-copy {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 2px;
}
.dropzone-copy strong {
  font-size: 13px;
  color: #183732;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dropzone-hint {
  font-size: 12px;
  color: #677d85;
}
.dropzone-cta {
  flex-shrink: 0;
  padding: 6px 12px;
  border-radius: 8px;
  border: 1px solid #cfe0d9;
  background: #fff;
  color: #265949;
  font-size: 12px;
  font-weight: 500;
}
.library-dropzone:hover:not(.disabled) .dropzone-cta {
  border-color: #8cc2ae;
  color: #08775f;
}
.dropzone-clear {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  margin-right: 12px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: #6b8088;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}
.dropzone-trigger:not(:disabled):hover,
.dropzone-clear:not(:disabled):hover {
  filter: none;
}
.dropzone-clear:hover:not(:disabled) {
  background: #e5efec;
  color: #183732;
}
.library-preview { padding: 16px; background: #f6faf9; border-radius: 10px; }
.library-preview-list { display: grid; gap: 6px; max-height: 170px; overflow: auto; margin-bottom: 16px; overflow-wrap: anywhere; }
.source-badge { margin: 6px 8px 6px 0; background: #edf3f8; color: #496782; }
.op-actions { display: flex; align-items: center; gap: 12px; margin: 12px 0 4px; }
.op-status { font-size: 13px; color: #08775f; }
.op-debug {
  margin-top: 18px;
  padding: 16px;
  border-radius: 12px;
  border: 1px solid #dce8e4;
  background: #f8fbfa;
  overflow: visible;
}
.op-debug-head h3 { margin: 0 0 2px; font-size: 14px; color: #193a35; }
.op-debug-head .muted { font-size: 12px; }
.op-debug-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  margin-top: 12px;
}
.op-debug-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #4f6760;
}
.op-debug-controls .op-debug-symbol {
  width: 108px;
  height: 34px;
  padding: 0 10px;
  font-size: 12px;
  font-family: ui-monospace, monospace;
}
.op-debug-controls .op-debug-window {
  width: 64px;
  height: 34px;
  padding: 0 8px;
  font-size: 12px;
  text-align: center;
}
.op-debug-run {
  margin-left: auto;
  height: 34px;
  padding: 0 14px;
  font-size: 13px;
}
.op-debug-error {
  margin: 10px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fdecec;
  color: #b13138;
  font-size: 12px;
}
.op-debug-out {
  margin-top: 12px;
  display: grid;
  gap: 10px;
}
.op-debug-formula {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #e2ece8;
  font-size: 12px;
}
.op-debug-formula code {
  font-family: ui-monospace, monospace;
  color: #193b44;
  overflow-wrap: anywhere;
}
.op-pill {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}
.op-pill.ok { background: #def6ea; color: #08775f; }
.op-pill.warn { background: #fff4df; color: #9a5b08; }
.op-debug-formula .op-pill { margin-left: auto; }
.op-debug-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.op-stat {
  padding: 10px 11px;
  border-radius: 9px;
  border: 1px solid #e1ece8;
  background: #fff;
}
.op-stat-label { font-size: 11px; color: #6c8289; }
.op-stat-val {
  margin-top: 3px;
  font-size: 15px;
  font-weight: 700;
  color: #163638;
  font-variant-numeric: tabular-nums;
}
.op-stat-sub {
  margin-top: 3px;
  font-size: 11px;
  color: #6b8087;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.op-debug-table-wrap {
  max-height: 220px;
  overflow: auto;
  border: 1px solid #e1ece8;
  border-radius: 9px;
  background: #fff;
}
.op-debug-table {
  width: 100%;
  min-width: 0;
  border-collapse: collapse;
  font-size: 12px;
}
.op-debug-table th,
.op-debug-table td {
  padding: 7px 12px;
  border-bottom: 1px solid #eef4f2;
  text-align: left;
  font-variant-numeric: tabular-nums;
}
.op-debug-table th.num,
.op-debug-table td.num {
  text-align: right;
  font-family: ui-monospace, monospace;
}
@media (max-width: 720px) {
  .op-debug-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 600px) { .library-dialog { padding: 16px; } .library-actions button { flex: 1 1 140px; } }
</style>

import assert from "node:assert/strict";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";
import { createSSRApp } from "vue";
import { renderToString } from "@vue/server-renderer";

const server = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  server: { middlewareMode: true, watch: null },
  appType: "custom",
});
after(() => server.close());
const stocks = await server.ssrLoadModule("/src/api/stocks.ts");
const { jsonRequest, requestKey } = await server.ssrLoadModule("/src/api/http.ts");
const bar = { trade_date: 20261214, open: 10, close: 11, high: 12, low: 9,
  prev_close: 10, volume: 100, turnover: 1000, turnover_rate: 0.01, pe_ttm: 10 };

test("financial formatting handles missing, nonfinite and negative values", () => {
  assert.equal(stocks.amount(-12345678), "-1234.57万");
  assert.equal(stocks.amount(-123456789), "-1.23亿");
  for (const x of [null, undefined, NaN, Infinity, -Infinity]) {
    assert.equal(stocks.amount(x), "—");
    assert.equal(stocks.price(x), "—");
    assert.equal(stocks.signed(x), "—");
  }
});
test("weekly candles sum flows and use closing-day valuation without mutating inputs", () => {
  const bars = [bar, { ...bar, trade_date: 20261215, close: 12, pe_ttm: 20 }];
  const original = structuredClone(bars);
  const [weekly] = stocks.candles(bars, "周K");
  assert.equal(weekly.open, 10);
  assert.equal(weekly.close, 12);
  assert.equal(weekly.volume, 200);
  assert.equal(weekly.turnover, 2000);
  assert.equal(weekly.turnover_rate, 0.02);
  assert.equal(weekly.pe_ttm, 20);
  assert.equal(weekly.trade_date, 20261215);
  assert.deepEqual(bars, original);
  assert.equal(stocks.candles([bar, { ...bar, turnover_rate: null }], "月K")[0].turnover_rate, null);
});
test("adjustment uses a common factor anchor and preserves raw inputs", () => {
  const bars = [bar, { ...bar, trade_date: 20261215, close: 6 }];
  const factors = [{ ex_date: 20261215, back_adjust_factor: 2 }];
  assert.deepEqual(stocks.adjustBars(bars, factors, "前复权").map(x => x.close), [5.5, 6]);
  assert.deepEqual(stocks.adjustBars(bars, factors, "后复权").map(x => x.close), [11, 12]);
  assert.equal(bars[0].close, 11);
});
test("UUID fallback works on HTTP without randomUUID", () => {
  assert.equal(requestKey({ getRandomValues: b => b.fill(0) }), "00000000-0000-4000-8000-000000000000");
});
test("requests expose non-JSON errors, validation detail, timeout and empty success", async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async (_url, options) => {
      assert.ok(options.signal instanceof AbortSignal);
      return new Response("<html>bad gateway</html>", { status: 502 });
    };
    await assert.rejects(jsonRequest("/api/test"), /HTTP 502/);
    globalThis.fetch = async () => new Response(JSON.stringify({ detail: [{ msg: "invalid workers" }] }), { status: 422 });
    await assert.rejects(jsonRequest("/api/test"), /invalid workers/);
    const detail = { message: "公式需要引用数据", start: 2, end: 2, code: "syntax" };
    globalThis.fetch = async () => new Response(JSON.stringify({ detail }), { status: 422 });
    await assert.rejects(jsonRequest("/api/test"), error => {
      assert.equal(error.name, "ApiError");
      assert.deepEqual(error.detail, detail);
      return true;
    });
    globalThis.fetch = async () => new Response(null, { status: 204 });
    assert.equal(await jsonRequest("/api/test"), undefined);
    globalThis.fetch = async (_url, { signal }) => {
      await new Promise(resolve => setTimeout(resolve, 20));
      signal.throwIfAborted();
      return new Response("{}");
    };
    await assert.rejects(jsonRequest("/api/test", {}, 1), { name: "TimeoutError" });
    const controller = new AbortController();
    globalThis.fetch = async (_url, { signal }) => {
      assert.equal(signal, controller.signal);
      return new Response("{}");
    };
    assert.deepEqual(await jsonRequest("/api/test", { signal: controller.signal }), {});
  } finally { globalThis.fetch = original; }
});
test("intraday renders empty auction snapshots and zero reference prices", async () => {
  const { default: Intraday } = await server.ssrLoadModule("/src/components/Intraday.vue");
  const render = snapshot => renderToString(createSSRApp(Intraday, { snapshot }));
  const empty = await render({ bar, points: [], time: "09:15:00" });
  assert.match(empty, /暂无分时数据/);
  const populated = await render({ bar: { ...bar, prev_close: 0 }, time: "09:30:00",
    points: [{ time: "0930", price: 10, average: null, volume: 100 }] });
  assert.match(populated, /分时价格与成交量/);
  assert.doesNotMatch(populated, /Infinity|NaN/);
});
test("download ETA remains finite when pages have no rows", async () => {
  const { default: Progress } = await server.ssrLoadModule("/src/components/DownloadProgress.vue");
  const html = await renderToString(createSSRApp(Progress, { clock: 5000, run: {
    stages: ["start", "download", "normalize", "commit", "done"], step: 1, state: "running", pid: 1,
    transfers: { 1: { rows: 0, pages: 2, total: 100, started_at: 1000, received_at: 4500 } },
  } }));
  assert.doesNotMatch(html, /Infinity|NaN/);
});
test("financial summaries fall back to bank operating income and preserve currency", async () => {
  const { summary, display, periodName } = await server.ssrLoadModule("/src/api/financial.ts");
  const report = { dataset: "BINCOME", notice: null, fields: { TOTAL_OPERATE_INCOME: null, OPERATE_INCOME: -150000000, CURRENCY: "CNY" } };
  assert.equal(summary(report)[0][2], "OPERATE_INCOME");
  assert.equal(display(report, summary(report)[0][2], "income"), "-1.5亿 CNY");
  assert.equal(display(report, "missing", "income"), "—");
  assert.equal(periodName(20260930), "2026 三季报");
});
test("factorStatus resolves structured stages, committing and legacy fallback", async () => {
  const { factorStatus, factorProgress } = await server.ssrLoadModule("/src/api/processes.ts");
  const { default: FactorMeter } = await server.ssrLoadModule("/src/components/FactorMeter.vue");
  const base = {
    id: "r1",
    name: "因子 · mom",
    trigger: "因子队列",
    pid: 123,
    state: "running",
    step: 0,
    stages: ["准备行情缓存", "计算与校验", "发布"],
    transfers: { 0: { rows: 60, pages: 0, total: 240, unit: "month", started_at: 1 } },
    last: "同步行情缓存 201206 · 60/240 个月",
    started_at: 1,
    finished_at: null,
  };
  assert.deepEqual(factorStatus(base), {
    stage: "准备行情缓存",
    percent: 25,
    summary: "同步行情缓存 201206 · 60/240 个月",
  });
  const computing = {
    ...base,
    step: 1,
    transfers: { 1: { rows: 3, pages: 0, total: 10, unit: "month", started_at: 1 } },
    last: "202406 · 计算 CORR(60) (10/22 日) · 3/10 个月",
  };
  assert.equal(factorProgress(computing), 30);
  assert.equal(factorStatus(computing).stage, "计算与校验");
  const committing = {
    ...computing,
    state: "committing",
    step: 2,
    last: "已授权提交，等待数据库确认",
  };
  assert.deepEqual(factorStatus(committing), {
    stage: "发布",
    percent: 100,
    summary: "已授权提交，等待数据库确认",
  });
  const legacy = {
    ...base,
    step: 1,
    stages: ["计算与校验", "发布"],
    transfers: {},
    last: "202612 · 已校验 1/4 个月",
  };
  assert.equal(factorProgress(legacy), 25);
  const html = await renderToString(createSSRApp(FactorMeter, factorStatus(base)));
  assert.match(html, /准备行情缓存/);
  assert.match(html, /25%/);
});
test("FactorBenchmark renders telemetry and benchmark controls cleanly", async () => {
  const { default: FactorBenchmark } = await server.ssrLoadModule("/src/components/FactorBenchmark.vue");
  const html = await renderToString(createSSRApp(FactorBenchmark, { open: false, ready: true }));
  assert.match(html, /因子性能基准/);
  assert.match(html, /Worker 槽位实时负载/);
  assert.match(html, /三种复杂度模板/);
  assert.match(html, /开始临时压测/);
});

test("library previews reject malformed entries and preserve valid bundles", async () => {
  const { parseLibrary } = await server.ssrLoadModule("/src/api/library.ts");
  const valid = { schema_version: 1, factors: [{ key: "sample", name: "Sample", formula: "close" }],
    derived_fields: [], operators: [], factor_sources: { custom: "自研" }, operator_sources: { system: "系统" } };
  assert.deepEqual(parseLibrary(JSON.stringify(valid)), valid);
  for (const value of [null, [], {}, { ...valid, factors: [null] }, { ...valid, factors: [{ key: 1 }] },
    { ...valid, operators: [null] }, { ...valid, factor_sources: [] }, { ...valid, schema_version: 2 }]) {
    assert.throws(() => parseLibrary(JSON.stringify(value)), /JSON 结构/);
  }
  assert.throws(() => parseLibrary("{"), SyntaxError);
});

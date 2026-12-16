<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from "vue";
import { request } from "../api/processes";
import { amount } from "../api/stocks";
const columns = {
  price: "最新价",
  pct: "涨跌幅",
  change: "涨跌额",
  amount: "成交额",
  rate: "换手率",
  volume: "成交量（股）",
  amplitude: "振幅",
  open: "开盘",
  high: "最高",
  low: "最低",
  pe: "PE (TTM)",
  pb: "PB",
};
type Key = keyof typeof columns;
type Stock = {
  name: string;
  symbol: string;
  time?: string;
  quote?: Record<Key, number | null> & { line: number[] };
};
const sort = ref<Key>(),
  desc = ref(true);
function order(k: Key) {
  if (sort.value === k && !desc.value) {
    sort.value = undefined;
    return;
  }
  desc.value = sort.value !== k || !desc.value;
  sort.value = k;
}
function tone(v?: number | null) {
  return !v ? "" : v > 0 ? "up" : "down";
}
function value(k: Key, v?: number | null) {
  if (v == null) return "—";
  if (k === "amount" || k === "volume") return amount(v);
  return (
    ((k === "pct" || k === "change") && v > 0 ? "+" : "") +
    v.toFixed(2) +
    (["pct", "rate", "amplitude"].includes(k) ? "%" : "")
  );
}
function points(line: number[]) {
  const low = Math.min(...line),
    range = Math.max(...line) - low;
  return line
    .map((v, i) =>
      [
        (i * 86) / (line.length - 1),
        range ? 25 - ((v - low) * 22) / range : 14,
      ].join(","),
    )
    .join(" ");
}

type Group = {
  id: number;
  name: string;
  code: string | null;
  day: number | null;
  count: number;
  trade_date?: number;
  items?: Stock[];
};
const groups = ref<Group[]>([]),
  id = ref(0),
  date = ref(""),
  filter = ref(""),
  name = ref(""),
  query = ref(""),
  results = ref<Stock[]>(),
  busy = ref(false),
  error = ref(""),
  creating = ref(false);
type Sample = {
  time: string;
  bar: {
    trade_date: number;
    close: number;
    open: number;
    high: number;
    low: number;
    prev_close: number;
    volume: number;
    turnover: number;
    turnover_rate: number | null;
  };
};
const samples = ref<Record<string, Sample>>({});
const base = computed(() => groups.value.find((g) => g.id === id.value));
const failed = ref(false);
let timer: number,
  version = 0;
async function poll() {
  const group = base.value;
  if (date.value || !group?.items?.length || document.hidden) return;
  const token = ++version;
  try {
    const data = await request<Record<string, Sample>>(
      "watchlists/quotes",
      "POST",
      group.items.map((s) => s.symbol),
    );
    if (token !== version) return;
    samples.value = data;
    failed.value = false;
  } catch {
    if (token === version) failed.value = true;
  }
}
const current = computed(() => {
  const g = base.value;
  if (!g || date.value) return g;
  return {
    ...g,
    items: g.items?.map((s) => {
      const sample = samples.value[s.symbol];
      if (!sample || sample.bar.trade_date < (g.trade_date ?? 0)) return s;
      const b = sample.bar,
        change = b.close - b.prev_close;
      return {
        ...s,
        time: dayLabel(b.trade_date) + " " + sample.time,
        quote: {
          price: b.close,
          change,
          pct: b.prev_close > 0 ? (change * 100) / b.prev_close : null,
          amount: b.turnover,
          rate: b.turnover_rate == null ? null : b.turnover_rate * 100,
          volume: b.volume,
          amplitude: b.prev_close > 0 ? ((b.high - b.low) * 100) / b.prev_close : null,
          open: b.open,
          high: b.high,
          low: b.low,
          pe: s.quote?.pe ?? null,
          pb: s.quote?.pb ?? null,
          line: s.quote?.line ?? [],
        },
      };
    }),
  };
});
const visible = computed(
  () =>
    current.value?.items?.filter((s) =>
      (s.symbol + s.name)
        .toUpperCase()
        .includes(filter.value.trim().toUpperCase()),
    ) ?? [],
);
const sorted = computed(() => {
  const k = sort.value;
  if (!k) return visible.value;
  return [...visible.value].sort((a, b) => {
    const x = a.quote?.[k],
      y = b.quote?.[k];
    return x == null
      ? Number(y != null)
      : y == null
        ? -1
        : (x - y) * (desc.value ? -1 : 1);
  });
});
const stats = computed(() => {
  const all = current.value?.items ?? [];
  const pct = all.flatMap((s) => (s.quote?.pct == null ? [] : [s.quote.pct]));
  const up = pct.filter((x) => x > 0).length,
    down = pct.filter((x) => x < 0).length;
  return {
    up,
    down,
    flat: pct.length - up - down,
    missing: all.length - pct.length,
    avg: pct.length ? pct.reduce((a, b) => a + b, 0) / pct.length : null,
  };
});
function dayLabel(n: number) {
  return String(n).replace(/(....)(..)(..)/, "$1-$2-$3");
}
async function run(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await action();
  } catch (e) {
    error.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
async function load(key = id.value, day = date.value) {
  groups.value = await request<Group[]>(
    "watchlists?group=" + key + (day ? "&as_of=" + day : ""),
  );
  id.value = key;
  date.value = day;
  version++;
  samples.value = {};
  failed.value = false;
  void poll();
  results.value = undefined;
  filter.value = "";
  query.value = "";
}
function create() {
  run(async () => {
    const group = await request<{ id: number }>("watchlists", "POST", {
      name: name.value,
    });
    creating.value = false;
    name.value = "";
    await load(group.id, "");
  });
}
function search() {
  run(async () => {
    results.value = await request<Stock[]>(
      "daily/search?q=" + encodeURIComponent(query.value.trim()),
    );
  });
}
function edit(s: Stock, add: boolean) {
  run(async () => {
    await request(
      "watchlists/" + id.value + "/items/" + s.symbol,
      add ? "PUT" : "DELETE",
    );
    await load();
  });
}
function refresh() {
  run(async () => {
    await request("watchlists/" + id.value + "/refresh", "POST");
    await load();
  });
}
onMounted(() => {
  void run(() => load());
  timer = window.setInterval(poll, 10000);
  document.addEventListener("visibilitychange", poll);
});
onUnmounted(() => {
  version++;
  clearInterval(timer);
  document.removeEventListener("visibilitychange", poll);
});
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <h1>自选股</h1>
      <button class="primary" @click="creating = !creating">
        {{ creating ? "取消" : "＋ 新建分组" }}
      </button>
    </div>
    <form v-if="creating" @submit.prevent="create">
      <input
        v-model.trim="name"
        placeholder="分组名称"
        required
        maxlength="32"
      /><button class="primary" :disabled="busy || !name">创建</button>
    </form>
    <p v-if="error" role="alert">
      {{ error }} <button @click="run(() => load())">重新加载</button>
    </p>
    <div class="workspace">
      <section class="groups">
        <template v-for="preset in [false, true]" :key="String(preset)">
          <h3>{{ preset ? "指数成分" : "自定义分组" }}</h3>
          <button
            v-for="g in groups.filter((x) => !!x.code === preset)"
            :key="g.id"
            :disabled="busy"
            :aria-pressed="g.id === id"
            @click="run(() => load(g.id))"
          >
            {{ g.name }}<span>{{ g.count }}</span>
          </button>
        </template>
      </section>
      <section v-if="current">
        <header>
          <h2>{{ current.name }}</h2>
          <span>{{ current.count }} 只</span>
          <label
            >查询截至
            <input
              type="date"
              aria-label="查询截至日期"
              :disabled="busy"
              :value="date"
              @change="
                run(() => load(id, ($event.target as HTMLInputElement).value))
              "
            /> </label
          ><button
            v-if="date"
            :disabled="busy"
            @click="run(() => load(id, ''))"
          >
            返回最新
          </button>
          <button v-else-if="current.code" :disabled="busy" @click="refresh">
            更新成分
          </button>
        </header>
        <p class="source">
          {{ current.code ? "中证指数 · " + current.code : "个人股票池" }} ·
          成分快照 {{ current.day ? dayLabel(current.day) : "暂无"
          }}<span v-if="current.trade_date"
            >日 K {{ dayLabel(current.trade_date) }}</span
          >
        </p>
        <p v-if="current.count && !date">
          {{ failed ? "分时读取失败，稍后重试" : "本地分时 · 每 10 秒刷新" }} ·
          无分时用日 K · 估值与走势取日 K
        </p>
        <div class="breadth" v-if="current.count">
          <div>
            <span>组内平均涨跌</span
            ><b :class="tone(stats.avg)">{{ value("pct", stats.avg) }}</b>
          </div>
          <div class="distribution">
            <div>
              <b class="up">涨 {{ stats.up }}</b
              ><span>平 {{ stats.flat }}</span
              ><b class="down">跌 {{ stats.down }}</b
              ><span v-if="stats.missing">缺数据 {{ stats.missing }}</span>
            </div>
            <div class="track">
              <i :style="{ flex: stats.up }"></i
              ><i :style="{ flex: stats.flat + stats.missing }"></i
              ><i :style="{ flex: stats.down }"></i>
            </div>
          </div>
        </div>
        <form v-if="!date && !current.code" @submit.prevent="search">
          <input
            type="search"
            placeholder="输入股票代码或简称"
            v-model="query"
            @input="results = undefined"
          />
          <button class="primary" :disabled="busy || !query.trim()">
            搜索添加
          </button>
        </form>
        <div v-if="results" class="results">
          <p v-if="!results.length">未找到匹配证券</p>
          <div class="row" v-for="s in results" :key="s.symbol">
            {{ s.name }} {{ s.symbol
            }}<button
              :disabled="
                busy || current.items?.some((i) => i.symbol === s.symbol)
              "
              @click="edit(s, true)"
            >
              加入分组
            </button>
          </div>
        </div>
        <form v-if="current.count" @submit.prevent>
          <input
            v-model="filter"
            type="search"
            placeholder="筛选组内股票"
          /><span>{{ visible.length }} 只</span>
        </form>
        <p v-if="busy">正在处理…</p>
        <p class="empty" v-else-if="!visible.length">
          {{
            current.count
              ? "组内没有匹配的股票"
              : date && !current.day
                ? "该日期及以前没有快照"
                : current.code
                  ? "更新成分后即可查看股票"
                  : "分组为空，搜索股票后即可加入"
          }}
        </p>
        <div v-if="visible.length" class="list" :key="current.id">
          <table>
            <thead>
              <tr>
                <th>股票 / 代码</th>
                <template v-for="(label, k) in columns" :key="k">
                  <th
                    v-if="k === 'amount'"
                    title="最近 20 个有交易数据的交易日，未复权"
                  >
                    20 日走势
                  </th>
                  <th
                    :aria-sort="
                      sort === k ? (desc ? 'descending' : 'ascending') : 'none'
                    "
                  >
                    <button @click="order(k)">
                      {{ date && k === "price" ? "收盘价" : label }}
                      {{ sort === k ? (desc ? "↓" : "↑") : "↕" }}
                    </button>
                  </th>
                </template>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in sorted" :key="s.symbol">
                <td>
                  <a :href="'#/stock/' + s.symbol"
                    >{{ s.name }}<small>{{ s.symbol }}</small
                    ><small v-if="s.time">{{ s.time }}</small></a
                  >
                </td>
                <template v-for="(_, k) in columns" :key="k">
                  <td v-if="k === 'amount'">
                    <svg
                      v-if="s.quote && s.quote.line.length > 1"
                      width="86"
                      height="28"
                      :class="tone(s.quote.line.at(-1)! - s.quote.line[0])"
                      aria-label="未复权收盘价走势"
                    >
                      <polyline
                        :points="points(s.quote.line)"
                        fill="none"
                        stroke="currentColor"
                        stroke-width="1.6"
                        stroke-linejoin="round"
                      /></svg
                    ><template v-else>—</template>
                  </td>
                  <td
                    :class="
                      ['price', 'change', 'pct'].includes(k)
                        ? tone(s.quote?.pct)
                        : ''
                    "
                  >
                    {{ value(k, s.quote?.[k]) }}
                  </td>
                </template>
                <td>
                  <a :href="'#/reports/' + s.symbol">财报 ↗</a>
                  <button
                    v-if="!current.code && !date"
                    :disabled="busy"
                    @click="edit(s, false)"
                  >
                    移除
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </main>
</template>
<style scoped>
main {
  min-width: 0;
}
.workspace {
  display: grid;
  grid-template-columns: 210px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}
section {
  padding: 20px;
  min-width: 0;
}
h3,
p,
span {
  font-size: 13px;
  color: #687e89;
  font-weight: 400;
}
h2 {
  margin: 0;
  font-size: 19px;
  overflow-wrap: anywhere;
}
.groups {
  padding: 12px;
}
h3 {
  margin: 12px 10px 6px;
}
.groups button,
.row,
header,
form {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.groups button {
  width: 100%;
  justify-content: space-between;
  text-align: left;
  overflow-wrap: anywhere;
  padding: 11px;
  border: 0;
}
.groups button[aria-pressed="true"],
.results {
  background: #edf8f4;
  color: #08775f;
}
button,
input {
  padding: 8px 11px;
  border: 1px solid #dbe5e6;
  border-radius: 7px;
  font: inherit;
  min-width: 0;
}
button:not(.primary) {
  background: white;
  color: #226854;
}
button:not(:disabled):hover {
  background: #e2f3ed;
  color: #075740;
}
header label {
  margin-left: auto;
}
form {
  margin: 14px 0;
}
form input {
  flex: 1;
}
.row {
  padding: 12px 6px;
  border-bottom: 1px solid #edf1f2;
  font-size: 13px;
}
.row > a:first-child,
.results button {
  margin-right: auto;
  font-weight: 600;
  color: #19353e;
  font-size: 14px;
}
.results button {
  margin: 0 0 0 auto;
}
a {
  color: #08775f;
  text-decoration: none;
}
small {
  margin-left: 6px;
}
.list,
.results {
  max-height: 62vh;
  overflow: auto;
}
.empty {
  text-align: center;
  padding: 40px 0;
}
@media (max-width: 800px) {
  .workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .groups {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
  }
  .groups button {
    width: auto;
    font-size: 13px;
    padding: 8px;
  }
  .groups h3 {
    display: none;
  }
  header label {
    margin-left: 0;
  }
  section {
    padding: 12px;
  }
  small {
    display: block;
    margin: 0;
  }
}

main.wrap {
  width: 95%;
  max-width: 1660px;
}
.workspace {
  grid-template-columns: 175px minmax(0, 1fr);
}
header label {
  color: #607480;
  font-size: 12px;
}
.source,
.distribution > div {
  display: flex;
  justify-content: space-between;
  gap: 6px;
  flex-wrap: wrap;
}
.breadth {
  display: flex;
  align-items: center;
  background: #f6f9f9;
  padding: 12px 18px;
  gap: 7%;
  border-radius: 8px;
}
.breadth > div:first-child b {
  display: block;
  font-size: 21px;
}
.distribution {
  flex: 1;
  font-size: 13px;
}
.track {
  height: 6px;
  overflow: hidden;
  border-radius: 4px;
  margin-top: 8px;
  gap: 0 !important;
}
i {
  background: #c6d1d7;
}
i:first-child {
  background: #df5b52;
}
i:last-child {
  background: #33a082;
}
.up {
  color: #cc4138;
}
.down {
  color: #098260;
}
.list {
  border: 1px solid #edf1f2;
  border-radius: 8px;
}
table {
  width: 100%;
  table-layout: auto;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 13px;
}
th,
td {
  padding: 8px 12px;
  text-align: right;
  white-space: nowrap;
  border: 0;
  border-bottom: 1px solid #edf1f2;
  background: white;
}
th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: #f6f9fa;
  color: #607480;
  font-size: 12px;
}
th:first-child,
td:first-child {
  text-align: left;
  position: sticky;
  left: 0;
  box-shadow: 2px 0 6px #16363a0b;
  min-width: 115px;
}
td:first-child {
  z-index: 1;
}
th:first-child {
  z-index: 3;
}
td:first-child a {
  color: #18363c;
  font-weight: 600;
}
td small {
  display: block;
  margin: 0;
  font-weight: 400;
}
td:nth-child(2),
td:nth-child(3) {
  font-weight: 650;
  font-size: 14px;
}
th button:not(.primary) {
  color: inherit;
  font: inherit;
  background: none;
  border: none;
  padding: 4px 0;
}
th:not([aria-sort="none"]) button {
  color: #08775f;
}
tr:hover td {
  background: #f2faf7;
}
svg {
  display: block;
}
@media (max-width: 800px) {
  .workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  header label {
    margin: 0;
  }
  .breadth {
    padding: 9px;
    gap: 12px;
  }
  th,
  td {
    padding: 8px;
  }
  td:first-child,
  th:first-child {
    min-width: 95px;
  }
  .groups button {
    width: auto;
  }
}
</style>

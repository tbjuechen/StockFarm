<script setup lang="ts">
import { ref, shallowRef, computed, watch, onMounted, onUnmounted } from "vue";
import { useIntraday } from "../api/intraday";
import StockChart from "../components/StockChart.vue";
import { request, type Run } from "../api/processes";
import {
  price,
  amount,
  dateLabel,
  tone,
  signed,
  type Quote,
  type Stock,
} from "../api/stocks";
const props = defineProps<{ symbol: string }>();
const quote = shallowRef<Quote>();
const loading = ref(false),
  error = ref("");
const term = ref(""),
  hits = ref<Stock[]>([]),
  message = ref(""),
  open = ref(false);
let timer: number,
  seq = 0;
watch(term, (value) => {
  clearTimeout(timer);
  const q = value.trim(),
    id = ++seq;
  hits.value = [];
  message.value = "";
  if (!q) return;
  open.value = true;
  timer = window.setTimeout(async () => {
    try {
      const result = await request<Stock[]>(
        "daily/search?q=" + encodeURIComponent(q),
      );
      if (seq !== id) return;
      hits.value = result;
      if (!result.length) message.value = "未找到匹配的股票或指数";
    } catch {
      if (seq === id) message.value = "搜索失败，请重试";
    }
  }, 160);
});
function choose(stock?: Stock) {
  if (!stock) return;
  open.value = false;
  term.value = "";
  location.hash = "#/stock/" + stock.symbol;
}
const syncing = ref(false),
  syncNote = ref("");
let poll: number,
  disposed = false;
onUnmounted(() => {
  disposed = true;
  clearTimeout(timer);
  clearTimeout(poll);
});
async function checkSync(id: string) {
  if (disposed) return;
  try {
    const run = await request<Run>("processes/" + id);
    if (disposed) return;
    if (!run.finished_at) {
      poll = window.setTimeout(() => checkSync(id), 1000);
      return;
    }
    if (run.state === "succeeded") {
      await load();
      syncNote.value =
        "同步完成 · " +
        (run.transfers[1]?.bars ?? 0).toLocaleString("zh-CN") +
        " 条日 K";
    } else {
      syncNote.value =
        run.state === "cancelled" ? "同步已取消" : "同步未完成，请查看进程日志";
    }
  } catch {
    syncNote.value = "暂时无法获取同步状态，请查看进程管理";
  }
  syncing.value = false;
}
async function syncStock() {
  if (!quote.value || syncing.value) return;
  syncing.value = true;
  error.value = "";
  syncNote.value = "正在同步 " + quote.value.name + " 的历史日 K…";
  try {
    const { id } = await request<{ id: string }>(
      "daily/sync/" + encodeURIComponent(quote.value.symbol),
      "POST",
    );
    await checkSync(id);
  } catch (e) {
    syncing.value = false;
    syncNote.value = (e as Error).message;
  }
}
async function load() {
  loading.value = true;
  error.value = "";
  try {
    quote.value = await request<Quote>(
      "daily/bars/" + encodeURIComponent(props.symbol),
    );
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
onMounted(load);
const isIndex = computed(() => quote.value?.asset_type === "INDEX");
const syncLabel = computed(() => (isIndex.value ? "同步指数" : "同步该股"));
const { snapshot, failed } = useIntraday(quote);
const latest = computed(() => quote.value?.bars.at(-1));
const live = computed(() =>
  snapshot.value &&
  snapshot.value.bar.trade_date >= (latest.value?.trade_date ?? 0)
    ? snapshot.value
    : undefined,
);
const bar = computed(() => live.value?.bar ?? latest.value);
const status = computed(() => {
  if (quote.value?.status === "DELISTED") return "已退市";
  if (failed.value && live.value) return "更新中断，保留上次行情";
  if (failed.value || (snapshot.value && !live.value))
    return "行情暂不可用，正在重试";
  if (!live.value) return "正在连接腾讯行情…";
  return "";
});
const delta = computed(() =>
  bar.value?.prev_close ? bar.value.close - bar.value.prev_close : null,
);
const position = computed(() => {
  const b = bar.value;
  return b && b.high > b.low
    ? Math.round(((b.close - b.low) / (b.high - b.low)) * 100)
    : null;
});
const metrics = computed<{ name: string; value: string; color?: string }[]>(
  () => {
    const b = bar.value;
    const priceMetric = (name: string, n?: number) => ({
      name,
      value: price(n),
      color: tone(n && b?.prev_close ? n - b.prev_close : 0),
    });
    const common = [
      priceMetric("今开", b?.open),
      { name: "昨收", value: price(b?.prev_close) },
      priceMetric("最高", b?.high),
      priceMetric("最低", b?.low),
      { name: "成交量（股）", value: amount(b?.volume) },
      { name: "成交额（元）", value: amount(b?.turnover) },
    ];
    if (isIndex.value) return common;
    return [
      ...common,
      {
        name: "换手率",
        value:
          b?.turnover_rate == null ? "—" : price(b.turnover_rate * 100) + "%",
      },
      { name: "市盈率", value: "—" },
      { name: "总市值", value: "—" },
      { name: "流通市值", value: "—" },
    ];
  },
);
</script>
<template>
  <main class="wrap stock">
    <div class="top">
      <a href="#/instruments">← 证券列表</a>
      <div
        class="search"
        @focusout="
          !($event.currentTarget as HTMLElement).contains(
            $event.relatedTarget as Node,
          ) && (open = false)
        "
        @keydown.esc="open = false"
      >
        <svg
          width="16"
          viewBox="0 0 20 20"
          fill="none"
          stroke="currentColor"
          stroke-width="1.6"
        >
          <circle cx="8" cy="8" r="6" />
          <path d="m13 13 5 5" />
        </svg>
        <input
          v-model="term"
          aria-label="搜索股票或指数"
          placeholder="股票或指数代码、名称"
          @focus="open = true"
          @keydown.enter="choose(hits[0])"
        />
        <section
          v-if="open && term.trim() && (hits.length || message)"
          class="hits"
        >
          <div v-if="message">{{ message }}</div>
          <button
            v-for="s in hits"
            :key="s.symbol"
            @mousedown.prevent
            @click="choose(s)"
          >
            {{ s.name }}<small>{{ s.symbol }}</small>
          </button>
        </section>
      </div>
      <button
        class="refresh"
        :disabled="loading || syncing"
        @click="load"
        title="重新读取本地行情"
      >
        ↻ 刷新
      </button>
      <button
        class="primary sync"
        :disabled="loading || syncing || !quote"
        @click="syncStock"
        title="从 BaoStock 同步当前标的的全部日 K"
      >
        {{ syncing ? "同步中…" : syncLabel }}
      </button>
    </div>
    <p class="notice" role="status" v-if="syncNote">
      {{ syncNote }}　<a href="#/processes">进程管理 →</a>
    </p>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="quote">
      <section class="summary">
        <div class="snapshot">
          <div>
            <div class="identity">
              <h1>{{ quote.name }}</h1>
              <b>{{
                isIndex ? "指数" : quote.exchange === "SH" ? "沪" : "深"
              }}</b>{{ quote.symbol }}
              <span v-if="quote.status === 'DELISTED'">已退市</span>
            </div>
            <div :class="tone(delta)">
              <div class="price">{{ price(bar?.close) }}</div>
              <div class="change">
                {{ signed(delta) }}　{{
                  delta != null && bar?.prev_close
                    ? signed((delta / bar.prev_close) * 100) + "%"
                    : "—"
                }}
              </div>
            </div>
          </div>
          <div class="range">
            <div class="line">
              <i v-if="position != null" :style="{ left: position + '%' }"></i>
            </div>
            <div class="spread">
              <span>低 {{ price(bar?.low) }}</span
              ><span>日内 {{ position == null ? "—" : position + "%" }}</span
              ><span>高 {{ price(bar?.high) }}</span>
            </div>
            <div class="spread limits">
              <div>
                振幅<b>{{
                  bar?.prev_close
                    ? price((100 * (bar.high - bar.low)) / bar.prev_close) + "%"
                    : "—"
                }}</b>
              </div>
              <div v-if="!isIndex">涨停价<b>—</b></div>
              <div v-if="!isIndex">跌停价<b>—</b></div>
            </div>
          </div>
        </div>
        <div class="valuation">
          <span
            v-for="v in isIndex
              ? []
              : ['PE (TTM)', 'PE (MRQ)', 'PB (MRQ)', 'PS (TTM)', 'PCF (TTM)']"
            :key="v"
            >{{ v }}　—</span
          ><b
            ><span v-if="status && quote.status !== 'DELISTED'"
              >{{ status }}　</span
            >{{
              live
                ? "腾讯行情 · " +
                  dateLabel(live.bar.trade_date) +
                  " " +
                  live.time
                : latest
                  ? "本地收盘 · " + dateLabel(latest.trade_date)
                  : "暂无日线"
            }}</b
          >
        </div>
        <div class="metrics" :class="{ index: isIndex }">
          <div v-for="m in metrics" :key="m.name">
            {{ m.name }}<b :class="m.color">{{ m.value }}</b>
          </div>
        </div>
      </section>
      <StockChart
        :bars="quote.bars"
        :snapshot="live"
        :status="status"
        :sync-label="syncLabel"
      />
    </template>
    <p v-else-if="loading">读取行情中…</p>
  </main>
</template>
<style scoped>
.sync {
  font-size: 13px;
  padding: 9px 14px;
  white-space: nowrap;
}
.notice {
  margin: -4px 0 12px;
  text-align: right;
}
.notice a {
  color: #08775f;
}
@media (max-width: 520px) {
  .top {
    flex-wrap: wrap;
  }
  .top .search {
    order: 4;
    width: 100%;
  }
  .refresh {
    margin-left: auto;
  }
}

.stock {
  width: 94%;
  max-width: 1460px;
  color: #697b87;
  font-size: 13px;
}
.top,
.identity,
.snapshot,
.spread,
.valuation,
.search {
  display: flex;
  align-items: center;
}
.top {
  margin: 18px 0;
  gap: 12px;
}
a {
  text-decoration: none;
  color: #526977;
  font-weight: 550;
  white-space: nowrap;
}
.search {
  position: relative;
  margin-left: auto;
  padding: 0 10px;
  border: 1px solid #dce4e7;
  background: white;
  border-radius: 8px;
  width: min(250px, 50%);
  min-width: 0;
}
input {
  font: inherit;
  border: 0;
  outline: none;
  padding: 9px;
  background: none;
  min-width: 0;
  width: 100%;
}
.search:focus-within {
  border-color: #13957b;
}
.hits {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  width: 100%;
  min-width: 190px;
  max-height: 330px;
  overflow: auto;
  z-index: 5;
  box-shadow: 0 12px 28px #17383618;
}
.hits > * {
  display: flex;
  width: 100%;
  padding: 9px 12px;
  color: #213d42;
}
.hits button:hover,
.hits button:focus {
  background: #eaf7f2;
}
.refresh {
  white-space: nowrap;
}
.summary {
  padding: 20px 24px;
  margin-bottom: 16px;
  container-type: inline-size;
}
.snapshot,
.spread {
  justify-content: space-between;
}
.identity {
  gap: 9px;
}
h1 {
  font-size: 20px;
  margin: 0;
}
.identity b {
  background: #eef3f5;
  padding: 0 6px;
  border-radius: 4px;
}
.price {
  font-size: 42px;
  line-height: 1.25;
  font-weight: 650;
  letter-spacing: -1.2px;
}
.change {
  font-size: 16px;
  font-weight: 600;
}
.range {
  width: clamp(300px, 32%, 440px);
}
.line {
  position: relative;
  height: 5px;
  border-radius: 5px;
  background: #e8edf0;
  margin: 6px 5px;
}
i {
  position: absolute;
  top: 50%;
  transform: translate(-50%, -50%);
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: #19323b;
  box-shadow: 0 0 0 2px white;
}
.limits {
  margin-top: 10px;
}
.limits b,
.metrics b {
  display: block;
  color: #162e37;
  font-size: 15px;
}
.valuation {
  padding: 9px 14px;
  border-radius: 7px;
  background: #f6f8fa;
  margin: 16px 0;
  gap: 6px 20px;
  flex-wrap: wrap;
  font-size: 12px;
}
.valuation b {
  margin-left: auto;
  color: #08775f;
  font-weight: 550;
}
.metrics {
  display: grid;
  grid-template-columns: repeat(10, 1fr);
  gap: 10px;
  font-size: 12px;
}
.stock :deep(.up) {
  color: #df3932;
}
.stock :deep(.down) {
  color: #069968;
}
@container (width > 560px) {
  .metrics.index {
    grid-template-columns: repeat(6, minmax(0, 1fr));
  }
}
@container (max-width:900px) {
  .metrics {
    grid-template-columns: repeat(5, 1fr);
  }
}
@container (max-width:560px) {
  .snapshot {
    align-items: flex-start;
    flex-direction: column;
    gap: 14px;
  }
  .range {
    width: 100%;
  }
  .metrics {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
  .metrics > div:nth-child(5),
  .metrics > div:nth-child(6) {
    grid-column: span 2;
  }
  .valuation b {
    margin: 0;
  }
  .valuation > span {
    display: none;
  }
  .price {
    font-size: 34px;
  }
}
@media (max-width: 600px) {
  .summary {
    padding: 14px;
  }
  .top {
    gap: 6px;
  }
  .metrics b {
    font-size: 13px;
  }
}
</style>

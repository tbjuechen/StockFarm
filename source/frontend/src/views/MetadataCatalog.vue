<script setup lang="ts">
import { computed, ref, onMounted } from "vue";
import { request, count } from "../api/processes";
import SourceHealth from "../components/SourceHealth.vue";
const health = ref<InstanceType<typeof SourceHealth>>();
const props = defineProps<{ title: string; page: string }>();
interface Status {
  symbol: string;
  name: string;
  trade_date: number;
  is_trading: number;
}
interface Industry {
  industry: string | null;
  sh: number;
  sz: number;
  total: number;
}
interface Source {
  code: string;
  name: string;
  enabled: number;
  mappings: number;
  last_success_at: number | null;
}
interface Version {
  source: string;
  dataset: string;
  version: number;
  record_count: number;
  effective_date: number;
  last_sync_at: number;
}
const datasets: Record<string, string> = {
  trading_calendar: "交易日历",
  instrument_status: "交易状态",
  instruments: "证券资料",
  industries: "行业分类",
};
const dates = ref<number[]>([]),
  day = ref(""),
  status = ref(""),
  query = ref("");
const stocks = ref<Status[]>([]),
  industries = ref<Industry[]>([]),
  sources = ref<Source[]>([]),
  versions = ref<Version[]>([]);
const offset = ref(0),
  total = ref(0),
  pending = ref(false),
  error = ref("");
const limit = 50;
const groups = computed(() =>
  industries.value.filter((row) =>
    (row.industry ?? "未分类")
      .toLowerCase()
      .includes(query.value.trim().toLowerCase()),
  ),
);
function date(n: number) {
  return String(n).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
}
function stamp(n: number | null) {
  return n
    ? new Date(n).toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" })
    : "—";
}
async function load(start = 0) {
  pending.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({
      offset: String(start),
      limit: String(limit),
    });
    if (props.page === "trading-status") {
      if (day.value) params.set("trade_date", day.value);
      if (status.value) params.set("trading", status.value);
      params.set("search", query.value);
      const r = await request<{
        dates: number[];
        items: Status[];
        total: number;
      }>("metadata/trading-status?" + params);
      dates.value = r.dates;
      stocks.value = r.items;
      total.value = r.total;
    } else if (props.page === "industries") {
      industries.value = await request<Industry[]>("metadata/industries");
    } else {
      const r = await request<{
        sources: Source[];
        versions: Version[];
        total: number;
      }>("metadata/sources?" + params);
      sources.value = r.sources;
      versions.value = r.versions;
      total.value = r.total;
    }
    offset.value = start;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "查询失败";
  } finally {
    pending.value = false;
  }
}
onMounted(() => load());
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <h1>{{ title }}</h1>
      <button
        v-if="page === 'sources'"
        class="primary"
        :disabled="pending || health?.checking"
        @click="
          health?.refresh(true);
          load();
        "
      >
        {{ health?.checking ? "检测中…" : "重新检测" }}
      </button>
      <button v-else :disabled="pending" @click="load()">刷新</button>
    </div>
    <SourceHealth v-if="page === 'sources'" ref="health" />
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-else>
      <section v-if="page === 'sources'" class="scroll">
        <h2>证券代码映射</h2>
        <table>
          <thead>
            <tr>
              <th>数据源</th>
              <th>启用状态</th>
              <th>映射数量</th>
              <th>最近成功同步</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!sources.length">
              <td colspan="4">
                {{ pending ? "读取中…" : "暂无映射，请先同步证券资料" }}
              </td>
            </tr>
            <tr v-for="s in sources" :key="s.code">
              <td>{{ s.name }}</td>
              <td>{{ s.enabled ? "已启用" : "已停用" }}</td>
              <td>{{ count(s.mappings) }}</td>
              <td>{{ stamp(s.last_success_at) }}</td>
            </tr>
          </tbody>
        </table>
      </section>
      <section>
        <form v-if="page === 'trading-status'" @submit.prevent="load()">
          <select
            aria-label="交易日期"
            v-model="day"
            @change="load()"
            :disabled="pending"
          >
            <option value="">最新交易日</option>
            <option v-for="d in dates" :key="d" :value="String(d)">
              {{ date(d) }}
            </option>
          </select>
          <select
            aria-label="交易状态"
            v-model="status"
            @change="load()"
            :disabled="pending"
          >
            <option value="">全部状态</option>
            <option value="true">正常</option>
            <option value="false">停牌</option>
          </select>
          <input
            type="search"
            v-model="query"
            placeholder="证券代码或名称"
            maxlength="80"
            :disabled="pending"
            @search="load()"
          />
          <button class="primary" :disabled="pending">查询</button>
        </form>
        <form v-else-if="page === 'industries'" @submit.prevent>
          <input type="search" v-model="query" placeholder="行业代码或名称" />
          <span
            >沪深在市股票 · {{ groups.length }} 组 ·
            {{ count(groups.reduce((n, r) => n + r.total, 0)) }} 只</span
          >
        </form>
        <h2 v-else>元数据同步版本</h2>
        <div class="scroll">
          <table v-if="page === 'trading-status'">
            <thead>
              <tr>
                <th>证券代码</th>
                <th>名称</th>
                <th>交易日期</th>
                <th>交易状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in stocks" :key="r.symbol">
                <td>{{ r.symbol }}</td>
                <td>{{ r.name }}</td>
                <td>{{ date(r.trade_date) }}</td>
                <td>
                  <span
                    class="badge"
                    :class="r.is_trading ? 'succeeded' : 'failed'"
                    >{{ r.is_trading ? "正常" : "停牌" }}</span
                  >
                </td>
              </tr>
            </tbody>
          </table>
          <table v-else-if="page === 'industries'">
            <thead>
              <tr>
                <th>行业分类</th>
                <th>上交所</th>
                <th>深交所</th>
                <th>在市合计</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in groups" :key="r.industry ?? 'unknown'">
                <td>{{ r.industry ?? "未分类" }}</td>
                <td>{{ count(r.sh) }}</td>
                <td>{{ count(r.sz) }}</td>
                <td>{{ count(r.total) }}</td>
              </tr>
            </tbody>
          </table>
          <table v-else>
            <thead>
              <tr>
                <th>版本</th>
                <th>来源</th>
                <th>数据集</th>
                <th>记录数</th>
                <th>生效日期</th>
                <th>同步时间</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="v in versions"
                :key="[v.source, v.version, v.dataset].join('/')"
              >
                <td>v{{ v.version }}</td>
                <td>{{ v.source }}</td>
                <td>{{ datasets[v.dataset] ?? v.dataset }}</td>
                <td>{{ count(v.record_count) }}</td>
                <td>{{ date(v.effective_date) }}</td>
                <td>{{ stamp(v.last_sync_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div
          class="empty"
          v-if="!(page === 'industries' ? groups.length : total)"
        >
          {{ pending ? "读取中…" : "暂无匹配数据" }}
        </div>
        <footer v-if="page !== 'industries' && total">
          <span
            >{{ offset + 1 }} – {{ Math.min(offset + limit, total) }} /
            {{ count(total) }}</span
          >
          <button :disabled="pending || !offset" @click="load(offset - limit)">
            上一页
          </button>
          <button
            :disabled="pending || offset + limit >= total"
            @click="load(offset + limit)"
          >
            下一页
          </button>
        </footer>
      </section>
    </template>
  </main>
</template>
<style scoped>
section + section {
  margin-top: 18px;
}
form,
footer,
h2 {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 16px 20px;
  margin: 0;
  font-size: 14px;
}
input,
select {
  height: 38px;
  border: 1px solid #d5dfe3;
  border-radius: 6px;
  background: white;
  color: inherit;
  padding: 0 10px;
  font: inherit;
}
.primary {
  padding: 8px 18px;
}
table {
  min-width: 640px;
  table-layout: fixed;
}
td,
th {
  white-space: normal;
  overflow-wrap: anywhere;
  padding: 12px;
}
td:first-child,
th:first-child {
  padding-left: 20px;
}
footer {
  border-top: 1px solid #edf0f2;
  justify-content: flex-end;
}
</style>

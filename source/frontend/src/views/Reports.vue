<script setup lang="ts">
import { computed, ref, onMounted } from "vue";
import { request } from "../api/processes";
import {
  tabs,
  summary,
  display,
  periodName,
  type Kind,
  type ResponseData,
} from "../api/financial";
const props = defineProps<{ symbol?: string }>();
type Row = { symbol: string; name: string; records: ResponseData["records"] };
type Market = {
  periods: number[];
  period: number;
  items: Row[];
  total: number;
};
const market = ref<Market>(),
  period = ref<number>(),
  query = ref(""),
  page = ref(0),
  loading = ref(false),
  error = ref("");
const tab = ref<Kind>("indicators"),
  annual = ref(false),
  raw = ref(false),
  filter = ref("");
const history = ref<ResponseData[]>([]),
  periods = ref<number[]>([]);
const dates = computed(() =>
  periods.value.filter((n) => !annual.value || n % 10000 === 1231),
);
const size = props.symbol ? 5 : 25;
const total = computed(() =>
  props.symbol ? dates.value.length : (market.value?.total ?? 0),
);
const columns = computed(() =>
  tab.value === "indicators"
    ? [
        ...summary(undefined),
        ...Object.entries(tabs.indicators[1])
          .filter(([key]) => !summary(undefined).some((c) => c[2] === key))
          .map(([key, label]) => [label, "indicators", key] as const),
      ]
    : Object.entries(tabs[tab.value][1]).map(
        ([key, label]) => [label, tab.value, key] as const,
      ),
);
const records = computed(() => history.value.map((d) => d.records[tab.value]));
const fields = computed(() => {
  const labels: Record<string, string> = tabs[tab.value][1];
  const keys = raw.value
    ? [...new Set(records.value.flatMap((r) => Object.keys(r?.fields ?? {})))]
    : Object.keys(labels);
  return keys
    .filter((k) =>
      (k + " " + (labels[k] ?? ""))
        .toLowerCase()
        .includes(filter.value.trim().toLowerCase()),
    )
    .map((k) => [k, labels[k] ?? k]);
});
async function load(index = 0) {
  loading.value = true;
  error.value = "";
  page.value = index;
  try {
    if (props.symbol) {
      const path = "financial/reports/" + encodeURIComponent(props.symbol);
      const first = await request<ResponseData>(path);
      periods.value = first.periods;
      history.value = await Promise.all(
        dates.value
          .slice(index * size, (index + 1) * size)
          .map((n) =>
            n === first.periods[0]
              ? first
              : request<ResponseData>(path + "?period=" + n),
          ),
      );
    } else {
      market.value = await request<Market>(
        "financial/market?offset=" +
          index * size +
          "&q=" +
          encodeURIComponent(query.value.trim()) +
          (period.value ? "&period=" + period.value : ""),
      );
      period.value = market.value.period;
    }
  } catch {
    error.value = "财报读取失败，请检查服务后重试。";
  } finally {
    loading.value = false;
  }
}
onMounted(() => load());
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <div>
        <h1>{{ symbol ? symbol + " · 财报对比" : "财务数据" }}</h1>
        东方财富 F10 · 本地已入库数据 · 金额按原币展示
      </div>
      <a :href="symbol ? '#/reports' : '#/financial'"
        >{{ symbol ? "返回全市场" : "财务回补" }} →</a
      >
    </div>
    <section>
      <nav>
        <button
          v-for="(entry, k) in tabs"
          :key="k"
          :aria-pressed="tab === k"
          @click="
            tab = k;
            filter = '';
          "
        >
          {{ entry[0] }}
        </button>
      </nav>
      <form @submit.prevent="!symbol && load()">
        <template v-if="!symbol">
          <select
            v-model="period"
            aria-label="报告期"
            @change="load()"
            :disabled="loading"
          >
            <option v-for="p in market?.periods" :key="p" :value="p">
              {{ periodName(p) }}
            </option>
          </select>
          <input
            type="search"
            v-model="query"
            maxlength="80"
            placeholder="股票代码或简称"
            aria-label="股票代码或简称"
          />
          <button class="primary" :disabled="loading">查询</button>
        </template>
        <template v-else>
          <select
            v-model="annual"
            aria-label="频率"
            @change="load()"
            :disabled="loading"
          >
            <option :value="false">按报告期</option>
            <option :value="true">只看年报</option>
          </select>
          <label><input type="checkbox" v-model="raw" />全部原始字段</label>
          <input
            type="search"
            v-model="filter"
            placeholder="筛选指标或字段"
            aria-label="筛选指标或字段"
          />
          <a :href="'#/stock/' + symbol">个股看板 ↗</a>
        </template>
        <small v-if="!loading && !error"
          >共 {{ total.toLocaleString() }} {{ symbol ? "期" : "只股票" }}</small
        >
      </form>
      <p v-if="loading">正在读取财报…</p>
      <p v-else-if="error" role="alert">
        {{ error }} <button @click="load()">重试</button>
      </p>
      <p v-else-if="!total">
        暂无匹配的财务数据。<a href="#/financial">前往回补</a>
      </p>
      <div class="scroll" v-else-if="!symbol" :key="tab">
        <table>
          <thead>
            <tr>
              <th>股票 / 代码</th>
              <th v-for="[label, , key] in columns" :key="key">{{ label }}</th>
              <th>公告日期</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in market?.items" :key="row.symbol">
              <td>
                <a :href="'#/reports/' + row.symbol"
                  >{{ row.name || row.symbol
                  }}<small>{{ row.symbol }}</small></a
                >
              </td>
              <td v-for="[, kind, key] in columns" :key="key">
                {{ display(row.records[kind], key === "TOTAL_OPERATE_INCOME" ? summary(row.records.income)[0][2] : key, kind) }}
              </td>
              <td>
                {{
                  String(row.records[tab]?.notice ?? "—").replace(
                    /(....)(..)(..)/,
                    "$1-$2-$3",
                  )
                }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="scroll" v-else :key="tab + raw.toString()">
        <table>
          <thead>
            <tr>
              <th>财务指标</th>
              <th v-for="(r, i) in records" :key="i">
                {{ periodName(dates[page * size + i])
                }}<small>{{ r?.dataset ?? "暂无报表" }}</small>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="[key, label] in fields" :key="key">
              <td :title="key">
                {{ label }}<small v-if="raw && label !== key">{{ key }}</small>
              </td>
              <td v-for="(r, i) in records" :key="i">
                {{ raw ? (r?.fields[key] ?? "—") : display(r, key, tab) }}
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!fields.length">无匹配字段</p>
      </div>
      <footer v-if="total && !loading && !error">
        <span>— 表示缺失</span
        ><button :disabled="!page" @click="load(page - 1)">上一页</button
        >{{ page + 1 }} / {{ Math.ceil(total / size)
        }}<button
          :disabled="(page + 1) * size >= total"
          @click="load(page + 1)"
        >
          下一页
        </button>
      </footer>
    </section>
  </main>
</template>
<style scoped>
main {
  min-width: 0;
}
.heading,
form,
footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
a {
  color: #08775f;
  text-decoration: none;
  font-weight: 600;
}
nav {
  overflow: auto;
  gap: 18px;
  padding: 0 18px;
}
nav button {
  height: 100%;
  white-space: nowrap;
  border: 0;
  background: none;
  color: #657682;
  font-weight: 600;
}
nav button[aria-pressed="true"] {
  color: #08775f;
  border-bottom: 3px solid;
}
form,
footer,
p {
  padding: 15px 20px;
  font-size: 13px;
  color: #617681;
}
select,
input[type="search"],
footer button {
  padding: 8px 10px;
  background: white;
  border: 1px solid #d7e4e2;
  border-radius: 7px;
  color: #19353e;
}
.scroll {
  overflow: auto;
  max-height: 66vh;
}
table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  table-layout: auto;
  min-width: 760px;
  font-size: 13px;
}
th,
td {
  padding: 12px 16px;
  text-align: right;
  white-space: nowrap;
  border-bottom: 1px solid #edf2f2;
  background: white;
}
th {
  position: sticky;
  top: 0;
  background: #f4f8f8;
  z-index: 2;
  color: #536974;
}
td:first-child,
th:first-child {
  position: sticky;
  left: 0;
  text-align: left;
  box-shadow: 2px 0 5px #1231;
  max-width: 190px;
  white-space: normal;
  overflow-wrap: anywhere;
}
td:first-child {
  z-index: 1;
  min-width: 126px;
  font-weight: 600;
}
th:first-child {
  z-index: 3;
}
tr:hover td {
  background: #f0faf7;
}
small {
  display: block;
  letter-spacing: 0;
  font-weight: 400;
}
footer span {
  margin-right: auto;
}
footer button:disabled {
  opacity: 0.45;
}
@media (max-width: 600px) {
  form,
  footer {
    padding: 12px;
    gap: 8px;
  }
  nav {
    gap: 6px;
    padding: 0 8px;
  }
  td:first-child {
    max-width: 126px;
  }
  footer span {
    display: none;
  }
}
</style>

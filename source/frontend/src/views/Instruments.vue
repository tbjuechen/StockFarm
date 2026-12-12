<script setup lang="ts">
import { onMounted, ref } from "vue";
import { request } from "../api/processes";
interface Instrument {
  symbol: string;
  name: string;
  industry: string | null;
  status: string;
  list_date: number | null;
  trade_date: number | null;
  is_trading: number | null;
}
const rows = ref<Instrument[]>([]);
const offset = ref(0),
  limit = 50;
const includeDelisted = ref(false),
  more = ref(false),
  loading = ref(false),
  error = ref("");
function formatDate(value: number | null) {
  const date = String(value);
  if (!/^\d{8}$/.test(date)) return "—";
  return `${date.slice(0, 4)}-${date.slice(4, 6)}-${date.slice(6)}`;
}

async function load(start: number) {
  loading.value = true;
  error.value = "";
  try {
    const data = await request<Instrument[]>(
      `metadata/instruments?limit=${limit + 1}&offset=${start}&include_delisted=${includeDelisted.value}`,
    );
    more.value = data.length > limit;
    rows.value = data.slice(0, limit);
    offset.value = start;
  } catch (e) {
    rows.value = [];
    more.value = false;
    offset.value = 0;
    error.value = e instanceof Error ? e.message : "查询失败";
  } finally {
    loading.value = false;
  }
}
onMounted(() => load(0));
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <div>
        <h1>证券列表</h1>
        <span>沪深 A 股 · 本地元数据</span>
      </div>
      <label
        ><input
          type="checkbox"
          v-model="includeDelisted"
          :disabled="loading"
          @change="load(0)"
        />
        包含退市股票</label
      >
    </div>
    <section>
      <nav>
        <button :disabled="loading" @click="load(offset)">刷新列表</button>
        <small v-if="rows.length"
          >{{ offset + 1 }} – {{ offset + rows.length }} 条</small
        >
        <button :disabled="loading || !offset" @click="load(offset - limit)">
          上一页
        </button>
        <button :disabled="loading || !more" @click="load(offset + limit)">
          下一页
        </button>
      </nav>
      <div class="scroll">
        <table>
          <colgroup>
            <col class="symbol" />
            <col class="name" />
            <col />
            <col class="date" span="2" />
            <col class="status" />
          </colgroup>
          <thead>
            <tr>
              <th>证券代码</th>
              <th>名称</th>
              <th>行业</th>
              <th>上市日期</th>
              <th>交易日期</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in rows" :key="r.symbol">
              <td>
                <a :href="'#/stock/' + r.symbol">{{ r.symbol }}</a>
              </td>
              <td>{{ r.name }}</td>
              <td>{{ r.industry ?? "—" }}</td>
              <td>{{ formatDate(r.list_date) }}</td>
              <td>{{ formatDate(r.trade_date) }}</td>
              <td>
                {{
                  r.status === "DELISTED"
                    ? "已退市"
                    : r.is_trading === 1
                      ? "正常"
                      : r.is_trading === 0
                        ? "停牌"
                        : "未知"
                }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="empty" v-if="!rows.length">
        {{
          loading
            ? "读取中…"
            : error || "暂无证券数据，请在进程管理中同步元数据。"
        }}
      </div>
    </section>
  </main>
</template>
<style scoped>
a {
  color: #08775f;
  text-decoration: none;
  font-weight: 550;
}
a:hover {
  text-decoration: underline;
}
nav button {
  margin: 0 0 0 12px;
  white-space: nowrap;
}
nav button:first-child {
  margin: 0 auto 0 0;
}
.wrap {
  width: 92%;
}
.scroll {
  container-type: inline-size;
}
table {
  table-layout: fixed;
  min-width: 640px;
}
.symbol {
  width: clamp(104px, 14cqw, 180px);
}
.name {
  width: clamp(100px, 15cqw, 210px);
}
.date {
  width: clamp(106px, 15cqw, 180px);
}
.status {
  width: clamp(74px, 10cqw, 140px);
}
th,
td {
  padding-inline: clamp(10px, 2cqw, 22px);
}
td {
  padding-block: 10px;
  white-space: normal;
  overflow-wrap: anywhere;
}
</style>

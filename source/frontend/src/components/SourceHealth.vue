<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { count, request } from "../api/processes";

export interface Source {
  code: string;
  name: string;
  enabled: number;
  mappings: number;
  last_success_at: number | null;
}
const props = defineProps<{ sources: Source[] }>();
const providers = [
  { code: "tencent", name: "腾讯财经", usage: "报价、分时与分钟采样" },
  { code: "tdx", name: "通达信", usage: "历史日 K 量价" },
  { code: "qlib", name: "Qlib", usage: "复权参考、估值与市值" },
  { code: "baostock", name: "BaoStock", usage: "元数据、日 K 与复权事件" },
  { code: "eastmoney", name: "东方财富 F10", usage: "三大报表与主要指标" },
  { code: "csindex", name: "中证指数", usage: "指数成分名单" },
];
const labels = {
  ok: "可用",
  restricted: "访问受限",
  error: "异常",
  unknown: "未确认",
  busy: "同步中",
};
interface Health {
  code: string;
  state: keyof typeof labels;
  detail: string;
  checked_at: number | null;
  elapsed_ms: number | null;
}
const results = ref<Record<string, Health>>({});
const rows = computed(() =>
  providers.map((p) => ({
    ...p,
    health: results.value[p.code],
    mapping: props.sources.find((s) => s.code === p.code),
  })),
);
const checking = ref(false);
const error = ref("");
const intervalMinutes = 5;
let nextCheck = 0;
let timer: number,
  disposed = false;
function time(value?: number | null, full = false) {
  return value
    ? new Date(value)
        .toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" })
        .slice(full ? 0 : 5)
    : "—";
}
function visible() {
  if (!document.hidden && Date.now() >= nextCheck) refresh();
}
async function refresh(manual = false) {
  if (checking.value || document.hidden) return;
  clearTimeout(timer);
  checking.value = true;
  error.value = "";
  try {
    const rows = await request<Health[]>(
      "metadata/sources/health" + (manual ? "?refresh=true" : ""),
    );
    results.value = Object.fromEntries(rows.map((r) => [r.code, r]));
  } catch {
    results.value = {};
    error.value = "无法读取检测结果，请检查后端连接。";
  } finally {
    checking.value = false;
    if (!disposed) {
      const delay = intervalMinutes * 60_000;
      nextCheck = Date.now() + delay;
      timer = window.setTimeout(() => refresh(), delay);
    }
  }
}
onMounted(() => {
  refresh();
  document.addEventListener("visibilitychange", visible);
});
onUnmounted(() => {
  disposed = true;
  clearTimeout(timer);
  document.removeEventListener("visibilitychange", visible);
});
defineExpose({ refresh, checking });
</script>
<template>
  <section :aria-busy="checking" aria-label="数据源状态与证券代码映射">
    <p v-if="error" role="alert">{{ error }}</p>
    <table>
      <thead>
        <tr>
          <th>数据源</th>
          <th>可用性</th>
          <th>检测结果</th>
          <th>代码映射</th>
          <th>最近成功同步</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="{ code, name, usage, health, mapping } in rows" :key="code">
          <td class="provider">
            <b>{{ name }}</b><span class="sub">{{ usage }}</span>
          </td>
          <td class="health">
            <span class="state" :class="health?.state">{{
              health ? labels[health.state] : checking ? "检测中" : "未确认"
            }}</span>
            <span class="sub" v-if="health?.elapsed_ms != null"
              >{{ health.elapsed_ms }} ms</span
            >
            <span class="sub" v-else-if="code === 'baostock'">最近任务</span>
          </td>
          <td class="detail">
            <span>{{ health?.detail ?? "—" }}</span>
            <span class="sub" :title="time(health?.checked_at, true)">{{
              time(health?.checked_at)
            }}</span>
          </td>
          <td class="mapping" :class="{ missing: !mapping }">
            <template v-if="mapping"
              ><span class="mobile">映射 </span>{{ count(mapping.mappings)
              }}<span class="sub">{{
                mapping.enabled ? "已启用" : "已停用"
              }}</span></template
            >
            <template v-else>—</template>
          </td>
          <td class="sync" :class="{ missing: !mapping?.last_success_at }">
            <span class="mobile">上次同步 </span
            >{{ time(mapping?.last_success_at, true) }}
          </td>
        </tr>
      </tbody>
    </table>
    <footer>
      <span
        >每 {{ intervalMinutes }} 分钟更新 · 整包仅查文件头 · BaoStock
        复用任务结果</span
      ><a href="#/processes">进程日志 →</a>
    </footer>
  </section>
</template>
<style scoped>
section {
  container-type: inline-size;
}
table {
  min-width: 0;
  table-layout: fixed;
}
th,
td {
  padding: 7px 12px;
  line-height: 1.45;
}
th:first-child,
td:first-child {
  padding-left: 18px;
  width: 23%;
}
th:nth-child(2) {
  width: 15%;
}
th:nth-child(4) {
  width: 13%;
}
th:last-child {
  width: 174px;
}
.detail,
.provider {
  white-space: normal;
  overflow-wrap: anywhere;
}
.sub {
  display: block;
  font-size: 12px;
  color: #637983;
  margin-top: 1px;
}
.state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  color: #617582;
}
.state::before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}
.ok {
  color: #05765c;
}
.error {
  color: #b43636;
}
.restricted {
  color: #a05807;
}
.busy {
  color: #2353aa;
}
.missing {
  color: #81919a;
}
footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  flex-wrap: wrap;
  padding: 8px 18px;
  font-size: 12px;
  color: #627780;
  border-top: 1px solid #e8eef0;
  background: #fafcfc;
}
a {
  color: #08775f;
  text-decoration: none;
}
p {
  margin: 8px 18px;
}
.mobile {
  display: none;
}
@container (max-width:850px) {
  th,
  td {
    padding-inline: 7px;
    font-size: 12px;
  }
  th:first-child,
  td:first-child {
    padding-left: 12px;
  }
  th:last-child {
    width: 95px;
  }
  .sync {
    white-space: normal;
  }
}
@container (max-width:690px) {
  table,
  tbody {
    display: block;
  }
  thead,
  .missing {
    display: none;
  }
  tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 4px 8px;
    padding: 10px 14px;
  }
  tr + tr {
    border-top: 1px solid #e8eef0;
  }
  td,
  td:first-child {
    padding: 0;
    border: none;
    width: auto;
  }
  .mobile,
  .sub {
    display: inline;
  }
  .sub {
    margin-left: 7px;
  }
  .provider b {
    font-size: 13px;
  }
  .health {
    text-align: right;
  }
  .detail {
    grid-column: 1/-1;
    display: flex;
    justify-content: space-between;
    flex-wrap: wrap;
    color: #516977;
  }
  .detail .sub {
    margin: 0;
  }
  .sync {
    text-align: right;
    white-space: nowrap;
  }
  .mapping,
  .sync {
    color: #526d77;
  }
  footer {
    padding: 8px 14px;
  }
}
@container (max-width:440px) {
  .provider .sub {
    display: block;
    margin: 0;
  }
  .sync {
    grid-column: 1/-1;
    text-align: left;
  }
  .mapping:not(.missing) {
    grid-column: 1/-1;
  }
}
</style>

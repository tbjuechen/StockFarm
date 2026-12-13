<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { request } from "../api/processes";

const providers = [
  { code: "tencent", name: "腾讯财经", usage: "实时快照与分时" },
  { code: "tdx", name: "通达信", usage: "历史日 K 量价" },
  { code: "qlib", name: "Qlib", usage: "复权参考、估值与市值" },
  { code: "baostock", name: "BaoStock", usage: "元数据、日 K 与复权事件" },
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
const checking = ref(false);
const error = ref("");
let timer: number,
  disposed = false;
function time(value?: number | null) {
  return value
    ? new Date(value)
        .toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" })
        .slice(5)
    : "—";
}
function visible() {
  if (!document.hidden) refresh();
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
    if (!disposed) timer = window.setTimeout(visible, 60000);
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
  <section :aria-busy="checking" aria-label="数据源可用性">
    <header>
      <h2>可用性检测</h2>
      <span>{{ checking ? "正在检测…" : "每分钟更新 · 结果缓存 60 秒" }}</span>
    </header>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-for="p in providers" :key="p.code" class="provider">
      <div class="name">
        <b>{{ p.name }}</b><span>{{ p.usage }}</span>
      </div>
      <div>
        <span class="state" :class="results[p.code]?.state">{{
          results[p.code]
            ? labels[results[p.code].state]
            : checking
              ? "检测中"
              : "未确认"
        }}</span>
      </div>
      <div class="detail">{{ results[p.code]?.detail ?? "—" }}</div>
      <div class="timing">
        <b v-if="results[p.code]?.elapsed_ms != null"
          >{{ results[p.code].elapsed_ms }} ms</b
        >
        <b v-else-if="p.code === 'baostock'">最近任务</b>
        <span>{{ time(results[p.code]?.checked_at) }}</span>
      </div>
    </div>
    <footer>
      整包仅检查文件头。BaoStock 复用元数据任务结果，不额外登录。<a
        href="#/processes"
        >查看进程日志 →</a
      >
    </footer>
  </section>
</template>
<style scoped>
header,
footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
  padding: 14px 20px;
  font-size: 12px;
  color: #627780;
}
h2 {
  margin: 0;
  color: #152d35;
  font-size: 15px;
}
.provider {
  display: grid;
  grid-template-columns: minmax(165px, 1fr) 112px minmax(180px, 2fr) 132px;
  gap: 12px;
  align-items: center;
  padding: 15px 20px;
  border-top: 1px solid #e8eef0;
}
.name,
.timing {
  display: grid;
  gap: 3px;
}
.name span,
.timing span {
  font-size: 12px;
  color: #647983;
}
.timing {
  text-align: right;
  font-size: 13px;
}
.detail {
  font-size: 13px;
  overflow-wrap: anywhere;
  color: #415962;
}
.state {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  white-space: nowrap;
  font-weight: 600;
  font-size: 13px;
  padding: 4px 10px;
  border-radius: 20px;
  color: #596e76;
  background: #eff3f5;
}
.state:before {
  content: "";
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}
.ok {
  color: #05765c;
  background: #e6f6ef;
}
.error {
  color: #b43636;
  background: #fdefef;
}
.restricted {
  color: #95540a;
  background: #fff3dc;
}
.busy {
  color: #2353aa;
  background: #e9f2ff;
}
footer {
  border-top: 1px solid #e8eef0;
  background: #fafcfc;
}
a {
  color: #08775f;
  text-decoration: none;
}
p {
  margin: 0 20px 12px;
}
@media (max-width: 990px) {
  .provider {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 8px;
  }
  .provider > div:nth-child(2) {
    text-align: right;
  }
  .timing {
    font-size: 12px;
  }
}
@media (max-width: 500px) {
  .provider,
  header,
  footer {
    padding: 12px 14px;
  }
  .timing {
    display: flex;
    gap: 8px;
    grid-column: 1/-1;
    text-align: left;
  }
  .detail {
    grid-column: 1/-1;
  }
}
</style>

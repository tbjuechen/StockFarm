<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import { request } from "../api/processes";
const props = defineProps<{ symbol: string }>();
import {
  periodName,
  tabs,
  type Kind,
  type ResponseData,
} from "../api/financial";
const emit = defineEmits<{ latest: [data: ResponseData] }>();
const tab = ref<Kind>("indicators"),
  data = ref<ResponseData>(),
  period = ref<number>(),
  loading = ref(false),
  error = ref(""),
  query = ref("");
const current = computed(() => data.value?.records[tab.value]);
const currency = computed(() => {
  const raw = current.value?.fields.CURRENCY;
  const code = typeof raw === "string" ? raw.trim() : "";
  if (!code) return "来源未注明";
  const names = new Map([
    ["CNY", "人民币"],
    ["USD", "美元"],
    ["HKD", "港元"],
  ]);
  return names.has(code) ? names.get(code) + " " + code : code;
});
const fields = computed(() =>
  Object.entries(current.value?.fields ?? {}).filter(([key]) =>
    key.includes(query.value.trim().toUpperCase()),
  ),
);
function date(n: number) {
  return String(n).replace(/(....)(..)(..)/, "$1-$2-$3");
}
function format(v: string | number | null | undefined) {
  if (v == null || v === "" || !Number.isFinite(Number(v))) return "—";
  const n = Number(v);
  if (tab.value === "indicators") return n.toFixed(2) + "%";
  const scale = Math.abs(n) >= 1e8 ? 1e8 : Math.abs(n) >= 1e4 ? 1e4 : 1;
  return (
    (n / scale).toLocaleString("zh-CN", { maximumFractionDigits: 2 }) +
    (scale === 1e8 ? " 亿" : scale === 1e4 ? " 万" : "")
  );
}
async function load(selected?: number) {
  loading.value = true;
  error.value = "";
  try {
    const result = await request<ResponseData>(
      "financial/reports/" +
        encodeURIComponent(props.symbol) +
        (selected ? "?period=" + selected : ""),
    );
    if (!selected) emit("latest", result);
    data.value = result;
    period.value = selected ?? result.periods[0];
  } catch {
    error.value = "财务报表读取失败，请重试";
  } finally {
    loading.value = false;
  }
}
onMounted(() => load());
</script>
<template>
  <section class="financial">
    <header>
      <h2>财务摘要</h2>

      <small>东方财富 F10</small>
      <select
        v-if="data?.periods.length"
        v-model="period"
        aria-label="报告期"
        :disabled="loading"
        @change="load(period)"
      >
        <option v-for="p in data.periods" :key="p" :value="p">
          {{ periodName(p) }}
        </option>
      </select>
      <button
        aria-label="刷新至最新"
        title="刷新至最新"
        :disabled="loading"
        @click="load()"
      >
        <svg
          width="15"
          height="15"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          aria-hidden="true"
        >
          <path d="M20 11a8 8 0 1 0-2 6M20 4v7h-7" /></svg
        >最新
      </button>
    </header>
    <p v-if="loading">正在读取财务报表…</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!data?.periods.length">
      本地暂无该股财务报表。<a href="#/financial">前往财务回补</a>
    </p>
    <template v-else>
      <nav aria-label="财务报表类型">
        <button
          v-for="(entry, key) in tabs"
          :key="key"
          :aria-pressed="tab === key"
          @click="
            tab = key;
            query = '';
          "
        >
          {{ entry[0] }}
        </button>
        <a :href="'#/reports/' + symbol">多期对比 ↗</a>
      </nav>
      <template v-if="current">
        <div class="metrics">
          <div v-for="(label, key) in tabs[tab][1]" :key="key">
            {{ label }}
            <strong
              :class="{
                rise: label.endsWith('同比') && Number(current.fields[key]) > 0,
                fall: label.endsWith('同比') && Number(current.fields[key]) < 0,
              }"
              >{{
                label.endsWith("同比") && Number(current.fields[key]) > 0
                  ? "+"
                  : ""
              }}{{ format(current.fields[key]) }}</strong
            >
          </div>
        </div>
        <div class="notes">
          <span>公告日 {{ current.notice ? date(current.notice) : "—" }}</span>
          <span v-if="tab !== 'indicators'"
            >{{ tab === "balance" ? "期末余额" : "年初至报告期末" }} ·
            {{ currency }}（原币）</span
          >
          <span>— 表示缺失</span>
        </div>
        <details>
          <summary>
            原始字段 <small>{{ current.dataset }}</small>
          </summary>
          <input
            v-model="query"
            placeholder="搜索字段代码"
            aria-label="搜索字段代码"
          />
          <div class="fields">
            <div v-for="[k, v] in fields" :key="k">
              {{ k }}<b>{{ v ?? "—" }}</b>
            </div>
            <p v-if="!fields.length">无匹配字段</p>
          </div>
        </details>
      </template>
      <p v-else>该报告期暂无{{ tabs[tab][0] }}。</p>
    </template>
  </section>
</template>
<style scoped>
.financial {
  margin-top: 16px;
  padding: 20px;
  border: 1px solid #dfe8eb;
  background: white;
  border-radius: 14px;
  font-size: 13px;
  color: #607480;
  min-width: 0;
}
header,
nav,
.notes,
header button {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
h2 {
  margin: 0;
  font-size: 17px;
  color: #152d35;
}
small {
  margin: 0;
  font-weight: 400;
}
header select {
  margin-left: auto;
}
header button,
select,
input {
  border: 1px solid #dce6e7;
  border-radius: 7px;
  background: white;
  color: #37545a;
  font: inherit;
  padding: 0 10px;
  height: 32px;
}
header button {
  gap: 4px;
}
header button:hover {
  background: #f2faf7;
}
nav {
  height: auto;
  margin-top: 12px;
  padding: 0;
  gap: 24px;
  border-bottom: 1px solid #e5ecee;
}
nav button {
  border: 0;
  border-radius: 0;
  background: none;
  padding: 12px 0;
  color: #647681;
  font-size: 13px;
  height: auto;
  border-bottom: 2px solid transparent;
}
nav button[aria-pressed="true"],
nav button:hover {
  color: #08775f;
  border-color: currentColor;
  background: none;
}
nav a {
  margin-left: auto;
  font-weight: 600;
}
a {
  text-decoration: none;
}
a:hover {
  text-decoration: underline;
}
.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin: 6px 0;
}
.metrics > div {
  padding: 16px 8px;
  overflow-wrap: anywhere;
}
.metrics > div:nth-child(n + 5) {
  border-top: 1px solid #edf2f2;
}
strong {
  display: block;
  font-size: 20px;
  color: #18343b;
  margin-top: 4px;
  line-height: 1.35;
  letter-spacing: 0;
}
.rise {
  color: #c54843;
}
.fall {
  color: #088064;
}
.notes {
  font-size: 12px;
  color: #71838c;
  padding: 10px;
  background: #f6f9fa;
  border-radius: 6px;
  gap: 4px 16px;
}
details {
  margin-top: 14px;
}
summary small {
  margin-left: 6px;
  font-size: 11px;
}
@container (max-width:680px) {
  .metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .metrics > div:nth-child(n + 3) {
    border-top: 1px solid #edf2f2;
  }
  .metrics > div {
    padding: 12px 2px;
  }
  strong {
    font-size: 17px;
  }
  header small {
    display: none;
  }
  nav {
    gap: 0;
    justify-content: space-between;
  }
  nav button {
    font-size: 12px;
  }
  nav a {
    position: absolute;
    right: 16px;
    top: 16px;
  }
  header {
    padding-right: 0;
  }
  h2 {
    width: 100%;
  }
  header select {
    margin: 0;
  }
}
.financial {
  container-type: inline-size;
  position: relative;
}
@media (max-width: 600px) {
  .financial {
    padding: 14px;
  }
}
summary,
a {
  cursor: pointer;
  color: #08775f;
}
input {
  margin: 12px 0;
  max-width: 100%;
}
.fields {
  max-height: 300px;
  overflow: auto;
}
.fields div {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  overflow-wrap: anywhere;
  padding: 8px 0;
  border-bottom: 1px solid #edf1f2;
}
</style>

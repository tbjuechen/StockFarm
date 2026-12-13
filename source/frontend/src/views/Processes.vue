<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import PerformanceStrip from "../components/PerformanceStrip.vue";
import DailyProgress from "../components/DailyProgress.vue";
import DailyBackfill from "../components/DailyBackfill.vue";
import SyncMetadata from "../components/SyncMetadata.vue";
import ProcessLogs from "../components/ProcessLogs.vue";
import DownloadProgress from "../components/DownloadProgress.vue";
import {
  states,
  count,
  request,
  type PerformanceSample,
  type Run,
} from "../api/processes";
const busySources = ref<string[]>([]);
const sample = ref<PerformanceSample | null>();
const runs = ref<Run[]>([]);
const expanded = ref(new Set<string>());
const logRun = ref<Run>();
function toggle(id: string) {
  if (expanded.value.has(id)) expanded.value.delete(id);
  else expanded.value.add(id);
}
const clock = ref(Date.now()),
  online = ref(false),
  busy = ref(false),
  error = ref(""),
  filter = ref("全部");
const modal = ref<"metadata" | "daily">(),
  total = ref(0),
  active = ref(0),
  offset = ref(0);
const limit = 20;
const filtered = computed(() =>
  filter.value === "全部"
    ? total.value
    : filter.value === "进行中"
      ? active.value
      : total.value - active.value,
);
function show(f: string, start = 0) {
  filter.value = f;
  offset.value = start;
  refresh();
}
function started() {
  modal.value = undefined;
  show("全部");
}
const time = (ms: number) =>
  new Date(ms).toLocaleString("sv-SE", {
    hour12: false,
    timeZone: "Asia/Shanghai",
  });
function elapsed(r: Run) {
  const sec = Math.max(
    0,
    Math.floor(((r.finished_at || clock.value) - r.started_at) / 1000),
  );
  return Math.floor(sec / 60) + "m " + (sec % 60) + "s";
}
let timer: number,
  sequence = 0,
  stopped = false;
async function refresh() {
  clearTimeout(timer);
  const seq = ++sequence;
  try {
    const scope =
      filter.value === "全部"
        ? "all"
        : filter.value === "进行中"
          ? "active"
          : "finished";
    const result = await request<{
      total: number;
      active: number;
      busy_sources?: string[];
      items: Run[];
      performance: PerformanceSample | null;
    }>(
      `processes/history?performance=true&scope=${scope}&limit=${limit}&offset=${offset.value}`,
    );
    const data = result.items;
    if (seq !== sequence) return;
    sample.value = result.performance;
    total.value = result.total;
    active.value = result.active;
    busySources.value = result.busy_sources ?? [];
    if (!data.length && offset.value) {
      show(filter.value);
      return;
    }
    runs.value = data;
    clock.value = Date.now();
    online.value = true;
    for (const id of expanded.value) {
      if (!data.some((r) => r.id === id)) expanded.value.delete(id);
    }
  } catch {
    if (seq === sequence) online.value = false;
  } finally {
    if (!stopped && seq === sequence) timer = window.setTimeout(refresh, 1000);
  }
}
function cancel(id: string) {
  return submitTask(
    "processes/" + id + "/cancel",
    "立即停止下载并丢弃本次未提交的数据？",
  );
}
function pipeline(action: "bootstrap" | "update") {
  return submitTask(
    "daily/pipeline/" + action,
    action === "bootstrap"
      ? "同步元数据，导入通达信历史量价和 Qlib 因子、估值。首次需下载数 GB 文件，继续吗？"
      : "更新最近一个已开放的交易日，并同步 Qlib。缺少匹配增量时会下载全量包，继续吗？",
  );
}
async function submitTask(path: string, message: string) {
  if (!confirm(message)) return;
  busy.value = true;
  error.value = "";
  try {
    await request(path, "POST");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "请求失败";
  } finally {
    busy.value = false;
    await refresh();
  }
}
onMounted(() => {
  if (location.hash === "#/daily") {
    history.replaceState(null, "", "#/processes");
    modal.value = "daily";
  }
  refresh();
});
onUnmounted(() => {
  stopped = true;
  clearTimeout(timer);
});
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <div>
        <h1>进程管理</h1>
        <span
          ><span :class="{ off: !online }">{{
            online ? "已连接" : "连接中"
          }}</span>
          · {{ active }} 个进行中　·　{{ total - active }} 个已结束</span
        >
      </div>
      <div class="actions">
        <button
          class="primary"
          :disabled="!online || busy || active > 0"
          @click="pipeline('bootstrap')"
        >
          一键初始化
        </button>
        <button
          class="primary backfill"
          :disabled="!online || busy || active > 0"
          @click="pipeline('update')"
        >
          每日增量
        </button>
        <button
          class="primary backfill"
          :disabled="!online || busy || busySources.length === 3"
          @click="modal = 'daily'"
        >
          ↓　日 K 回补
        </button>
        <button
          class="primary"
          :disabled="!online || busy || active > 0"
          @click="modal = 'metadata'"
        >
          ↻　同步元数据
        </button>
      </div>
    </div>
    <PerformanceStrip :sample="online ? sample : null" />
    <p v-if="error" role="alert">{{ error }}</p>
    <section>
      <nav>
        <button
          v-for="f in ['全部', '进行中', '已结束']"
          :key="f"
          :class="{ chosen: filter === f }"
          @click="show(f)"
        >
          {{ f }}</button><small>每秒刷新</small>
      </nav>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>进程 / PID</th>
              <th>状态</th>
              <th>当前阶段 / 下载进度</th>
              <th>启动时间</th>
              <th>耗时</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody v-for="r in runs" :key="r.id">
            <tr
              class="process-row"
              @click="toggle(r.id)"
              :class="{ selected: expanded.has(r.id) }"
            >
              <td>
                <button
                  class="disclosure"
                  :aria-expanded="expanded.has(r.id)"
                  :aria-controls="'details-' + r.id"
                  @click.stop="toggle(r.id)"
                >
                  <svg
                    width="16"
                    height="16"
                    viewBox="0 0 16 16"
                    aria-hidden="true"
                  >
                    <path
                      d="m6 3 5 5-5 5"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="1.8"
                      stroke-linejoin="round"
                      stroke-linecap="round"
                    />
                  </svg>
                  <span
                    ><b>{{ r.name }}</b
                    ><span class="scope">{{
                      r.options?.source === "update"
                        ? "最近交易日 · BaoStock + Qlib"
                        : r.options?.source === "bootstrap"
                          ? "历史量价 · 通达信 + Qlib"
                          : r.options?.start
                            ? (r.options.mode === "full" ? "全量" : "增量") +
                              " · " +
                              r.options.start +
                              " 至 " +
                              r.options.end
                            : r.stages.slice(1, -3).join("、")
                    }}</span
                    ><span class="muted"
                      >{{ r.trigger }}　PID {{ r.pid ?? "—" }}</span
                    ></span
                  >
                </button>
              </td>
              <td>
                <span class="badge" :class="r.state">{{
                  states[r.state]
                }}</span>
              </td>
              <td>
                <div class="meter">
                  {{ r.stages[r.step] ?? "完成" }}
                  <span v-if="r.transfers[r.step]?.unit === 'bytes'">
                    {{ (r.transfers[r.step].rows / 1048576).toFixed(1) }}
                    <template v-if="r.transfers[r.step].total">
                      /
                      {{
                        ((r.transfers[r.step].total ?? 0) / 1048576).toFixed(1)
                      }}</template
                    >
                    MiB</span
                  >
                  <span v-else-if="r.options?.start && r.transfers[r.step]"
                    >{{ r.transfers[r.step].pages }} /
                    {{ r.transfers[r.step].total }}
                    {{
                      r.transfers[r.step].unit === "stock"
                        ? "只"
                        : r.options.strategy === "stock" && r.step === 1
                          ? "批"
                          : "天"
                    }}</span
                  ><span v-else-if="r.transfers[r.step]"
                    >{{ count(r.transfers[r.step].rows) }} 条 ·
                    {{ r.transfers[r.step].pages }} 页</span
                  >
                  <span v-else>{{ r.step }} / {{ r.stages.length }}</span>
                </div>
                <progress
                  v-if="r.transfers[r.step]?.total"
                  :value="
                    r.options?.start
                      ? r.transfers[r.step].pages
                      : r.transfers[r.step].rows
                  "
                  :max="r.transfers[r.step].total ?? 1"
                />
                <div v-else-if="r.transfers[r.step]" class="muted">
                  {{ r.transfers[r.step].cursor ?? "等待首批数据" }}
                </div>
                <progress v-else :value="r.step" :max="r.stages.length" />
              </td>
              <td :title="new Date(r.started_at).toLocaleString()">
                {{ time(r.started_at).split(" ")[0] }}
                <div class="muted">{{ time(r.started_at).split(" ")[1] }}</div>
              </td>
              <td>{{ elapsed(r) }}</td>
              <td>
                <button
                  class="log-button"
                  aria-haspopup="dialog"
                  @click.stop="logRun = r"
                >
                  <svg
                    width="14"
                    height="14"
                    viewBox="0 0 16 16"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="1.4"
                    aria-hidden="true"
                  >
                    <rect x="2" y="1.5" width="12" height="13" rx="2" />
                    <path d="M5 5h6M5 8h6M5 11h4" /></svg
                  >日志</button
                ><button
                  class="stop"
                  v-if="['running', 'starting'].includes(r.state)"
                  :disabled="busy || !online"
                  @click.stop="cancel(r.id)"
                >
                  取消
                </button>
              </td>
            </tr>
            <tr
              v-if="expanded.has(r.id)"
              :id="'details-' + r.id"
              class="detail-row"
            >
              <td colspan="6">
                <DailyProgress
                  v-if="r.options?.start"
                  :run="r"
                  :clock="clock"
                />
                <DownloadProgress v-else :run="r" :clock="clock" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="!runs.length" class="empty">
        <div class="icon">≋</div>
        <b>{{
          !online
            ? "等待后端连接"
            : total
              ? "当前筛选下没有进程"
              : "暂无同步记录"
        }}</b>
        <p>
          {{
            !online
              ? "正在尝试重新连接"
              : total
                ? "切换筛选查看其他记录"
                : "点击「同步元数据」下载证券资料、交易日历与行业分类。"
          }}
        </p>
      </div>
      <footer v-if="filtered > limit">
        <span
          >{{ offset + 1 }} – {{ offset + runs.length }} /
          {{ count(filtered) }}</span
        >
        <button :disabled="offset === 0" @click="show(filter, offset - limit)">
          上一页
        </button>
        <button
          :disabled="offset + limit >= filtered"
          @click="show(filter, offset + limit)"
        >
          下一页
        </button>
      </footer>
    </section>
    <DailyBackfill
      :busy-sources="busySources"
      v-if="modal === 'daily'"
      @close="modal = undefined"
      @started="started"
    />
    <SyncMetadata
      v-if="modal === 'metadata'"
      @close="modal = undefined"
      @started="started"
    />
    <ProcessLogs v-if="logRun" :run="logRun" @close="logRun = undefined" />
  </main>
</template>

<style scoped>
.heading,
.actions {
  flex-wrap: wrap;
  gap: 10px;
}
.actions {
  display: flex;
}
.backfill {
  background: white;
  color: #08775f;
  border: 1px solid #b4d9d1;
}
.scope {
  display: block;
  max-width: 220px;
  white-space: normal;
  font-size: 12px;
  color: #5e767d;
  font-weight: 400;
}
footer {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  align-items: center;
  padding: 15px;
  border-top: 1px solid #edf0f2;
}
</style>

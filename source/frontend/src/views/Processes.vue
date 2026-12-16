<script setup lang="ts">
import FactorMeter from "../components/FactorMeter.vue";
import { factorStatus } from "../api/processes";
import UpdateSchedule from "../components/UpdateSchedule.vue";
import FinancialBackfill from "../components/FinancialBackfill.vue";
import { computed, onMounted, onUnmounted, ref } from "vue";
import PerformanceStrip from "../components/PerformanceStrip.vue";
import FinancialMeter from "../components/FinancialMeter.vue";
import FinancialProgress from "../components/FinancialProgress.vue";
import DailyProgress from "../components/DailyProgress.vue";
import DailyBackfill from "../components/DailyBackfill.vue";
import OfflineImport from "../components/OfflineImport.vue";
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

interface IntradayStatus {
  sources?: { watchlist: number; indices: number; foreground: number };
  closed: boolean;
  manual: boolean;
  paused: boolean;
  interval: number | null;
  pid: number | null;
  alive: boolean;
  market: {
    size: number;
    cached: number;
    batch_size: number;
    requested: number;
    received: number;
    healthy_nodes: number;
    total_nodes: number;
    last_success_at: number | null;
    error: string;
    qps: number;
  } | null;
}
const collectors = ref(
  ["priority", "market"].map((key) => ({
    key,
    status: undefined as IntradayStatus | undefined,
    busy: false,
    error: "",
  })),
);
const ready = ref({ financial: false, daily: false });
const pipelineBusy = ref(false),
  marketBusy = ref(false);
const financialBusy = ref(false);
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
const modal = ref<"metadata" | "daily" | "offline" | "financial">(),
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
  if (stopped || document.hidden) return;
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
      ready: { financial: boolean; daily: boolean };
      pipeline_busy: boolean;
      market_busy: boolean;
      financial_busy?: boolean;
      busy_sources?: string[];
      items: Run[];
      performance: PerformanceSample | null;
      resident?: Record<string, IntradayStatus>;
    }>(
      `processes/history?performance=true&scope=${scope}&limit=${limit}&offset=${offset.value}`,
    );
    const data = result.items;
    if (stopped || seq !== sequence) return;
    sample.value = result.performance;
    for (const item of collectors.value) {
      if (!item.busy) item.status = result.resident?.[item.key];
    }
    total.value = result.total;
    active.value = result.active;
    ready.value = result.ready ?? { financial: false, daily: false };
    pipelineBusy.value = result.pipeline_busy;
    marketBusy.value = result.market_busy;
    financialBusy.value = !!result.financial_busy;
    busySources.value = result.busy_sources ?? [];
    if (!data.length && offset.value) {
      show(filter.value);
      return;
    }
    runs.value = data.map((run) =>
      run.trigger === "因子队列" && run.name.startsWith("因子 · field_")
        ? {
            ...run,
            name: run.name.replace(/^因子/, "字段"),
            trigger: "字段队列",
          }
        : run,
    );
    clock.value = Date.now();
    online.value = true;
    const hash = location.hash;
    if (hash === "#/daily" || hash === "#/financial") {
      shortcut.value = hash === "#/daily" ? "daily" : "financial";
      if (ready.value[shortcut.value] && !shortcutHint.value && !modal.value)
        modal.value = shortcut.value;
      history.replaceState(null, "", "#/processes");
    }
    if (!shortcutHint.value) shortcut.value = undefined;
    for (const id of expanded.value) {
      if (!data.some((r) => r.id === id)) expanded.value.delete(id);
    }
  } catch {
    if (seq === sequence) online.value = false;
  } finally {
    if (!stopped && !document.hidden && seq === sequence) timer = window.setTimeout(refresh, 1000);
  }
}
async function toggleIntraday(item: (typeof collectors.value)[number]) {
  const state = item.status;
  if (!online.value || !state?.closed || item.busy) return;
  item.busy = true;
  item.error = "";
  try {
    item.status = await request<IntradayStatus>(
      `intraday/override?enabled=${!state.manual}&priority=${item.key === "priority"}`,
      "POST",
    );
  } catch (e) {
    item.error = e instanceof Error ? e.message : "切换失败";
  } finally {
    item.busy = false;
    if (!stopped) void refresh();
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
      : "按需同步元数据，并用 BaoStock 更新最近一个已开放交易日的日 K，继续吗？",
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
const shortcut = ref<"daily" | "financial">();
const dailyBlocked = computed(() => busySources.value.length >= 3);
const shortcutHint = computed(() => {
  if (shortcut.value === "daily" && dailyBlocked.value)
    return "日 K 回补暂不可用，当前任务占用了所有日 K 数据源。";
  if (shortcut.value === "financial" && financialBusy.value)
    return "财务回补暂不可用，请等待冲突任务结束。";
  return "";
});
function visibilityChanged() {
  clearTimeout(timer);
  if (!document.hidden) void refresh();
}
onMounted(() => {
  document.addEventListener("visibilitychange", visibilityChanged);
  refresh();
});
onUnmounted(() => {
  stopped = true;
  document.removeEventListener("visibilitychange", visibilityChanged);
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
          :disabled="!online || busy || pipelineBusy"
          @click="pipeline('bootstrap')"
        >
          一键初始化
        </button>
        <button
          class="primary backfill"
          :disabled="!online || busy || pipelineBusy || !ready.daily"
          @click="pipeline('update')"
        >
          每日增量
        </button>
        <button
          class="primary backfill"
          :disabled="!online || busy || !ready.daily || dailyBlocked"
          @click="modal = 'daily'"
        >
          ↓　日 K 回补
        </button>
        <button
          class="primary backfill"
          :disabled="!online || busy || !ready.daily || busySources.includes('baostock')"
          @click="submitTask('daily/sync-benchmarks', '增量同步全部七只宽基指数？首次同步将下载历史日 K。')"
        >
          同步宽基指数
        </button>
        <button
          class="primary backfill"
          aria-haspopup="dialog"
          :disabled="!online || busy || !ready.financial || financialBusy"
          @click="modal = 'financial'"
        >
          ↓　财务回补
        </button>
        <button
          class="primary backfill"
          aria-haspopup="dialog"
          :disabled="!online || busy || marketBusy"
          @click="modal = 'offline'"
        >
          离线导入
        </button>
        <button
          class="primary"
          :disabled="!online || busy || marketBusy"
          @click="modal = 'metadata'"
        >
          ↻　同步元数据
        </button>
      </div>
    </div>
    <p
      v-if="online && !marketBusy && (!ready.daily || !ready.financial)"
      class="muted"
    >
      {{
        ready.financial
          ? "请先同步交易日历和证券映射，再回补日 K。"
          : "请先同步证券资料，再回补财务数据。日 K 还需要交易日历。"
      }}
    </p>
    <p v-if="online && shortcutHint" role="status">{{ shortcutHint }}</p>
    <UpdateSchedule />
    <section
      v-for="item in collectors"
      :key="item.key"
      class="resident"
      :aria-labelledby="item.key + '-heading'"
    >
      <div class="resident-header">
        <div>
          <h2 :id="item.key + '-heading'">
            {{
              item.key === "priority" ? "自选与指数实时采集" : "全市场分时采集"
            }}
          </h2>
          <span class="muted"
            >独立进程{{
              item.status?.pid ? ` · PID ${item.status.pid}` : ""
            }}</span
          >
        </div>
        <span
          class="badge"
          :class="
            online && item.status?.alive && !item.status.paused ? 'running' : ''
          "
        >
          {{
            !online
              ? "未连接"
              : !item.status
                ? "状态不可用"
                : !item.status.alive
                  ? "进程未运行"
                  : item.status.paused
                    ? "休市暂停"
                    : item.status.manual
                      ? "休市手动采集"
                      : "交易时段自动采集"
          }}
        </span>
        <label class="resident-toggle">
          <input
            type="checkbox"
            role="switch"
            :checked="item.status?.manual ?? false"
            :disabled="!online || !item.status?.closed || item.busy"
            :aria-describedby="item.key + '-help'"
            @click.prevent="toggleIntraday(item)"
          />
          休市采集
        </label>
      </div>
      <p :id="item.key + '-help'" class="muted">
        <template v-if="online && item.status?.sources">
          自选 {{ item.status.sources.watchlist }} · 指数
          {{ item.status.sources.indices }} · 前台
          {{ item.status.sources.foreground }} · 去重后
          {{ item.status.market?.size }} 个标的
        </template>
        <template v-else
          >仅在休市时可切换，开市后自动恢复正常采集并清除手动设置。</template
        >
      </p>
      <div v-if="online && item.status?.market" class="resident-stats">
        <span
          >缓存 {{ count(item.status.market.cached) }} /
          {{ count(item.status.market.size) }} 只</span
        >
        <span
          >最近一批 {{ count(item.status.market.received) }} /
          {{ count(item.status.market.requested) }} 只</span
        >
        <span>每批最多 {{ count(item.status.market.batch_size) }} 只</span>
        <span>{{
          item.status?.manual && item.status.interval
            ? `约 ${item.status.interval} 秒 / 批`
            : `上限 ${item.status.market.qps} 请求 / 秒`
        }}</span>
        <span
          >可用节点 {{ item.status.market.healthy_nodes }} /
          {{ item.status.market.total_nodes }}</span
        >
        <span
          >最近成功
          {{
            item.status.market.last_success_at == null
              ? "—"
              : time(item.status.market.last_success_at)
          }}</span
        >
      </div>
      <p v-if="online && item.status?.market?.error" class="resident-error">
        采集错误：{{ item.status.market.error }}
      </p>
      <p v-if="item.error" class="resident-error" role="alert">
        {{ item.error }}
      </p>
    </section>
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
                    ><span v-if="r.options?.source === 'offline'" class="scope">
                      SFK ·
                      {{ r.options.replace ? "全量覆盖" : "空库初始化" }} </span
                    ><span v-else class="scope">{{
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
                <FactorMeter
                  v-if="
                    r.options?.source === 'factor' &&
                    (factorStatus(r).percent != null ||
                      ['starting', 'running', 'committing', 'cancelling'].includes(
                        r.state,
                      ))
                  "
                  :percent="factorStatus(r).percent"
                  :stage="factorStatus(r).stage"
                  :summary="factorStatus(r).summary"
                />
                <span
                  v-else-if="r.options?.source === 'factor'"
                  class="muted"
                  >{{ states[r.state] }}</span
                >
                <FinancialMeter
                  v-else-if="r.options?.source === 'f10'"
                  :run="r"
                  :clock="clock"
                />
                <template v-else>
                  <div class="meter">
                    {{
                      r.options?.source === "offline" && r.state !== "succeeded"
                        ? (r.stages[r.step - 1] ?? "等待启动")
                        : (r.stages[r.step] ?? "完成")
                    }}
                    <span v-if="r.transfers[r.step]?.unit === 'bytes'">
                      {{ (r.transfers[r.step].rows / 1048576).toFixed(1) }}
                      <template v-if="r.transfers[r.step].total">
                        /
                        {{
                          ((r.transfers[r.step].total ?? 0) / 1048576).toFixed(
                            1,
                          )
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
                </template>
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
                <p v-if="r.options?.source === 'factor'">{{ r.last }}</p>
                <p v-else-if="r.options?.source === 'offline'">{{ r.last }}</p>
                <FinancialProgress
                  v-else-if="r.options?.source === 'f10'"
                  :run="r"
                  :clock="clock"
                />
                <DailyProgress
                  v-else-if="r.options?.start"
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
    <FinancialBackfill
      v-if="modal === 'financial'"
      @close="modal = undefined"
      @started="started"
    />
    <OfflineImport
      v-if="modal === 'offline'"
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
.resident {
  padding: 14px 16px;
  margin-bottom: 12px;
  border: 1px solid #d9e7e4;
  border-radius: 10px;
  background: #fff;
}
.resident-header,
.resident-stats,
.resident-toggle {
  display: flex;
  align-items: center;
  gap: 8px 16px;
  flex-wrap: wrap;
}
.resident-header h2 {
  margin: 0 0 2px;
  font-size: 15px;
}
.resident-toggle {
  margin-left: auto;
  gap: 6px;
  font-size: 13px;
}
.resident-toggle input {
  accent-color: #08775f;
}
.resident p {
  margin: 8px 0 0;
  overflow-wrap: anywhere;
}
.resident-stats {
  margin-top: 10px;
  font-size: 12px;
  color: #446069;
}
.resident-error {
  color: #a02c32;
  font-size: 13px;
}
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

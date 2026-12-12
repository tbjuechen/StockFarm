<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import ProcessLogs from "../components/ProcessLogs.vue";
import DownloadProgress from "../components/DownloadProgress.vue";
import { states, count, request, type Run } from "../api/processes";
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
const active = computed(() => runs.value.filter((r) => !r.finished_at));
const visible = computed(() =>
  filter.value === "全部"
    ? runs.value
    : runs.value.filter((r) =>
        filter.value === "进行中" ? !r.finished_at : !!r.finished_at,
      ),
);
const time = (ms: number) =>
  new Date(ms).toLocaleTimeString("zh-CN", {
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
    const data = await request<Run[]>("processes");
    if (seq !== sequence) return;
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
async function action(id?: string) {
  if (id && !confirm("立即停止下载并丢弃本次未提交的数据？")) return;
  busy.value = true;
  error.value = "";
  try {
    await request(
      id ? "processes/" + id + "/cancel" : "metadata/refresh",
      "POST",
    );
    if (!id) {
      filter.value = "全部";
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : "请求失败";
  } finally {
    busy.value = false;
    await refresh();
  }
}
onMounted(refresh);
onUnmounted(() => {
  stopped = true;
  clearTimeout(timer);
});
</script>
<template>
  <header>
    <div class="wrap">
      <strong
        ><svg viewBox="0 0 32 32" width="32">
          <rect width="32" height="32" rx="9" fill="#08775f" />
          <path
            d="M8 22V13M16 24V7M24 19v-9"
            stroke="white"
            stroke-width="3.5"
            stroke-linecap="round"
          /></svg
        >StockFarm</strong
      ><span class="sep">/</span> 数据中心
      <small :class="{ off: !online }"
        >{{ online ? "● 已连接" : "○ 正在连接" }}　{{ time(clock) }}</small
      >
    </div>
  </header>
  <main class="wrap">
    <div class="heading">
      <div>
        <h1>进程管理</h1>
        <span
          >当前服务会话　·　{{ active.length }} 个进行中　·　{{
            runs.length - active.length
          }}
          个已结束</span
        >
      </div>
      <button
        class="primary"
        :disabled="
          !online || busy || active.some((r) => r.name === '沪深 A 股元数据')
        "
        @click="action()"
      >
        ↻　同步元数据
      </button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <section>
      <nav>
        <button
          v-for="f in ['全部', '进行中', '已结束']"
          :key="f"
          :class="{ chosen: filter === f }"
          @click="filter = f"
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
          <tbody v-for="r in visible" :key="r.id">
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
                  <span v-if="r.transfers[r.step]"
                    >{{ count(r.transfers[r.step].rows) }} 条 ·
                    {{ r.transfers[r.step].pages }} 页</span
                  >
                  <span v-else>{{ r.step }} / {{ r.stages.length }}</span>
                </div>
                <progress
                  v-if="r.transfers[r.step]?.total"
                  :value="r.transfers[r.step].rows"
                  :max="r.transfers[r.step].total ?? 1"
                />
                <div v-else-if="r.transfers[r.step]" class="muted">
                  {{ r.transfers[r.step].cursor ?? "等待首批数据" }}
                </div>
                <progress v-else :value="r.step" :max="r.stages.length" />
              </td>
              <td :title="new Date(r.started_at).toLocaleString()">
                {{ time(r.started_at) }}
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
                  @click.stop="action(r.id)"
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
              <td colspan="6"><DownloadProgress :run="r" :clock="clock" /></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="!visible.length" class="empty">
        <div class="icon">≋</div>
        <b>{{
          !online
            ? "等待后端连接"
            : runs.length
              ? "当前筛选下没有进程"
              : "本次会话暂无进程"
        }}</b>
        <p>
          {{
            !online
              ? "正在尝试重新连接"
              : runs.length
                ? "切换筛选查看其他记录"
                : "点击「同步元数据」下载证券资料、交易日历与行业分类。"
          }}
        </p>
      </div>
    </section>
    <ProcessLogs v-if="logRun" :run="logRun" @close="logRun = undefined" />
  </main>
</template>

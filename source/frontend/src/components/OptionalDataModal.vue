<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { count, request, type Capabilities } from "../api/processes";

const props = defineProps<{
  capabilities: Capabilities | null;
  busySources: string[];
  financialBusy: boolean;
  readyDaily: boolean;
}>();

const emit = defineEmits<{
  close: [];
  updated: [];
  started: [];
  openFinancial: [];
}>();

const dialog = ref<HTMLDialogElement>();
const tab = ref<"indices" | "industries" | "qlib" | "financial">("indices");
const busy = ref(false);
const message = ref("");
const error = ref("");

// Industry CSV import state
const csvFile = ref<File>();
const csvScheme = ref("sw2021");
const csvReplace = ref(false);

// Qlib state
const qlibMode = ref<"incremental" | "full">("incremental");

const qlibBusy = computed(() => props.busySources.includes("qlib"));

function dayText(n?: number | null) {
  if (!n) return "—";
  return String(n).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
}

onMounted(() => dialog.value?.showModal());

async function runAction(fn: () => Promise<string>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  message.value = "";
  try {
    message.value = await fn();
    emit("updated");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}

function importQlibIndices() {
  return runAction(async () => {
    const res = await request<{
      tag: string;
      imported: Record<string, { intervals: number }>;
    }>("metadata/index-members/import-qlib", "POST", undefined, {
      timeout: 120000,
    });
    const total = Object.values(res.imported).reduce(
      (acc, x) => acc + x.intervals,
      0,
    );
    return `已导入 Qlib ${res.tag} 历史成分 · 共 ${Object.keys(res.imported).length} 只指数、${count(total)} 段区间`;
  });
}

function refreshAllCsi() {
  return runAction(async () => {
    const res = await request<{
      total: number;
      succeeded: number;
      failed: number;
      items: { name: string; ok: boolean; error?: string }[];
    }>("watchlists/refresh-indices", "POST", undefined, { timeout: 180000 });
    const failures = res.items.filter((item) => !item.ok);
    if (failures.length)
      error.value = failures
        .map((item) => item.name + " · " + item.error)
        .join("；");
    return `中证最新成分已更新 · 成功 ${res.succeeded} / ${res.total} 只${res.failed ? `（失败 ${res.failed} 只）` : ""}`;
  });
}

function syncEastmoneyIndustries() {
  return runAction(async () => {
    const res = await request<{
      day: number;
      synced: Record<string, { matched: number; changed: number }>;
    }>("metadata/industries/sync-eastmoney", "POST", undefined, {
      timeout: 120000,
    });
    const sw = res.synced.sw2021?.matched ?? 0;
    const em = res.synced.em2016?.matched ?? 0;
    return `已同步东方财富行业快照（${dayText(res.day)}）· 申万2021 ${count(sw)} 只 · 东财2016 ${count(em)} 只`;
  });
}

function selectCsv(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  csvFile.value = undefined;
  error.value = "";
  if (!file) return;
  if (file.size > 16 * 1024 * 1024) {
    error.value = "CSV 文件不能超过 16 MB";
    return;
  }
  if (!file.name.toLowerCase().endsWith(".csv") || !file.size) {
    error.value = "请选择非空的 .csv 文件";
    return;
  }
  csvFile.value = file;
}

function uploadIndustryCsv() {
  if (!csvFile.value) return;
  if (
    csvReplace.value &&
    !confirm("将替换文件涉及的行业体系中全部历史 PIT 区间，确认继续？")
  )
    return;
  const selected = csvFile.value;
  return runAction(async () => {
    const text = await selected.text();
    const res = await request<{
      rows: number;
      unmatched: number;
      imported: Record<string, number>;
    }>(
      "metadata/industries/import",
      "POST",
      {
        csv: text,
        scheme: csvScheme.value.trim() || "sw2021",
        replace: csvReplace.value,
      },
      { timeout: 120000 },
    );
    csvFile.value = undefined;
    const detail = Object.entries(res.imported)
      .map(([k, v]) => `${k}: ${count(v)} 条`)
      .join(" · ");
    return `PIT 行业 CSV 导入成功 · ${detail}${res.unmatched ? `（未匹配 ${res.unmatched} 行）` : ""}`;
  });
}

async function startQlib() {
  if (busy.value || qlibBusy.value || !props.readyDaily) return;
  busy.value = true;
  error.value = "";
  message.value = "";
  try {
    const bounds = await request<{ first: number | null; last: number | null }>(
      "daily/bounds",
    );
    if (!bounds.first || !bounds.last) {
      error.value = "请先同步交易日历和证券资料";
      return;
    }
    await request("daily/backfill", "POST", {
      source: "qlib",
      start: dayText(bounds.first),
      end: dayText(bounds.last),
      mode: qlibMode.value,
    });
    emit("started");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "启动失败";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <dialog
    ref="dialog"
    aria-labelledby="optional-title"
    @close="emit('close')"
    @click.self="!busy && dialog?.close()"
    @cancel="busy && $event.preventDefault()"
  >
    <div class="box">
      <header>
        <div>
          <h2 id="optional-title">可选扩展数据</h2>
          <span>按需补齐，不阻塞基础看盘与量价回测</span>
        </div>
        <button
          type="button"
          aria-label="关闭"
          :disabled="busy"
          @click="dialog?.close()"
        >
          ×
        </button>
      </header>

      <nav class="tabs" aria-label="扩展数据类别">
        <button
          type="button"
          :disabled="busy"
          :class="{ active: tab === 'indices' }"
          @click="
            tab = 'indices';
            error = '';
            message = '';
          "
        >
          指数成分
        </button>
        <button
          type="button"
          :disabled="busy"
          :class="{ active: tab === 'industries' }"
          @click="
            tab = 'industries';
            error = '';
            message = '';
          "
        >
          行业分类
        </button>
        <button
          type="button"
          :disabled="busy"
          :class="{ active: tab === 'qlib' }"
          @click="
            tab = 'qlib';
            error = '';
            message = '';
          "
        >
          Qlib 估值
        </button>
        <button
          type="button"
          :disabled="busy"
          :class="{ active: tab === 'financial' }"
          @click="
            tab = 'financial';
            error = '';
            message = '';
          "
        >
          财务 F10
        </button>
      </nav>

      <p v-if="!capabilities?.metadata.stocks" class="empty-note">
        请先补元数据或导入 .sfk 离线包，建立本地证券表。
      </p>
      <section v-if="tab === 'indices'" class="panel">
        <p class="hint">
          首次铺底只需下载约 6–7 MB 的 Qlib 轻量增量包提取沪深 300 / 中证 500 /
          800 / 1000 历史调仓区间；日常一键刷新全部 5
          只中证最新成分并自动续写历史区间。
        </p>
        <div class="btn-row">
          <button
            type="button"
            class="primary"
            :disabled="busy || !capabilities?.metadata.stocks"
            @click="importQlibIndices"
          >
            {{ busy ? "处理中…" : "导入历史成分（Qlib ~7MB）" }}
          </button>
          <button
            type="button"
            class="secondary"
            :disabled="busy || !capabilities?.metadata.stocks"
            @click="refreshAllCsi"
          >
            一键更新 5 只中证最新成分
          </button>
        </div>
        <div class="scroll">
          <table
            v-if="
              Object.keys(capabilities?.historical_index_members.indices ?? {})
                .length
            "
            class="mini-table"
          >
            <thead>
              <tr>
                <th>指数</th>
                <th>历史覆盖</th>
                <th>当前成分</th>
                <th>来源</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="(item, sym) in capabilities?.historical_index_members
                  .indices"
                :key="sym"
              >
                <td>{{ sym }}</td>
                <td>
                  {{ dayText(item.first_date) }} ~ {{ dayText(item.last_date) }}
                </td>
                <td>{{ item.active_count }} 只</td>
                <td>{{ item.sources.join(" + ") }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p
          v-if="
            !Object.keys(capabilities?.historical_index_members.indices ?? {})
              .length
          "
          class="empty-note"
        >
          尚未导入历史指数成分区间。
        </p>
      </section>

      <section v-else-if="tab === 'industries'" class="panel">
        <p class="hint">
          东方财富提供申万 2021 和东财 2016
          行业。首次同步保存最新快照，后续记录观测到的变更。严格历史分析请导入带生效日期的
          PIT 区间。
        </p>
        <div class="btn-row">
          <button
            type="button"
            class="primary"
            :disabled="busy || !capabilities?.metadata.stocks"
            @click="syncEastmoneyIndustries"
          >
            {{ busy ? "同步中…" : "同步东方财富最新行业快照" }}
          </button>
        </div>

        <div class="scroll">
          <table
            v-if="capabilities?.historical_industries.details.length"
            class="mini-table"
          >
            <thead>
              <tr>
                <th>体系</th>
                <th>状态</th>
                <th>股票数</th>
                <th>一级类目</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in capabilities.historical_industries.details"
                :key="row.scheme"
              >
                <td>{{ row.scheme }}</td>
                <td>{{ row.pit_ready ? "有 PIT 区间" : "仅最新快照" }}</td>
                <td>
                  {{
                    count(row.pit_ready ? row.pit_stocks : row.snapshot_stocks)
                  }}
                </td>
                <td>{{ row.level1_count }} 个</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="csv-box">
          <h3>导入历史 PIT 行业 CSV</h3>
          <p class="hint">
            表头支持
            <code>symbol/ts_code</code
            >、<code>level1/l1</code>、<code>level2/l2</code>、<code>level3/l3</code>、<code>start_date/in_date</code>、<code>end_date/out_date</code>（在市可留空）。
          </p>
          <div class="csv-controls">
            <label>
              体系
              <input v-model="csvScheme" type="text" :disabled="busy" />
            </label>
            <label class="chk">
              <input v-model="csvReplace" type="checkbox" :disabled="busy" />
              替换同体系全部 PIT 区间
            </label>
          </div>
          <div class="btn-row">
            <label class="file-btn">
              <input
                type="file"
                accept=".csv,text/csv"
                :disabled="busy"
                @change="selectCsv"
              />
              {{ csvFile ? csvFile.name : "选择 CSV 文件" }}
            </label>
            <button
              type="button"
              class="primary"
              :disabled="busy || !csvFile || !capabilities?.metadata.stocks"
              @click="uploadIndustryCsv"
            >
              导入 PIT 行业
            </button>
          </div>
        </div>
      </section>

      <section v-else-if="tab === 'qlib'" class="panel">
        <p class="hint">
          一次性补充全市场历史股本、总市值、流通市值与估值指标（PE/PB/PS/股息率）。不覆盖
          BaoStock
          的复权事件。日更可用成交量与换手率估算流通市值，总市值需要已有股本。
        </p>
        <p class="meta-line">
          当前状态：{{
            capabilities?.qlib.ready
              ? `已导入 ${count(capabilities.qlib.stocks)} 只股票 · 截止 ${dayText(capabilities.qlib.last_date)}`
              : "尚未导入"
          }}
        </p>
        <div class="btn-row">
          <label class="chk">
            <input
              type="radio"
              value="incremental"
              v-model="qlibMode"
              :disabled="busy"
            />
            增量 / 首次导入
          </label>
          <label class="chk">
            <input
              type="radio"
              value="full"
              v-model="qlibMode"
              :disabled="busy"
            />
            全量重校
          </label>
        </div>
        <div class="btn-row">
          <button
            type="button"
            class="primary"
            :disabled="busy || qlibBusy || !readyDaily"
            @click="startQlib"
          >
            {{
              qlibBusy
                ? "Qlib 任务执行中"
                : busy
                  ? "启动中…"
                  : "启动 Qlib 估值与股本导入"
            }}
          </button>
        </div>
      </section>

      <section v-else class="panel">
        <p class="hint">
          从东方财富 F10
          按报告年度回补资产负债表、利润表、现金流量表与主要财务指标（独立任务，可与日
          K 并行）。
        </p>
        <p class="meta-line">
          已入库：{{
            count(capabilities?.financial_pit.report_count ?? 0)
          }}
          条{{
            capabilities?.financial_pit.latest_report_date
              ? ` · 最新报告期 ${dayText(capabilities.financial_pit.latest_report_date)}`
              : ""
          }}
        </p>
        <div class="btn-row">
          <button
            type="button"
            class="primary"
            :disabled="financialBusy || !capabilities?.metadata.financial_ready"
            @click="emit('openFinancial')"
          >
            {{ financialBusy ? "财务任务执行中" : "配置并启动财务回补" }}
          </button>
        </div>
      </section>

      <p v-if="message" class="status-ok" role="status">{{ message }}</p>
      <p v-if="error" class="status-err" role="alert">{{ error }}</p>

      <footer>
        <button type="button" :disabled="busy" @click="dialog?.close()">
          关闭
        </button>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(620px, 94vw);
  color: #152d35;
  border: 0;
  border-radius: 15px;
  padding: 0;
  box-shadow: 0 20px 80px #0e263447;
}
dialog::backdrop {
  background: #0d202b73;
  backdrop-filter: blur(2px);
}
.box {
  padding: 22px;
}
header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
header h2 {
  margin: 0;
  font-size: 19px;
}
header span {
  font-size: 13px;
  color: #637583;
}
header button {
  font-size: 24px;
  line-height: 1;
  color: #58707a;
}
.tabs {
  height: auto;
  padding: 0;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin: 16px 0 14px;
  border-bottom: 1px solid #e3ece9;
  padding-bottom: 8px;
}
.tabs button {
  margin: 0;
  height: auto;
  padding: 6px 12px;
  border-radius: 8px;
  font-size: 13px;
  color: #446069;
  background: #f4f8f7;
}
.tabs button.active {
  background: #08775f;
  color: #fff;
}
.panel {
  padding: 14px;
  border-radius: 10px;
  overflow-wrap: anywhere;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.hint,
.empty-note,
.meta-line {
  margin: 0;
  font-size: 13px;
  color: #556a73;
  line-height: 1.5;
}
.meta-line {
  color: #152d35;
  font-weight: 500;
}
.btn-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.secondary {
  background: #fff;
  color: #08775f;
  border: 1px solid #b4d9d1;
}
.mini-table {
  min-width: 430px;
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.mini-table th,
.mini-table td {
  padding: 6px 8px;
  text-align: left;
  border-bottom: 1px solid #ebf1ef;
}
.mini-table th {
  color: #637583;
  font-weight: 600;
}
.csv-box {
  padding: 12px;
  border-radius: 10px;
  background: #f6faf9;
  border: 1px solid #dce9e5;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.csv-box h3 {
  margin: 0;
  font-size: 14px;
}
.csv-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 14px;
  font-size: 13px;
}
.csv-controls input[type="text"] {
  margin-left: 6px;
  width: 110px;
  padding: 4px 8px;
  border: 1px solid #c9dcd7;
  border-radius: 6px;
}
.chk {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.chk input {
  accent-color: #08775f;
}
.file-btn {
  overflow: hidden;
  max-width: 100%;
  position: relative;
  display: inline-flex;
  align-items: center;
  padding: 7px 12px;
  border-radius: 8px;
  border: 1px dashed #85b7ab;
  background: #fff;
  color: #08775f;
  font-size: 13px;
  cursor: pointer;
}
.file-btn input {
  width: 100%;
  position: absolute;
  inset: 0;
  opacity: 0;
  cursor: pointer;
}
.status-ok {
  margin: 12px 0 0;
  font-size: 13px;
  color: #08775f;
}
.status-err {
  margin: 12px 0 0;
  font-size: 13px;
  color: #b4232c;
}
footer {
  display: flex;
  justify-content: flex-end;
  margin-top: 16px;
}
@media (max-width: 520px) {
  .box {
    padding: 14px;
  }
  .panel {
    padding: 10px;
  }
  .tabs button {
    padding: 6px 9px;
  }
  .btn-row button {
    white-space: normal;
  }
}
</style>

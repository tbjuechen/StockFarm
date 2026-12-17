<script setup lang="ts">
import { computed } from "vue";
import { count, type Capabilities } from "../api/processes";

const props = defineProps<{
  capabilities: Capabilities | null;
  online: boolean;
  busy: boolean;
  marketBusy: boolean;
  pipelineBusy: boolean;
  readyDaily: boolean;
  readyFinancial: boolean;
}>();

const emit = defineEmits<{
  metadata: [];
  daily: [];
  update: [];
  optional: [];
}>();

function dayText(n?: number | null) {
  if (!n) return "—";
  return String(n).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
}

const indexCount = computed(
  () =>
    Object.keys(props.capabilities?.historical_index_members.indices ?? {})
      .length,
);

const industryLabel = computed(() => {
  const ind = props.capabilities?.historical_industries;
  if (!ind) return "未同步";
  if (ind.ready) return `PIT · ${ind.schemes.join("/")}`;
  if (ind.snapshot_available)
    return `快照 · ${ind.snapshot_schemes.join("/")}`;
  return "未同步";
});

const industryClass = computed(() => {
  const ind = props.capabilities?.historical_industries;
  if (ind?.ready) return "ok";
  if (ind?.snapshot_available) return "warn";
  return "";
});
</script>

<template>
  <section class="setup" aria-label="数据建库与就绪状态">
    <div class="card">
      <div class="card-head">
        <span class="step-num">1</span>
        <div>
          <h2>补元数据</h2>
          <span class="sub">交易日历 · 证券资料 · 交易状态</span>
        </div>
        <span class="pill" :class="{ ok: capabilities?.metadata.ready }">
          {{ capabilities?.metadata.ready ? "已就绪" : "待同步" }}
        </span>
      </div>
      <div class="metrics">
        <div>
          <span class="label">沪深股票</span>
          <strong>{{
            capabilities ? count(capabilities.metadata.stocks) : "—"
          }}</strong>
        </div>
        <div>
          <span class="label">日历覆盖至</span>
          <strong>{{ dayText(capabilities?.metadata.calendar_end) }}</strong>
        </div>
      </div>
      <div class="card-actions">
        <button
          class="primary"
          :disabled="!online || busy || marketBusy"
          @click="emit('metadata')"
        >
          ↻ 同步元数据
        </button>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="step-num">2</span>
        <div>
          <h2>补日 K（含 7 只宽基）</h2>
          <span class="sub">首次推荐 .sfk 离线包 · 日更自动对齐宽基</span>
        </div>
        <span
          class="pill"
          :class="{
            ok: capabilities?.daily_ready,
            warn: !capabilities?.daily_ready && (capabilities?.daily_bars_count ?? 0) > 0,
          }"
        >
          {{
            capabilities?.daily_ready
              ? "已就绪"
              : (capabilities?.daily_bars_count ?? 0) > 0
                ? "部分覆盖"
                : "待导入"
          }}
        </span>
      </div>
      <div class="metrics">
        <div>
          <span class="label">完整日 K 至</span>
          <strong>{{
            dayText(
              capabilities?.complete_through ?? capabilities?.daily_latest_bar,
            )
          }}</strong>
        </div>
        <div>
          <span class="label">宽基对齐</span>
          <strong
            >{{ capabilities?.benchmarks.aligned.length ?? 0 }} /
            {{ capabilities?.benchmarks.total ?? 7 }} 只</strong
          >
        </div>
      </div>
      <div class="card-actions">
        <button
          class="primary"
          :disabled="!online || busy || marketBusy"
          @click="emit('daily')"
        >
          ↓ 补日 K / 离线导入
        </button>
        <button
          class="secondary"
          :disabled="!online || busy || pipelineBusy || !readyDaily"
          @click="emit('update')"
        >
          每日增量
        </button>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <span class="step-num">3</span>
        <div>
          <h2>可选扩展数据</h2>
          <span class="sub">指数成分 · 行业分类 · Qlib 估值 · 财务</span>
        </div>
        <span class="pill optional">按需</span>
      </div>
      <div class="ext-grid">
        <span
          class="chip"
          :class="{
            ok:
              capabilities?.historical_index_members.ready ||
              capabilities?.csi_watchlists.ready,
          }"
        >
          指数成分 · 历史 {{ indexCount }} / 最新
          {{ capabilities?.csi_watchlists.synced ?? 0 }}/{{
            capabilities?.csi_watchlists.total ?? 5
          }}
        </span>
        <span class="chip" :class="industryClass">
          行业 · {{ industryLabel }}
        </span>
        <span class="chip" :class="{ ok: capabilities?.qlib.ready }">
          Qlib 估值 ·
          {{
            capabilities?.qlib.ready
              ? dayText(capabilities.qlib.last_date)
              : "未导入"
          }}
        </span>
        <span
          class="chip"
          :class="{ ok: (capabilities?.financial_pit.report_count ?? 0) > 0 }"
        >
          财务 F10 ·
          {{
            (capabilities?.financial_pit.report_count ?? 0) > 0
              ? count(capabilities!.financial_pit.report_count) + " 条"
              : "未同步"
          }}
        </span>
      </div>
      <div class="card-actions">
        <button
          class="secondary"
          :disabled="!online || busy || !readyFinancial"
          @click="emit('optional')"
        >
          管理扩展数据
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.setup {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 290px), 1fr));
  gap: 12px;
  margin-bottom: 14px;
}
.card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  background: #fff;
  border: 1px solid #d9e7e4;
  border-radius: 12px;
}
.card-head {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}
.step-num {
  flex: none;
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: #e8f5f1;
  color: #08775f;
  font-size: 13px;
  font-weight: 700;
}
.card-head h2 {
  margin: 0;
  font-size: 15px;
  color: #152d35;
}
.sub {
  display: block;
  margin-top: 2px;
  font-size: 12px;
  color: #637583;
}
.pill {
  margin-left: auto;
  flex: none;
  padding: 2px 8px;
  border-radius: 99px;
  font-size: 12px;
  font-weight: 600;
  background: #f1f5f6;
  color: #5e767d;
}
.pill.ok {
  background: #e6f6f1;
  color: #08775f;
}
.pill.warn {
  background: #fdf4e3;
  color: #9e6300;
}
.pill.optional {
  background: #eef4f7;
  color: #446069;
}
.metrics {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f6faf9;
}
.label {
  display: block;
  font-size: 11px;
  color: #637583;
}
.metrics strong {
  font-size: 14px;
  color: #152d35;
}
.ext-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.chip {
  padding: 4px 8px;
  border-radius: 6px;
  font-size: 12px;
  background: #f4f7f8;
  color: #546971;
}
.chip.ok {
  background: #e9f7f3;
  color: #08775f;
}
.chip.warn {
  background: #fdf4e3;
  color: #9e6300;
}
.card-actions {
  margin-top: auto;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.secondary {
  background: #fff;
  color: #08775f;
  border: 1px solid #b4d9d1;
}
</style>

<script setup lang="ts">
import { computed } from "vue";
import { count, rate, states, type Run, type Transfer } from "../api/processes";
const props = defineProps<{ run: Run; clock: number }>();
const end = computed(() => props.run.finished_at ?? props.clock);
const current = computed(() => props.run.transfers[props.run.step]);
const total = computed(() =>
  Object.values(props.run.transfers).reduce((acc, t) => acc + t.rows, 0),
);
const tasks = computed(() =>
  props.run.stages.slice(1, -3).map((name, i) => ({
    name,
    stats: props.run.transfers[i + 1],
  })),
);
function duration(t: Transfer) {
  return Math.max(
    0,
    Math.floor(((t.finished_at ?? end.value) - t.started_at) / 1000),
  );
}
const wait = computed(() => {
  const t = current.value;
  if (!t || t.finished_at || props.run.finished_at) return null;
  return Math.max(
    0,
    Math.floor((end.value - (t.received_at ?? t.started_at)) / 1000),
  );
});
const eta = computed(() => {
  const t = current.value;
  if (
    !t?.total ||
    t.rows <= 0 ||
    t.pages < 2 ||
    t.rows >= t.total ||
    wait.value === null ||
    wait.value >= 10
  )
    return null;
  return Math.ceil(
    ((t.total - t.rows) * (end.value - t.started_at)) / t.rows / 1000,
  );
});
function percent(t: Transfer) {
  return t.total ? Math.floor((t.rows * 100) / t.total) + "%" : "";
}
</script>
<template>
  <section class="downloads">
    <nav>
      <b>下载明细</b><span class="source">BaoStock · PID {{ run.pid }}</span
      ><small
        >已接收 <strong>{{ count(total) }}</strong> 条原始记录</small
      >
    </nav>
    <div class="datasets">
      <article
        v-for="{ name, stats: t } in tasks"
        :key="name"
        :class="{ live: t && !t.finished_at && !run.finished_at }"
      >
        <div class="row">
          <b>{{ name }}</b><span class="phase">{{
            !t
              ? run.finished_at
                ? "未下载"
                : "待下载"
              : t.finished_at
                ? "✓ 完成"
                : run.finished_at
                  ? states[run.state]
                  : run.state === "cancelling"
                    ? "停止中"
                    : "接收中"
          }}</span>
        </div>
        <div class="amount">
          {{ t ? count(t.rows) : "—"
          }}<span v-if="t">
            {{ t.total && !t.finished_at ? "/ " + count(t.total) : "" }}
            条</span
          >
        </div>
        <div
          class="track"
          :class="{ indeterminate: t && !t.total && !run.finished_at }"
        >
          <i :style="{ width: t?.total ? percent(t) : '0' }"></i>
        </div>
        <div class="row note" v-if="t">
          <span>{{ t.pages }} 页 · {{ duration(t) }} 秒</span
          ><span>{{
            t.finished_at ? rate(t, end) : t.total ? percent(t) : "总量未知"
          }}</span>
        </div>
        <div class="note" v-else>
          {{ run.finished_at ? "未执行" : "等待前序下载" }}
        </div>
      </article>
    </div>
    <div v-if="current && !current.finished_at" class="feedback">
      <span
        >最新{{ run.stages[run.step] === "交易日历" ? "日期" : "代码" }}
        <b>{{ current.cursor ?? "—" }}</b></span
      >
      <span
        >平均速率 <b>{{ rate(current, end) }}</b></span
      >
      <span v-if="eta !== null"
        >本阶段预计剩余 <b>{{ eta }} 秒</b></span
      >
      <span v-if="wait !== null" :class="{ slow: wait >= 10 }"
        >等待第 {{ current.pages + 1 }} 页 · {{ wait }} 秒{{
          wait >= 10 ? " 未收到新数据" : ""
        }}</span
      >
      <span v-else>{{ states[run.state] }}</span>
    </div>
    <div class="feedback" v-else>{{ run.last }}</div>
  </section>
</template>
<style scoped>
.downloads {
  border-radius: 10px;
  box-shadow: none;
}
.source {
  margin-left: 12px;
  font-size: 12px;
  color: #72818b;
}
small strong {
  display: inline;
  color: #08775f;
  font-size: 16px;
  font-weight: 600;
}
.datasets {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(200px, 100%), 1fr));
  gap: 14px;
  padding: 18px 22px;
}
article {
  border: 1px solid #e4eaed;
  padding: 14px 16px;
  border-radius: 10px;
  min-width: 0;
}
.live {
  border-color: #78c7b2;
  background: #f4fbf8;
}
.row,
.feedback {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px;
}
.note,
.phase,
.feedback,
.amount span {
  font-size: 12px;
  color: #697e88;
  font-weight: 400;
}
.live .phase,
.feedback b {
  color: #08775f;
}
.amount {
  font-size: 24px;
  font-weight: 600;
  margin: 6px 0;
}
.amount span {
  margin-left: 4px;
}
.track {
  height: 5px;
  background: #e6eded;
  border-radius: 5px;
  overflow: hidden;
  margin-bottom: 8px;
}
.track i {
  display: block;
  height: 100%;
  background: #11997a;
  transition: width 0.25s;
}
.indeterminate {
  background: repeating-linear-gradient(
    -45deg,
    #77cbbb,
    #77cbbb 5px,
    #bce7db 5px,
    #bce7db 10px
  );
}
.feedback {
  padding: 12px 22px;
  border-top: 1px solid #edf0f2;
  background: #fafcfc;
  gap: 12px;
}
.slow {
  color: #ab5811;
}
@media (max-width: 900px) {
  .datasets {
    grid-template-columns: repeat(2, 1fr);
    gap: 8px;
    padding: 10px;
  }
  article {
    padding: 10px;
  }
  .amount {
    font-size: 20px;
  }
}
</style>

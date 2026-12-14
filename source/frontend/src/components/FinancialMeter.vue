<script setup lang="ts">
import { computed } from "vue";
import type { Run } from "../api/processes";

const props = defineProps<{ run: Run; clock: number }>();
const batch = computed(() => props.run.transfers[1]);
const done = computed(() => batch.value?.rows ?? 0);
const total = computed(() => batch.value?.total ?? 0);
const percent = computed(() => {
  if (props.run.state === "succeeded") return 100;
  if (!total.value) return 0;
  return done.value >= total.value
    ? 100
    : Math.min(99.9, Math.round((1000 * done.value) / total.value) / 10);
});
const estimate = computed(() => {
  if (props.run.state !== "running" || !total.value) return "";
  if (!done.value) return "估算中";
  if (done.value >= total.value) return "收尾中";
  const elapsed = Math.max(0, props.clock - batch.value.started_at);
  const seconds = Math.ceil(
    ((elapsed / 1000) * (total.value - done.value)) / done.value,
  );
  const minutes = Math.ceil(seconds / 60);
  const time =
    seconds < 60
      ? seconds + " 秒"
      : minutes < 60
        ? minutes + " 分钟"
        : Math.floor(minutes / 60) + " 小时 " + (minutes % 60) + " 分";
  return "预计剩余 " + time;
});
</script>
<template>
  <div class="meter">
    {{ run.stages[run.step] ?? "完成" }}
    <b>{{ percent }}%</b>
  </div>
  <progress aria-label="财务回补进度" :value="percent" max="100" />
  <div v-if="batch" class="meter summary">
    <span>{{ total ? done + " / " + total + " 批" : "无需回补" }}</span>
    <span v-if="estimate">{{ estimate }}</span>
  </div>
</template>
<style scoped>
b {
  color: #08775f;
}
.summary {
  margin-top: 5px;
  flex-wrap: wrap;
  row-gap: 3px;
  font-variant-numeric: tabular-nums;
}
</style>

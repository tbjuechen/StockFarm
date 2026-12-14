<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { count, type Run } from "../api/processes";

const props = defineProps<{ run: Run; clock: number }>();
const transfer = computed(() => props.run.transfers[1]);
const estimated = computed(() => transfer.value?.requests == null);
const speed = ref("—");
const samples: { time: number; value: number }[] = [];
watch(
  () => props.clock,
  (time) => {
    const t = transfer.value;
    if (!t) return;
    const value = t.requests ?? t.pages;
    if (props.run.finished_at) {
      const elapsed = props.run.finished_at - t.started_at;
      speed.value = elapsed > 0 ? ((1000 * value) / elapsed).toFixed(1) : "—";
      return;
    }
    samples.push({ time, value });
    while (samples.length > 1 && samples[1].time <= time - 5000)
      samples.shift();
    const first = samples[0];
    if (time > first.time)
      speed.value = (
        (1000 * (value - first.value)) /
        (time - first.time)
      ).toFixed(1);
  },
  { immediate: true },
);
</script>
<template>
  <section class="daily">
    <header>
      <span class="tag">东方财富 F10</span>
      <b>{{ run.last }}</b>
      <strong>{{ speed }} {{ estimated ? "页/秒" : "QPS" }}</strong>
    </header>
    <div class="body stats archive">
      <div>
        <span>目标 QPS</span><b>{{ run.options?.qps }}</b>
      </div>
      <div>
        <span>下载线程</span><b>{{ run.options?.workers }}</b>
      </div>
      <div>
        <span>已读页数</span><b>{{ count(transfer?.pages ?? 0) }}</b>
      </div>
      <div>
        <span>匹配记录（条）</span><b>{{ count(transfer?.records ?? 0) }}</b>
      </div>
      <div>
        <span>新写入（条）</span><b>{{ count(transfer?.committed ?? 0) }}</b>
      </div>
    </div>
    <footer>
      <span
        >{{ run.finished_at ? "全程平均" : "实时 · 近 5 秒"
        }}{{
          estimated ? "读取速度（含缓存）" : "请求速率（含重试，不含缓存）"
        }}</span
      >
      <span
        >已完成 {{ count(transfer?.rows ?? 0) }} /
        {{ transfer?.total ?? "—" }} 批</span
      >
    </footer>
  </section>
</template>
<style scoped src="./backfill-progress.css"></style>
<style scoped>
header b {
  overflow-wrap: anywhere;
}
.body.stats {
  grid-template-columns: repeat(5, minmax(0, 1fr));
  font-variant-numeric: tabular-nums;
}
@media (max-width: 900px) {
  .daily {
    position: sticky;
    left: 20px;
    max-width: calc(100vw - 72px);
  }
  .body.stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .stats > div:nth-child(odd) {
    border: 0;
    padding-left: 0;
  }
}
</style>

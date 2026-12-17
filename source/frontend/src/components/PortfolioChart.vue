<script setup lang="ts">
import { computed, ref } from "vue";
import { pct } from "../api/backtests";
const props = defineProps<{ series: Record<string, number[]> }>();
const groups = [
  ["nav", "benchmark_nav"],
  ["excess_nav"],
  ["drawdown"],
  ["position_ratio", "daily_turnover"],
];
const names: Record<string, string> = {
  nav: "组合",
  benchmark_nav: "基准",
  excess_nav: "超额净值",
  drawdown: "回撤",
  position_ratio: "仓位",
  daily_turnover: "换手",
};
const mode = ref(0),
  hover = ref<number | null>(null);
const keys = computed(() => groups[mode.value]);
const days = computed(() => props.series.days);
const bounds = computed(() => {
  const values = keys.value.flatMap((k) => props.series[k]);
  const min = Math.min(...values, mode.value >= 2 ? 0 : 1),
    max = Math.max(...values, mode.value >= 2 ? 0 : 1);
  const pad = (max - min || 0.1) * 0.08;
  return [min - pad, max + pad];
});
function x(i: number) {
  return (i * 1000) / Math.max(1, days.value.length - 1);
}
function y(v: number) {
  return (
    (196 * (bounds.value[1] - v)) / (bounds.value[1] - bounds.value[0]) + 2
  );
}
function points(key: string) {
  return props.series[key].map((v, i) => x(i) + "," + y(v)).join(" ");
}
function move(e: PointerEvent) {
  const r = (e.currentTarget as Element).getBoundingClientRect();
  hover.value = Math.max(
    0,
    Math.min(
      days.value.length - 1,
      Math.round(((e.clientX - r.left) / r.width) * (days.value.length - 1)),
    ),
  );
}
function format(v: number) {
  return mode.value >= 2 ? pct(v) : v.toFixed(4);
}
</script>
<template>
  <div class="row">
    <button
      v-for="(name, i) in ['策略与基准', '超额净值', '回撤', '仓位与换手']"
      :class="{ active: mode === i }"
      @click="mode = i"
    >
      {{ name }}
    </button>
  </div>
  <div class="row legend">
    {{ days[hover ?? days.length - 1] }}
    <b v-for="(key, i) in keys" :style="{ color: i ? '#526ec2' : '#08775f' }"
      >{{ names[key] }} {{ format(series[key][hover ?? days.length - 1]) }}</b
    >
  </div>
  <div class="plot">
    <div class="ticks">
      <span v-for="i in [4, 3, 2, 1, 0]">{{
        format(bounds[0] + ((bounds[1] - bounds[0]) * i) / 4)
      }}</span>
    </div>
    <svg
      viewBox="0 0 1000 200"
      preserveAspectRatio="none"
      @pointermove="move"
      @pointerleave="hover = null"
    >
      <path
        v-for="i in [2, 51, 100, 149, 198]"
        :d="'M0 ' + i + 'h1000'"
        stroke="#e8eeef"
      />
      <polygon
        v-if="mode === 2"
        :points="'0,' + y(0) + ' ' + points('drawdown') + ' 1000,' + y(0)"
        fill="#fae0d9"
      />
      <polyline
        v-for="(k, i) in keys"
        :points="points(k)"
        fill="none"
        :stroke="i ? '#526ec2' : mode === 2 ? '#bb5742' : '#09896f'"
        stroke-width="2"
        vector-effect="non-scaling-stroke"
      />
      <path
        v-if="hover !== null"
        :d="'M' + x(hover) + ' 0v200'"
        stroke="#758898"
        stroke-dasharray="4 3"
      />
    </svg>
  </div>
  <div class="ends">
    <span>{{ days[0] }}</span
    >{{ days.at(-1) }}
  </div>
</template>
<style scoped>
.plot {
  display: grid;
  grid-template-columns: 68px minmax(0, 1fr);
  height: 212px;
}
.ticks,
.ends {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #71838b;
}
.ticks {
  flex-direction: column;
}
.ends {
  margin: 2px 0 18px 68px;
}
.legend {
  margin: 10px 0;
  font-size: 13px;
}
svg {
  width: 100%;
  height: 200px;
  margin-top: 6px;
  touch-action: pan-y;
}
</style>

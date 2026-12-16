<script setup lang="ts">
import { computed, ref } from "vue";
import { price, amount, dateLabel, signed, tone } from "../api/stocks";
import type { Snapshot } from "../api/intraday";
const props = defineProps<{ snapshot: Snapshot }>();
const base = computed(() => props.snapshot.bar.prev_close);
const hover = ref<number>();
// Compress the midday break while retaining both session endpoints.
function slot(time: string) {
  const minutes = Number(time.slice(0, 2)) * 60 + Number(time.slice(2));
  return minutes - 570 - (minutes >= 780 ? 89 : 0);
}
const chart = computed(() => {
  const points = props.snapshot.points;
  const peak = Math.max(1, ...points.map((p) => p.volume));
  const span =
    Math.max(
      0.01,
      ...points.flatMap((p) => [
        Math.abs(p.price - base.value),
        Math.abs((p.average ?? base.value) - base.value),
      ]),
    ) * 1.08;
  const y = (value: number) => 140 - (136 * (value - base.value)) / span;
  const rows = points.map((p, i) => ({
    ...p,
    x: (slot(p.time) * 1000) / 241,
    y: y(p.price),
    height: (84 * p.volume) / peak,
    up: p.price >= (points[i - 1]?.price ?? base.value),
  }));
  return {
    rows,
    span,
    line: rows.map((p) => p.x + "," + p.y).join(" "),
    avg: rows
      .map((p) => (p.average == null ? "" : p.x + "," + y(p.average)))
      .join(" "),
  };
});
const active = computed(
  () => chart.value.rows[hover.value ?? -1] ?? chart.value.rows.at(-1),
);
function pointer(e: PointerEvent) {
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
  const x = ((e.clientX - rect.left) * 1000) / rect.width;
  const pts = chart.value.rows;
  hover.value = pts.reduce(
    (a, p, i) => (Math.abs(p.x - x) < Math.abs(pts[a].x - x) ? i : a),
    0,
  );
}
</script>
<template>
  <div class="intraday">
    <template v-if="active">
      <div class="readout">
        <b
          >{{ dateLabel(snapshot.bar.trade_date) }}　{{
            active.time.slice(0, 2)
          }}:{{ active.time.slice(2) }}</b
        >
        <span
          >价格
          <b :class="tone(active.price - base)"
            >{{ price(active.price) }}　{{
              signed(base > 0 ? 100 * (active.price / base - 1) : null)
            }}%</b
          ></span
        >
        <span v-if="active.average != null" class="avg"
          >均价 {{ price(active.average) }}</span
        >
        <span>成交量 {{ amount(active.volume) }}股</span>
      </div>
      <div
        class="frame"
        @pointermove="pointer"
        @pointerdown="pointer"
        @pointerleave="hover = undefined"
      >
        <div
          v-for="n in [2, 1, 0, -1, -2]"
          :key="n"
          class="axis"
          :class="tone(n)"
          :style="{ top: 140 - 68 * n + 'px' }"
        >
          <span>{{ price(base + (n * chart.span) / 2) }}</span><span
            >{{ signed(base > 0 ? (n * chart.span * 50) / base : null) }}%</span
          >
        </div>
        <svg
          viewBox="0 0 1000 384"
          preserveAspectRatio="none"
          aria-label="分时价格与成交量"
          role="img"
        >
          <path
            d="M0 4H1000M0 72H1000M0 208H1000M0 276H1000M0 300H1000M0 384H1000 M1 4V384M250 4V384M500 4V384M750 4V384M999 4V384"
            fill="none"
            stroke="#e8eef2"
          />
          <path d="M0 140H1000" stroke="#98a8b1" stroke-dasharray="5 4" />
          <polygon
            :points="'0,276 ' + chart.line + ' ' + chart.rows.at(-1)?.x + ',276'"
            fill="#347ce610"
          />
          <polyline
            :points="chart.line"
            stroke="#327bd9"
            fill="none"
            stroke-width="1.7"
            vector-effect="non-scaling-stroke"
          />
          <polyline
            v-if="chart.avg.trim()"
            :points="chart.avg"
            stroke="#dc981b"
            fill="none"
            stroke-width="1.4"
            vector-effect="non-scaling-stroke"
          />
          <rect
            v-for="p in chart.rows"
            :key="p.time"
            :x="p.x - 1.5"
            :y="384 - p.height"
            width="3"
            :height="p.height"
            :fill="p.up ? '#ed6863' : '#26ac87'"
          />
          <path
            v-if="hover != null"
            :d="'M' + active.x + ' 4V384 M0 ' + active.y + 'H1000'"
            stroke="#859aa6"
            stroke-dasharray="4 4"
          />
        </svg>
        <i :style="{ left: active.x / 10 + '%', top: active.y + 'px' }"></i>
        <div class="times">
          <span>09:30</span><span>10:30</span><span>11:30 / 13:00</span
          ><span>14:00</span><span>15:00</span>
        </div>
      </div>
    </template>
    <p v-else role="status">{{ dateLabel(snapshot.bar.trade_date) }} · 暂无分时数据，等待开盘成交</p>
    <footer>腾讯财经 · 分钟走势　虚线为昨收 {{ price(base) }}</footer>
  </div>
</template>
<style scoped>
.intraday {
  font-size: 12px;
  color: #697e8b;
  font-variant-numeric: tabular-nums;
  padding: 12px 20px;
}
.readout {
  display: flex;
  gap: 6px 20px;
  flex-wrap: wrap;
  min-height: 24px;
}
.readout > b {
  color: #263e49;
}
.avg {
  color: #b87504;
}
.frame {
  margin: 14px 58px 34px;
  position: relative;
  cursor: crosshair;
  touch-action: pan-y;
}
svg {
  width: 100%;
  height: 384px;
  display: block;
  overflow: visible;
}
.axis {
  position: absolute;
  width: 100%;
  pointer-events: none;
}
.axis span {
  position: absolute;
  transform: translateY(-50%);
}
.axis span:first-child {
  right: calc(100% + 6px);
}
.axis span:last-child {
  left: calc(100% + 6px);
}
.times {
  position: absolute;
  top: 394px;
  width: 100%;
  display: flex;
  justify-content: space-between;
  white-space: nowrap;
}
.times span {
  width: 0;
  display: flex;
  justify-content: center;
}
i {
  position: absolute;
  background: #327bd9;
  border: 1px solid white;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  transform: translate(-50%, -50%);
  pointer-events: none;
}
@container (max-width:560px) {
  .intraday {
    padding: 12px 8px;
    font-size: 11px;
  }
  .frame {
    margin-inline: 50px;
  }
  .times span:nth-child(even) {
    display: none;
  }
}
</style>

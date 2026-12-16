<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from "vue";
import {
  init,
  dispose,
  ActionType,
  TooltipShowRule,
  CandleType,
  type Chart,
} from "klinecharts";
import {
  amount,
  candles,
  adjustBars,
  type Adjustment,
  type Factor,
  dateLabel,
  price,
  tone,
  type Bar,
  type Period,
} from "../api/stocks";
import Intraday from "./Intraday.vue";
import type { Snapshot } from "../api/intraday";
const props = defineProps<{
  bars: Bar[];
  factors?: Factor[];
  adjustmentReady: boolean;
  snapshot?: Snapshot;
  status: string;
  syncLabel: string;
}>();
const minute = ref(!props.bars.length && props.status !== "已退市");
const host = ref<HTMLDivElement>();
const period = ref<Period>("日K");
const periods: Period[] = ["日K", "周K", "月K", "年K"];
const ma = ref(true);
const adjustment = ref<Adjustment>("不复权");
watch(
  () => props.adjustmentReady,
  (ready) => {
    if (!ready) adjustment.value = "不复权";
  },
);
const shanghaiDay = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
});
const provisional = computed(() => {
  const bar = props.snapshot?.bar;
  if (
    !bar ||
    bar.volume <= 0 ||
    bar.trade_date <= (props.bars.at(-1)?.trade_date ?? 0)
  )
    return;
  if (dateLabel(bar.trade_date) === shanghaiDay.format(new Date())) return bar;
});
const daily = computed(() =>
  adjustBars(
    provisional.value ? [...props.bars, provisional.value] : props.bars,
    props.factors ?? [],
    props.adjustmentReady ? adjustment.value : "不复权",
  ),
);
const data = computed(() => candles(daily.value, period.value));
const averages = computed(() =>
  [5, 10, 20, 60].filter((n) => data.value.length >= n),
);
const space = ref(0);
const hover = ref<number>();
const selected = computed(
  () => data.value[hover.value ?? -1] ?? data.value[data.value.length - 1],
);
const rising = "#e53935",
  falling = "#069968";
const colors = {
  upColor: rising,
  downColor: falling,
  noChangeColor: "#829197",
};
let chart: Chart | null = null,
  observer: ResizeObserver;
function reset() {
  if (!chart || !host.value) return;
  const width = host.value.clientWidth - 64;
  const n = data.value.length;
  const step = Math.max(
    6,
    Math.min(50, Math.floor(width / Math.min(n + 2, 88))),
  );
  chart.setBarSpace(step);
  space.value = step;
  chart.setOffsetRightDistance(Math.max(22, (width - n * step) / 2));
  chart.scrollToRealTime();
  hover.value = undefined;
}
function render() {
  if (!chart || !data.value.length) return;
  hover.value = undefined;
  chart.applyNewData(
    data.value.map((b) => ({ ...b, turnover: b.turnover ?? undefined })),
    false,
  );
  updateMA();
  reset();
}
function updateMA() {
  chart?.removeIndicator("candle_pane", "MA");
  if (ma.value && averages.value.length)
    chart?.createIndicator({ name: "MA", calcParams: averages.value }, true, {
      id: "candle_pane",
    });
}
function zoom(factor: number) {
  if (!chart) return;
  chart.setBarSpace(
    Math.min(
      50,
      Math.max(
        2,
        factor < 1
          ? Math.floor(chart.getBarSpace() * factor)
          : Math.ceil(chart.getBarSpace() * factor),
      ),
    ),
  );
  space.value = chart.getBarSpace();
  if (host.value && data.value.length < 30)
    chart.setOffsetRightDistance(
      Math.max(
        22,
        (host.value.clientWidth - 64 - data.value.length * space.value) / 2,
      ),
    );
}
watch(ma, updateMA);
watch(
  [data, period, adjustment, () => props.bars, () => props.factors],
  ([rows, p, a, b, f], [old, op, oa, ob, of]) => {
    const last = rows.at(-1);
    if (
      chart &&
      provisional.value &&
      last &&
      p === op &&
      a === oa &&
      b === ob &&
      f === of &&
      rows.length === old.length &&
      last.timestamp === old.at(-1)?.timestamp
    ) {
      chart.updateData({ ...last, turnover: last.turnover ?? undefined });
    } else render();
  },
  { flush: "post" },
);
let resetOnReveal = false;
watch(minute, (hidden) => {
  if (hidden) resetOnReveal = true;
});
onMounted(() => {
  chart = init(host.value!, {
    locale: "zh-CN",
    timezone: "Asia/Shanghai",
    customApi: { formatBigNumber: amount },
    styles: {
      grid: {
        horizontal: { color: "#e9eff1" },
        vertical: { color: "#f0f4f5" },
      },
      candle: {
        type: CandleType.CandleUpStroke,
        bar: {
          ...colors,
          upBorderColor: rising,
          downBorderColor: falling,
          upWickColor: rising,
          downWickColor: falling,
        },
        priceMark: { last: colors },
        tooltip: { showRule: TooltipShowRule.None },
      },
      indicator: {
        bars: [colors],
        tooltip: { showName: false, showParams: false },
        lines: [
          { color: "#d89522" },
          { color: "#3f7ad9" },
          { color: "#9f5aca" },
          { color: "#02968e" },
        ],
      },
      xAxis: { tickText: { color: "#74848f" } },
      yAxis: { tickText: { color: "#657884" } },
    },
  });
  if (!chart) return;
  chart.setPriceVolumePrecision(2, 0);
  chart.createIndicator(
    { name: "VOL", shortName: "成交量", calcParams: [] },
    false,
    { height: 108, minHeight: 65 },
  );
  chart.subscribeAction(ActionType.OnZoom, () => {
    space.value = chart?.getBarSpace() ?? 0;
  });
  chart.subscribeAction(ActionType.OnCrosshairChange, (e) => {
    hover.value = e?.dataIndex;
  });
  resetOnReveal = minute.value;
  render();
  observer = new ResizeObserver(() => {
    if (minute.value || !host.value?.clientWidth) return;
    chart?.resize();
    if (resetOnReveal || data.value.length < 30) reset();
    resetOnReveal = false;
  });
  observer.observe(host.value!);
});
onBeforeUnmount(() => {
  observer?.disconnect();
  if (chart) dispose(chart);
  chart = null;
});
</script>
<template>
  <section class="plot">
    <div class="toolbar">
      <button :aria-pressed="minute" @click="minute = true">分时</button>
      <button
        v-for="p in periods"
        :key="p"
        :aria-pressed="!minute && period === p"
        @click="
          minute = false;
          period = p;
        "
      >
        {{ p }}
      </button>
      <select
        v-if="!minute && factors"
        v-model="adjustment"
        aria-label="复权方式"
        :disabled="!adjustmentReady"
      >
        <option>不复权</option>
        <option>前复权</option>
        <option>后复权</option>
      </select>
      <span v-else-if="!minute" class="raw">不复权</span>
      <div v-if="!minute && daily.length" class="tools">
        <button
          :disabled="!averages.length"
          :aria-pressed="ma && !!averages.length"
          @click="ma = !ma"
          title="切换移动平均线"
        >
          均线
        </button>
        <button :disabled="space <= 2" @click="zoom(0.8)" aria-label="缩小">
          −
        </button>
        <button :disabled="space >= 50" @click="zoom(1.25)" aria-label="放大">
          ＋
        </button>
        <button @click="reset">复位</button>
      </div>
    </div>
    <template v-if="minute">
      <Intraday v-if="snapshot" :snapshot="snapshot" />
      <div v-else class="empty">{{ status || "暂无分时数据" }}</div>
    </template>
    <div v-else-if="!daily.length" class="empty">
      本地暂无日 K 数据。点击上方“{{ syncLabel }}”下载历史行情。
    </div>
    <div v-show="!minute && daily.length">
      <div v-if="selected" class="legend">
        <b>{{ dateLabel(selected.trade_date) }}</b>
        <span class="provisional" v-if="selected.trade_date === provisional?.trade_date"
          >分时暂算 · {{ snapshot?.time }}</span
        >
        <span
          v-for="(label, key) in {
            open: '开',
            high: '高',
            low: '低',
            close: '收',
          }"
          :key="key"
          >{{ label }}
          <b
            :class="
              tone(selected[key] - (selected.prev_close ?? selected.open))
            "
            >{{ price(selected[key]) }}</b
          ></span
        >
        <span
          >量 <b>{{ amount(selected.volume) }}股</b></span
        >
        <span
          >额 <b>{{ amount(selected.turnover) }}</b></span
        >
      </div>
      <div
        ref="host"
        class="chart"
        aria-label="价格蜡烛图与成交量"
        @mouseleave="hover = undefined"
      ></div>
      <footer v-if="bars.length">
        <span v-if="factors && !adjustmentReady"
          >复权数据未齐，请同步该股 ·
        </span>
        <span v-if="adjustment === '前复权'">以本地末日收盘为基准 · </span>
        本地日线 {{ dateLabel(bars[0].trade_date) }} 至
        {{ dateLabel(bars[bars.length - 1].trade_date) }} · {{ bars.length }} 条
        <span v-if="period !== '日K'"> · 按已有日线聚合，周期可能不完整</span>
      </footer>
    </div>
  </section>
</template>
<style scoped>
.plot {
  container-type: inline-size;
}
select {
  font: inherit;
  font-size: 12px;
  color: #46616c;
  background: white;
  border: 1px solid #dce4e7;
  border-radius: 6px;
  padding: 4px;
}
select:disabled {
  opacity: 0.65;
}
.toolbar,
.legend,
.tools {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.toolbar {
  padding: 10px 16px;
  border-bottom: 1px solid #ecf0f1;
}
button {
  padding: 5px 11px;
  border-radius: 6px;
  font-size: 13px;
  color: #5c707d;
}
button[aria-pressed="true"] {
  background: #e5f5ef;
  color: #08775f;
}
.raw,
.provisional,
footer,
.legend {
  font-size: 12px;
  color: #73848f;
}
.raw, .provisional {
  margin-left: 10px;
}
.tools {
  margin-left: auto;
}
.legend {
  gap: 5px 20px;
  padding: 11px 22px 3px;
}
b {
  font-weight: 550;
  color: #233a43;
}
.chart {
  margin: 0 14px;
  height: clamp(390px, 52vh, 650px);
}
footer {
  padding: 6px 22px 12px;
}
@media (max-width: 700px) {
  .toolbar {
    padding: 8px;
    gap: 2px;
  }
  button {
    padding: 5px 7px;
  }
  .legend {
    padding: 9px 12px;
    gap: 4px 10px;
  }
  .chart {
    margin: 0 6px;
  }
  .raw {
    display: none;
  }
  .tools {
    gap: 1px;
  }
}
</style>

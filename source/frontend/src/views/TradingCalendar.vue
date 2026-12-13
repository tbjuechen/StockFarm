<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { request, count } from "../api/processes";
const coverage = ref(true);
interface Day {
  trade_date: number;
  is_open: number;
  prev_trade_date: number | null;
  next_trade_date: number | null;
  archive_bars: number;
  known_status: number;
  unknown_status: number;
  expected: number | null;
  received: number | null;
}
interface Month {
  first: number | null;
  last: number | null;
  days: Day[];
}
const today = Number(
  new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" })
    .format(new Date())
    .replaceAll("-", ""),
);
const exchange = ref("SH"),
  selected = ref(today);
const year = computed(() => Math.floor(selected.value / 10000));
const month = computed(() => Math.floor(selected.value / 100) % 100);
const start = computed(() => year.value * 10000 + month.value * 100);
const data = ref<Month>(),
  loading = ref(false),
  error = ref("");
const days = computed(
  () => new Map(data.value?.days.map((d) => [d.trade_date, d])),
);
const active = computed(() => days.value.get(selected.value));
const opened = computed(
  () => data.value?.days.filter((d) => d.is_open).length ?? 0,
);
const length = computed(() =>
  new Date(Date.UTC(year.value, month.value, 0)).getUTCDate(),
);
const cells = computed(() => {
  const offset =
    (new Date(Date.UTC(year.value, month.value - 1, 1)).getUTCDay() + 6) % 7;
  return Array.from(
    { length: Math.ceil((offset + length.value) / 7) * 7 },
    (_, i) => {
      const n = i - offset + 1;
      if (n < 1 || n > length.value) return null;
      const date = start.value + n;
      return { date, n, day: days.value.get(date) };
    },
  );
});
function format(n: number | null | undefined) {
  return n ? String(n).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3") : "—";
}
function move(delta: number) {
  const d = new Date(Date.UTC(year.value, month.value - 1 + delta, 1));
  selected.value = d.getUTCFullYear() * 10000 + (d.getUTCMonth() + 1) * 100 + 1;
}
function label(day?: Day) {
  if (!day) return "未覆盖";
  if (!day.is_open) return "休市";
  if (!coverage.value) return "开市";
  if (day.archive_bars) return "有量价";
  if (day.expected === null) return "待补";
  if (day.unknown_status)
    return (
      Math.floor(
        (100 * (day.received ?? 0)) / (day.expected + day.unknown_status),
      ) + "%"
    );
  if (!day.expected) return "无需补";
  if (day.received === day.expected) return "齐全";
  return day.received
    ? Math.floor((day.received * 100) / day.expected) + "%"
    : "待补";
}
let seq = 0;
async function load() {
  const id = ++seq;
  loading.value = true;
  error.value = "";
  data.value = undefined;
  try {
    const result = await request<Month>(
      `metadata/calendar?exchange=${exchange.value}&year=${year.value}&month=${month.value}`,
    );
    if (id === seq) data.value = result;
  } catch (e) {
    if (id === seq)
      error.value = e instanceof Error ? e.message : "无法读取日历";
  } finally {
    if (id === seq) loading.value = false;
  }
}
watch([start, exchange], load, { immediate: true });
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <div>
        <h1>交易日历</h1>
        <span v-if="data?.first"
          >本地覆盖　{{ format(data.first) }} 至 {{ format(data.last) }}</span
        >
        <span v-else>{{ loading ? "读取中…" : "尚无交易日历" }}</span>
      </div>
      <div class="calendar-options">
        <label><input type="checkbox" v-model="coverage" />显示日 K 覆盖</label>
        <div class="switch">
          <button
            v-for="(name, key) in { SH: '上交所', SZ: '深交所' }"
            :key="key"
            :aria-pressed="exchange === key"
            @click="exchange = key"
          >
            {{ name }}
          </button>
        </div>
      </div>
    </div>
    <section>
      <div class="toolbar">
        <div class="controls">
          <button
            aria-label="上个月"
            :disabled="start <= 19900100"
            @click="move(-1)"
          >
            ‹
          </button>
          <select
            aria-label="年份"
            :value="year"
            @change="
              selected =
                Number(($event.target as HTMLSelectElement).value) * 10000 +
                month * 100 +
                1
            "
          >
            <option
              v-for="i in Math.floor(today / 10000) - 1988"
              :key="i"
              :value="1989 + i"
            >
              {{ 1989 + i }} 年
            </option>
          </select>
          <select
            aria-label="月份"
            :value="month"
            @change="
              selected =
                year * 10000 +
                Number(($event.target as HTMLSelectElement).value) * 100 +
                1
            "
          >
            <option v-for="i in 12" :key="i" :value="i">{{ i }} 月</option>
          </select>
          <button
            aria-label="下个月"
            :disabled="start >= (Math.floor(today / 10000) + 1) * 10000 + 1200"
            @click="move(1)"
          >
            ›
          </button>
          <button @click="selected = today">今天</button>
        </div>
        <div v-if="data" class="legend">
          <span>交易日 {{ opened }}</span
          ><span>休市 {{ days.size - opened }}</span
          ><span>未覆盖 {{ length - days.size }}</span>
        </div>
      </div>
      <p v-if="error" role="alert">
        {{ error }} <button @click="load">重试</button>
      </p>
      <p v-else-if="loading">正在读取…</p>
      <p v-else-if="!data?.first">
        请在<a href="#/processes">进程管理</a>中同步元数据。
      </p>
      <template v-else>
        <div class="grid">
          <div
            v-for="weekday in '一二三四五六日'"
            :key="weekday"
            class="weekday"
          >
            周{{ weekday }}
          </div>
          <template v-for="(c, index) in cells" :key="index">
            <button
              v-if="c"
              :class="
                !c.day ? 'unknown-day' : c.day.is_open ? 'open' : 'closed'
              "
              :aria-pressed="selected === c.date"
              :aria-label="format(c.date) + ' ' + label(c.day)"
              @click="selected = c.date"
            >
              <b>{{ c.n }}</b><em v-if="c.date === today">今</em>
              <span
                :class="{
                  missing:
                    coverage &&
                    c.day?.is_open &&
                    (c.day.unknown_status > 0 ||
                      c.day.expected === null ||
                      c.day.received !== c.day.expected),
                }"
                >{{ label(c.day) }}</span
              >
            </button>
            <div v-else class="blank"></div>
          </template>
        </div>
        <div class="details">
          <div>
            <b>{{ format(selected) }}</b>　{{
              active ? (active.is_open ? "交易日" : "休市") : "日历未覆盖"
            }}
            <div v-if="active" class="neighbors">
              <button
                :disabled="!active.prev_trade_date"
                @click="selected = active.prev_trade_date ?? selected"
              >
                前一交易日 {{ format(active.prev_trade_date) }}
              </button>
              <button
                :disabled="!active.next_trade_date"
                @click="selected = active.next_trade_date ?? selected"
              >
                后一交易日 {{ format(active.next_trade_date) }}
              </button>
            </div>
          </div>
          <div v-if="coverage && active?.is_open">
            <b>日 K 覆盖</b>
            <div v-if="active.archive_bars">
              通达信量价 {{ count(active.archive_bars) }} 只 · 复权因子待补
            </div>
            <div v-if="active.expected === null">
              缺少当日证券交易状态，暂无法核对。
            </div>
            <div v-else>
              已确认 {{ count(active.received ?? 0) }} /
              {{ count(active.expected) }} 只 · 待补
              {{ count(active.expected - (active.received ?? 0)) }} 只 · 停牌
              {{ count(active.known_status - active.expected) }} 只<template
                v-if="active.unknown_status"
              >
                · 状态待补 {{ count(active.unknown_status) }} 只</template
              >
            </div>
          </div>
        </div>
      </template>
    </section>
    <p v-if="coverage" class="note">
      <a href="#/daily">日 K 回补</a> · 日 K
      覆盖仅统计已确认正常交易的股票。通达信量价单独计数，与已确认的股票可能重叠。
    </p>
  </main>
</template>
<style scoped>
.calendar-options,
.calendar-options label {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.calendar-options label {
  gap: 5px;
  cursor: pointer;
  accent-color: #08775f;
}
.heading {
  flex-wrap: wrap;
  gap: 10px;
}

.switch,
.controls,
.toolbar,
.legend,
.details,
.neighbors {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.toolbar,
.details {
  padding: 16px 20px;
  justify-content: space-between;
}
.switch {
  padding: 3px;
  background: #e5ebee;
  border-radius: 8px;
  gap: 0;
}
.switch button {
  padding: 6px 14px;
  border-radius: 6px;
  color: #5b707a;
}
.switch [aria-pressed="true"] {
  background: white;
  color: #08775f;
}
.controls button,
select {
  border: 1px solid #dce4e7;
  border-radius: 6px;
  background: white;
  height: 32px;
  min-width: 32px;
  font: inherit;
  font-weight: 550;
  padding: 0 8px;
  color: #24424a;
}
.controls button:hover,
.grid button:hover {
  filter: none;
  background: #e5f5ef;
}
.legend,
.details,
.note {
  font-size: 13px;
  color: #637583;
}
.legend {
  gap: 14px;
}
.legend span:before {
  display: inline-block;
  content: "";
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #0a9475;
  margin-right: 5px;
}
.legend span:nth-child(2):before {
  background: #899ba6;
}
.legend span:last-child:before {
  background: #fff;
  border: 1px dashed #9ba8ae;
}
.grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 1px;
  background: #e5ebed;
  border-block: 1px solid #e5ebed;
}
.weekday,
.blank {
  background: #f8fafb;
  text-align: center;
  padding: 8px 0;
  color: #637583;
  font-size: 12px;
}
.grid button {
  min-height: 76px;
  text-align: left;
  padding: 10px 14px;
  background: white;
  color: #08775f;
}
.grid b {
  font-size: 17px;
}
.grid span {
  display: block;
  font-size: 12px;
  margin-top: 5px;
  font-weight: 400;
}
.grid .closed {
  background: #f4f6f8;
  color: #627580;
}
.grid .unknown-day {
  color: #94a1aa;
}
.grid .unknown-day span {
  color: #798793;
}
.grid .open {
  background: #f0faf6;
}
.grid .missing {
  color: #aa5500;
  font-weight: 600;
}
.grid button[aria-pressed="true"] {
  box-shadow: inset 0 0 0 2px #0a9475;
}
em {
  font-size: 11px;
  font-style: normal;
  margin-left: 5px;
  color: #08775f;
}
.details {
  line-height: 2;
}
.details b {
  color: #152d35;
  font-size: 14px;
}
.neighbors button {
  padding: 0;
}
p {
  padding: 0 18px;
}
.note {
  padding: 0;
}
@media (max-width: 850px) {
  .grid button {
    min-height: 62px;
    padding: 6px 3px;
    text-align: center;
  }
  .grid b {
    font-size: 14px;
  }
  .grid span {
    font-size: 11px;
  }
  .controls {
    gap: 4px;
  }
  .toolbar,
  .details {
    padding: 12px;
  }
  .heading {
    gap: 10px;
    flex-wrap: wrap;
  }
}
</style>

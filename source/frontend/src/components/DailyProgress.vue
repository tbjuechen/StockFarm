<script setup lang="ts">
import { computed } from "vue";
import { count, type Run, type Transfer } from "../api/processes";
const props = defineProps<{ run: Run; clock: number }>();
const source = computed(() => props.run.options?.source);
const enrichment = computed(() =>
  ["qlib", "update", "bootstrap"].includes(source.value ?? ""),
);
const enriched = computed(
  () => props.run.transfers[props.run.stages.length - 2],
);
const archive = computed(() => props.run.options?.source === "tdx");
const stock = computed(() => props.run.options?.strategy === "stock");
const dl = computed(() => props.run.transfers[1]);
const stockUnit = computed(() =>
  dl.value && dl.value.unit !== "stock" ? "批" : "只",
);
const batched = computed(() => !!dl.value?.batch_size);
const written = computed(() => (batched.value ? dl.value : saved.value));
const writeRate = computed(() => {
  const t = dl.value;
  return t?.write_ms
    ? count(
        Math.round((((t.bars ?? 0) + (t.suspended ?? 0)) * 1000) / t.write_ms),
      )
    : "—";
});
const saved = computed(() => props.run.transfers[stock.value ? 2 : 1]);
const live = computed(() => props.run.state === "running");
const qps = computed(() => {
  const t = dl.value;
  if (!t?.requests || !t.download_ms) return "—";
  const elapsed =
    t.download_ms +
    (live.value && props.run.step === 1
      ? Math.max(0, props.clock - (t.received_at ?? props.clock))
      : 0);
  return ((1000 * t.requests) / elapsed).toFixed(2);
});
const tracks = computed(() =>
  enrichment.value
    ? props.run.stages.flatMap((name, index) => {
        const t = props.run.transfers[index];
        if (!t && index !== props.run.stages.length - 2) return [];
        return [{ name, t, unit: t?.unit === "stock" ? "只" : "天" }];
      })
    : archive.value
      ? [
          { name: "整包下载", t: props.run.transfers[0], unit: "MiB" },
          { name: "量价导入", t: dl.value, unit: "只" },
        ]
      : [
          {
            name: stock.value ? "股票下载" : "交易日回补",
            t: dl.value,
            unit: stock.value ? stockUnit.value : "天",
          },
          ...(batched.value && dl.value
            ? [
                {
                  name: "本次入库",
                  t: {
                    ...dl.value,
                    pages: dl.value.committed ?? 0,
                    total: (dl.value.total ?? 0) - (dl.value.reused ?? 0),
                  },
                  unit: "只",
                },
              ]
            : stock.value
              ? [{ name: "逐日入库", t: saved.value, unit: "天" }]
              : []),
        ],
);
function percent(t?: Transfer) {
  if (!t) return "—";
  if (t.total == null) return "—";
  if (!t.total || t.pages === t.total) return "100%";
  return Math.min(9999, Math.round((t.pages * 10000) / t.total)) / 100 + "%";
}
function duration(seconds: number) {
  const n = Math.ceil(seconds);
  if (n < 60) return n + " 秒";
  if (n < 3600) return Math.floor(n / 60) + " 分 " + (n % 60) + " 秒";
  return Math.floor(n / 3600) + " 小时 " + Math.floor((n % 3600) / 60) + " 分";
}
const estimate = computed(() => {
  const t = props.run.transfers[props.run.step];
  if (!live.value || !t?.total) return "—";
  const done = t.pages - (t.reused ?? 0);
  if (!done) return "估算中…";
  const remaining = t.total - t.pages;
  if (!remaining) return "收尾中";
  const elapsed =
    t.download_ms ??
    t.write_ms ??
    (t.received_at ?? props.clock) - t.started_at;
  return "约 " + duration((elapsed / 1000 / done) * remaining);
});
</script>
<template>
  <section class="daily">
    <header>
      <b>日 K 回补</b
      ><span class="tag">{{
        enrichment
          ? (run.stages[run.step] ?? "完成")
          : archive
            ? "通达信整包"
            : stock
              ? "按股票"
              : "按交易日"
      }}</span
      ><span v-if="!archive && !enrichment"
        >BaoStock · {{ run.options?.workers ?? 1 }} Worker</span
      ><span v-if="run.writer_pid">写库 PID {{ run.writer_pid }}</span
      ><a href="#/calendar">查看交易日历 →</a>
    </header>
    <div class="body">
      <div v-for="{ name, t, unit } in tracks" :key="name" class="track">
        <div class="line">
          <b>{{ name }}</b><span v-if="t?.unit === 'bytes'"
            >{{ (t.rows / 1048576).toFixed(1) }}
            <template v-if="t.total"
              >/ {{ (t.total / 1048576).toFixed(1) }}</template
            >
            MiB</span
          ><span v-else-if="t"
            >{{ count(t.pages) }} / {{ count(t.total ?? 0) }} {{ unit }}</span
          ><span v-else>等待开始</span><strong>{{ percent(t) }}</strong>
        </div>
        <progress
          :aria-label="name"
          :max="t?.total || 1"
          :value="t?.total ? t.pages : t?.total === 0 ? 1 : 0"
        ></progress>
      </div>
      <div v-if="enrichment" class="stats archive">
        <div>
          <span>当前阶段预计剩余</span><b>{{ estimate }}</b>
        </div>
        <div>
          <span>已写因子（条）</span><b>{{ count(enriched?.factors ?? 0) }}</b>
        </div>
        <div>
          <span>已写指标（股日）</span
          ><b>{{ count(enriched?.records ?? 0) }}</b>
        </div>
        <div>
          <span>复用 / 未匹配（只）</span
          ><b>{{ enriched?.reused ?? 0 }} / {{ enriched?.missing ?? 0 }}</b>
        </div>
      </div>
      <div v-else-if="archive" class="stats archive">
        <div>
          <span>当前阶段预计剩余</span><b>{{ estimate }}</b>
        </div>
        <div>
          <span>已读取日 K</span><b>{{ count(dl?.records ?? 0) }}</b>
        </div>
        <div>
          <span>已写入日 K</span><b>{{ count(dl?.bars ?? 0) }}</b>
        </div>
        <div>
          <span>未匹配股票</span><b>{{ dl ? count(dl.missing ?? 0) : "—" }}</b>
        </div>
      </div>
      <div v-else class="stats">
        <div>
          <span>{{
            stock
              ? run.step === 2
                ? "预计入库剩余"
                : "预计下载剩余"
              : "预计剩余时间"
          }}</span><b>{{ estimate }}</b>
        </div>
        <div>
          <span>平均 QPS</span><b>{{ qps }}</b>
        </div>
        <div>
          <template v-if="batched"
            ><span>写入速度（条/秒）</span><b>{{ writeRate }}</b></template
          >
          <template v-else
            ><span>已提交交易日</span
            ><b>{{ count(saved?.rows ?? 0) }}</b></template
          >
        </div>
        <div>
          <span>日 K 条数</span><b>{{ count(written?.bars ?? 0) }}</b>
        </div>
        <div>
          <span>停牌记录</span><b>{{ count(written?.suspended ?? 0) }}</b>
        </div>
        <div :class="{ error: dl?.failed || saved?.failed }">
          <span>失败{{ stock ? "（" + stockUnit + " / 天）" : "天数" }}</span
          ><b
            >{{ stock ? (dl?.failed ?? 0) + " / " : ""
            }}{{ saved?.failed ?? 0 }}</b
          >
        </div>
      </div>
    </div>
    <footer v-if="enrichment">
      <span v-if="enriched"
        >Qlib {{ enriched.release }} · {{ enriched.range }}</span
      >
      <span v-if="source === 'bootstrap' && run.transfers[2]"
        >通达信写入 {{ count(run.transfers[2].bars ?? 0) }} 条</span
      >
      <span>{{ run.last }}</span>
    </footer>
    <footer v-else>
      <span v-if="batched"
        >每批 {{ dl?.batch_size }} 只 · 写入
        {{ ((dl?.write_ms ?? 0) / 1000).toFixed(2) }} 秒</span
      >
      <span v-if="dl?.factors != null"
        >复权因子 {{ count(dl.factors) }} 条</span
      >
      <span v-if="dl?.range">{{ dl.range }}</span>
      <span v-if="stock && dl?.records">已接收 {{ count(dl.records) }} 条</span
      ><span v-if="dl?.reused"
        >复用 {{ count(dl.reused) }} {{ stockUnit }}</span
      >
      <span v-if="live && run.step === 1 && dl?.active?.length"
        >下载中　{{ dl.active.join(" · ") }}</span
      >
      <span v-else>{{ run.last }}</span>
      <span v-if="!live && saved?.cursor">最近处理　{{ saved.cursor }}</span>
    </footer>
  </section>
</template>
<style scoped>
.daily {
  white-space: normal;
  color: #617681;
  font-size: 13px;
}
header,
footer,
.line {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-wrap: wrap;
}
header,
footer,
.body {
  padding: 16px 22px;
}
header {
  border-bottom: 1px solid #e7eeef;
}
b {
  color: #19353e;
}
header b {
  font-size: 15px;
}
a,
strong {
  margin-left: auto;
  text-decoration: none;
  color: #08775f;
}
.tag {
  color: #08775f;
  background: #e7f6f0;
  border-radius: 6px;
  padding: 2px 8px;
  font-size: 12px;
}
strong {
  font-size: 17px;
}
progress {
  height: 9px;
  display: block;
  margin: 7px 0 18px;
}
progress::-webkit-progress-value {
  min-width: 0;
}
.stats {
  display: grid;
  grid-template-columns: 1.6fr repeat(5, 1fr);
  gap: 12px;
}
.stats.archive {
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
}
.stats b {
  display: block;
  font-size: 18px;
  margin-top: 3px;
}
.stats > div + div {
  border-left: 1px solid #e6edee;
  padding-left: 16px;
}
.error b {
  color: #ba413e;
}
footer {
  background: #f8fbfb;
  border-top: 1px solid #e7eeef;
  padding-block: 12px;
}
footer span + span {
  margin-left: auto;
}
</style>

<script setup lang="ts">
import { bytes, type PerformanceSample } from "../api/processes";
const databases = {
  intraday: "全市场分时",
  snapshots: "看板分时",
  daily: "日 K",
  financial: "财务",
  factors: "因子",
  metadata: "元数据",
  system: "系统",
  user: "用户",
};
defineProps<{ sample?: PerformanceSample | null }>();
function percent(n?: number | null) {
  return n == null ? "—" : n.toFixed(n > 0 && n < 1 ? 2 : 1) + "%";
}
function rate(n?: number | null) {
  return n == null
    ? "—"
    : n.toLocaleString("zh-CN", { maximumFractionDigits: 1 });
}
</script>
<template>
  <section class="perf" aria-label="实时性能">
    <div
      :title="
        '系统总内存 ' + bytes(sample?.memory_total) + '，CPU 按整机总算力计算'
      "
    >
      <h2>
        <svg viewBox="0 0 24 24">
          <rect x="5" y="5" width="14" height="14" rx="2" />
          <path
            d="M9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"
          /></svg
        >系统
      </h2>
      <p>
        CPU <b>{{ percent(sample?.cpu) }}</b>
      </p>
      <p>
        内存 <b>{{ percent(sample?.memory) }}</b>
      </p>
    </div>
    <div
      title="后端与全部子进程的 CPU 占整机比例、常驻内存合计（RSS，可能重复计算共享页）"
    >
      <h2>
        <svg viewBox="0 0 24 24"><path d="M2 13h5l3-9 4 16 3-10 2 3h3" /></svg
        >StockFarm <small v-if="sample">{{ sample.processes }} 个进程</small>
      </h2>
      <p>
        CPU <b>{{ percent(sample?.service_cpu) }}</b>
      </p>
      <p>
        内存 <b>{{ bytes(sample?.rss) }}</b>
      </p>
    </div>
    <div title="整机所有网络接口的接收和发送速率，包含本机回环流量">
      <h2>
        <svg viewBox="0 0 24 24">
          <path d="M7 4v16m-5-5 5 5 5-5M17 20V4m-5 5 5-5 5 5" /></svg
        >网络 <small>每秒</small>
      </h2>
      <p>
        ↓ <b>{{ bytes(sample?.rx) }}</b>
      </p>
      <p>
        ↑ <b>{{ bytes(sample?.tx) }}</b>
      </p>
    </div>
    <div
      class="sqlite"
      title="后端和采集进程的 SQLite 查询次数与受影响行数，包含进程日志及回滚前的变更。按进度事件汇总，非磁盘读写字节。"
    >
      <h2>
        <svg viewBox="0 0 24 24">
          <ellipse cx="12" cy="5" rx="8" ry="3" />
          <path d="M4 5v14a8 3 0 0 0 16 0V5M4 12a8 3 0 0 0 16 0" /></svg
        >SQLite <small>每秒</small>
        <svg class="arrow" viewBox="0 0 16 16"><path d="m4 6 4 4 4-4" /></svg>
        <button
          type="button"
          popovertarget="database-sizes"
          aria-label="查看 SQLite 数据库大小"
        ></button>
      </h2>
      <p>
        读 <b>{{ rate(sample?.reads) }}</b> 次
      </p>
      <p>
        写 <b>{{ rate(sample?.writes) }}</b> 行
      </p>
    </div>
    <section id="database-sizes" class="databases" popover="auto">
      <h2>数据库大小</h2>
      <template v-for="(label, name) in databases" :key="name">
        <p :title="name === 'factors' ? 'factors.db + factors/*.db' : name + '.db'">
          {{ label }} <b>{{ bytes(sample?.database_bytes?.[name]) }}</b>
        </p>
        <p v-if="name === 'factors'" class="results">
          其中二进制结果 <span>{{ bytes(sample?.factor_result_bytes) }}</span>
        </p>
      </template>
      <small>各库大小含 WAL 和 SHM</small>
    </section>
  </section>
</template>
<style scoped>
.perf {
  display: grid;
  grid-template-columns: 1fr 1.17fr 1.1fr 1.1fr;
  margin-bottom: 16px;
  padding: 14px 0;
  container-type: inline-size;
}
.sqlite {
  position: relative;
}
.sqlite button {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
}
.sqlite:hover h2,
.perf:has(:popover-open) .sqlite h2 {
  color: #078266;
}
.sqlite .arrow {
  width: 13px;
}
.perf:has(:popover-open) .arrow {
  transform: rotate(180deg);
}
.databases {
  box-sizing: border-box;
  width: min(280px, 92vw);
  max-height: 85dvh;
  overflow: auto;
  padding: 16px 18px;
  border: 1px solid #dce8e7;
  border-radius: 12px;
  background: white;
  box-shadow: 0 8px 32px #15343c24;
}
.databases p {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 7px 0;
}
.databases .results {
  padding: 0 0 6px 12px;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.databases b {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.databases small {
  display: block;
  margin-top: 5px;
  padding-top: 10px;
  border-top: 1px solid #e5edee;
}
.perf > div {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  column-gap: clamp(9px, 1.55cqw, 19px);
  padding: 0 clamp(12px, 1.8cqw, 22px);
  border-left: 1px solid #e5edee;
}
.perf > div:first-child {
  border: none;
}
h2 {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 7px;
  color: #47616c;
  font-size: 13px;
  font-weight: 600;
  margin: 0 0 5px;
}
svg {
  width: 16px;
  height: 16px;
  stroke: #0a876c;
  stroke-width: 1.8;
  fill: none;
  stroke-linejoin: round;
  stroke-linecap: round;
}
small {
  font-size: 11px;
  font-weight: 400;
  margin: 0;
  color: #70838c;
}
p {
  margin: 0;
  white-space: nowrap;
  color: #647a86;
  font-size: 12px;
}
b {
  font-size: clamp(13px, 1.45cqw, 16px);
  font-weight: 600;
  color: #15343c;
}
@container (max-width:900px) {
  .perf > div {
    padding-inline: 9px;
    column-gap: 7px;
  }
  p {
    font-size: 11px;
  }
}
@container (max-width:710px) {
  .perf > div:nth-child(n) {
    grid-column: span 2;
  }
  .perf > div:nth-child(odd) {
    border: none;
  }
  .perf > div:nth-child(n + 3) {
    margin-top: 13px;
  }
}
@container (max-width:465px) {
  .perf > div {
    display: block;
    padding: 0 10px;
  }
  h2 {
    gap: 4px;
    font-size: 12px;
  }
  small {
    font-size: 10px;
  }
}
</style>

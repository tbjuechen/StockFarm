<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { request, count } from "../api/processes";
const emit = defineEmits<{ close: []; started: [] }>();
const dialog = ref<HTMLDialogElement>();
const status = ref<{
  year: number;
  tables: number;
  batches: number;
  matched: number;
  updated: number | null;
}>();
const form = ref({
  start: 1990,
  end: new Date().getFullYear(),
  full: false,
  qps: 2,
  workers: 3,
});
const error = ref(""),
  busy = ref(false);
onMounted(async () => {
  dialog.value?.showModal();
  try {
    const result =
      await request<NonNullable<typeof status.value>>("financial/status");
    status.value = result;
    form.value.end = result.year;
  } catch {
    error.value = "无法读取财务库状态，请关闭后重试";
  }
});
const years = computed(() => {
  const { start, end } = form.value;
  return Number.isInteger(start) &&
    Number.isInteger(end) &&
    start >= 1990 &&
    end <= (status.value?.year ?? 0) &&
    start <= end
    ? end - start + 1
    : 0;
});
function range(n: number) {
  if (!status.value) return;
  form.value.end = status.value.year;
  form.value.start = n ? Math.max(1990, status.value.year - n + 1) : 1990;
}
async function submit() {
  if (!status.value || busy.value || !years.value) return;
  error.value = "";
  busy.value = true;
  try {
    await request("financial/backfill", "POST", form.value);
    emit("started");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "启动失败";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <dialog
    ref="dialog"
    aria-labelledby="financial-title"
    @close="emit('close')"
    @click.self="!busy && dialog?.close()"
    @cancel="busy && $event.preventDefault()"
  >
    <div>
      <header>
        <div>
          <h2 id="financial-title">财务回补</h2>
          沪深 A 股 · 按报告期回补
        </div>
        <button
          type="button"
          aria-label="关闭"
          :disabled="busy"
          @click="dialog?.close()"
        >
          ×
        </button>
      </header>
      <div class="source">
        <div>
          <b>东方财富 F10</b><span>每年 {{ status?.tables ?? "—" }} 批</span>
        </div>
        <small>资产负债表 · 利润表 · 现金流量表 · 主要指标</small>
      </div>
      <nav aria-label="回补方式">
        <button
          v-for="(name, index) in ['增量回补', '全量回补']"
          :key="name"
          :disabled="busy"
          :class="{ chosen: form.full === !!index }"
          :aria-pressed="form.full === !!index"
          @click="form.full = !!index"
        >
          {{ name }}
        </button>
      </nav>
      <form @submit.prevent="submit">
        <div class="quick">
          <b>回补区间</b>
          <button
            type="button"
            v-for="n in [1, 3, 5, 0]"
            :key="n"
            :disabled="busy || !status"
            :aria-pressed="
              form.end === status?.year &&
              (n ? years === n : form.start === 1990)
            "
            @click="range(n)"
          >
            {{ n === 0 ? "全部历史" : n === 1 ? "今年" : "近 " + n + " 年" }}
          </button>
        </div>
        <fieldset class="fields" :disabled="busy || !status">
          <label
            >起始报告年<input
              type="number"
              min="1990"
              :max="form.end"
              v-model.number="form.start"
              required
          /></label>
          <label
            >结束报告年<input
              type="number"
              :min="form.start"
              :max="status?.year"
              v-model.number="form.end"
              required
          /></label>
          <label
            >总请求速率（QPS）<input
              type="number"
              min="0.2"
              max="5"
              step="0.1"
              v-model.number="form.qps"
              required
          /></label>
          <label
            >下载线程<input
              type="number"
              min="1"
              max="5"
              v-model.number="form.workers"
              required
          /></label>
        </fieldset>
        <div class="stats" v-if="status">
          <div>
            所选年度<strong>{{ years || "—" }}</strong>
          </div>
          <div>
            区间总批次<strong>{{
              years ? count(years * status.tables) : "—"
            }}</strong>
          </div>
          <div>
            全库已提交<strong>{{ count(status.batches) }} 批</strong>
          </div>
          <div>
            全库匹配记录<strong>{{ count(status.matched) }} 条</strong>
          </div>
        </div>
        <p v-if="status?.updated">
          最近提交
          {{
            new Date(status.updated).toLocaleString("zh-CN", {
              timeZone: "Asia/Shanghai",
            })
          }}
        </p>
        <p role="alert" v-if="error">{{ error }}</p>
        <footer>
          <div>
            {{
              form.full
                ? "重新请求所选年份的全部报表，保留已有版本。"
                : "跳过已提交的历史批次，重查当年和上一年。证券范围变化后重新扫描。"
            }}
          </div>
          <button class="primary" :disabled="busy || !status || !years">
            {{ busy ? "启动中…" : "开始回补" }}
          </button>
        </footer>
      </form>
    </div>
  </dialog>
</template>
<style scoped src="./backfill.css"></style>
<style scoped>
.source {
  margin: 20px 24px 0;
  border: 1px solid #3aaa91;
  border-radius: 10px;
  color: #08775f;
  background: #f0faf6;
  padding: 12px 14px;
}
.source div {
  display: flex;
  align-items: center;
  gap: 10px;
}
.source span {
  font-size: 11px;
  background: #dcf3ea;
  border-radius: 4px;
  padding: 2px 5px;
}
.source small {
  display: block;
  margin-top: 4px;
  line-height: 1.6;
}
.quick button[aria-pressed="true"] {
  color: #08775f;
  background: #edf8f4;
  border-radius: 6px;
}
.fields {
  padding: 0;
  min-width: 0;
  border: 0;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
footer div {
  flex: 1 1 240px;
  line-height: 1.65;
}
@media (max-width: 680px) {
  header {
    padding: 12px 16px 0;
  }
  .source {
    margin: 10px 16px 0;
    padding: 8px 10px;
  }
  nav {
    height: 44px;
    padding: 0 16px;
  }
  form {
    padding: 12px 16px;
  }
  .stats {
    padding: 10px 12px;
  }
  strong {
    margin-top: 2px;
  }
  input {
    padding: 8px;
  }
  footer {
    gap: 8px;
  }
  .fields,
  .stats {
    gap: 10px;
    margin: 12px 0;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .quick {
    gap: 6px;
  }
  .quick b {
    display: none;
  }
  .quick button {
    padding: 6px;
  }
  footer button {
    width: 100%;
  }
}
</style>

<script setup lang="ts">
import { onMounted, ref } from "vue";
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
    status.value = await request("financial/status");
    form.value.end = status.value!.year;
  } catch {
    error.value = "无法读取财务库状态，请关闭后重试";
  }
});
async function submit() {
  if (!status.value || busy.value) return;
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
    @cancel.prevent="!busy && emit('close')"
  >
    <form @submit.prevent="submit">
      <h2 id="financial-title">财务回补</h2>
      <p>
        东方财富 F10 · 本地沪深 A 股<br />利润表、资产负债表、现金流量表和主要指标
      </p>
      <aside v-if="status">
        已提交 {{ count(status.batches) }} 批 · 匹配
        {{ count(status.matched) }} 条
        <div v-if="status.updated">
          最近提交
          {{
            new Date(status.updated).toLocaleString("zh-CN", {
              timeZone: "Asia/Shanghai",
            })
          }}
        </div>
      </aside>
      <fieldset :disabled="busy || !status">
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
        <label class="wide"
          >回补方式<select v-model="form.full">
            <option :value="false">增量续传</option>
            <option :value="true">全量重新请求</option>
          </select></label
        >
      </fieldset>
      <p>
        {{
          form.full
            ? "重新请求所选年份，保留已存版本。"
            : "跳过已完成的历史批次，当年和上一年会重新检查。证券范围变动时重新扫描。"
        }}每年 {{ status?.tables }} 批，早年可能缺报。
      </p>
      <p role="alert" v-if="error">{{ error }}</p>
      <footer>
        <button
          type="button"
          class="secondary"
          :disabled="busy"
          @click="emit('close')"
        >
          取消</button
        ><button class="primary" :disabled="busy || !status">
          {{ busy ? "正在启动…" : "启动回补" }}
        </button>
      </footer>
    </form>
  </dialog>
</template>
<style scoped>
dialog {
  border: 0;
  border-radius: 16px;
  color: #152d35;
  padding: 24px;
  width: min(460px, 92vw);
}
dialog::backdrop {
  background: #0d202b73;
  backdrop-filter: blur(2px);
}
h2 {
  font-size: 20px;
  margin: 0;
}
p,
aside {
  color: #637583;
  font-size: 13px;
  line-height: 1.65;
}
aside {
  background: #edf8f5;
  color: #08775f;
  padding: 10px 14px;
  border-radius: 8px;
}
fieldset {
  border: 0;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
  padding: 0;
  margin: 18px 0;
  min-width: 0;
}
label {
  font-size: 13px;
}
input,
select {
  display: block;
  margin-top: 6px;
  width: 100%;
  border: 1px solid #cededb;
  border-radius: 7px;
  padding: 9px;
  background: white;
  color: inherit;
  font-size: 15px;
}
.wide {
  grid-column: 1/-1;
}
footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}
[role="alert"] {
  color: #ad3833;
}
</style>

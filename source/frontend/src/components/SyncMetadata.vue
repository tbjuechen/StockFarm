<script setup lang="ts">
import { ref, onMounted } from "vue";
import { request } from "../api/processes";

const emit = defineEmits<{ close: []; started: [] }>();
const options = [
  {
    key: "trading_calendar",
    name: "交易日历",
    hint: "沪深市场开休市日期及相邻交易日",
  },
  {
    key: "instruments",
    name: "证券资料",
    hint: "股票名称、上市与退市日期、供应商代码映射",
  },
  {
    key: "instrument_status",
    name: "交易状态",
    hint: "最近已发布交易日的交易及停牌状态",
  },
  { key: "industries", name: "行业分类", hint: "更新沪深股票的行业归属" },
];
const dialog = ref<HTMLDialogElement>();
const keys = options.map((o) => o.key);
const selected = ref([...keys]);
const busy = ref(false),
  error = ref("");
onMounted(() => dialog.value?.showModal());
async function submit() {
  if (!selected.value.length || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await request("metadata/refresh", "POST", { datasets: selected.value });
    emit("started");
  } catch (e) {
    error.value = e instanceof Error ? e.message : "提交失败";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <dialog
    ref="dialog"
    aria-labelledby="sync-title"
    @close="emit('close')"
    @click.self="!busy && dialog?.close()"
    @cancel="busy && $event.preventDefault()"
  >
    <form @submit.prevent="submit">
      <div class="bar">
        <h2 id="sync-title">同步元数据</h2>
        <button
          type="button"
          aria-label="关闭"
          :disabled="busy"
          @click="dialog?.close()"
        >
          ×
        </button>
      </div>
      <div class="bar summary">
        BaoStock · 已选 {{ selected.length }} / {{ keys.length }} 项
        <button
          type="button"
          :disabled="busy"
          @click="selected = selected.length === keys.length ? [] : [...keys]"
        >
          {{ selected.length === keys.length ? "清空" : "全选" }}
        </button>
      </div>
      <label v-for="option in options" :key="option.key">
        <input
          v-model="selected"
          :value="option.key"
          :disabled="busy"
          type="checkbox"
          :aria-label="option.name"
        />
        <span
          ><b>{{ option.name }}</b
          ><small>{{ option.hint }}</small></span
        >
      </label>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else>仅下载所选内容。交易状态和行业分类可复用已有证券资料。</p>
      <footer>
        <button type="button" :disabled="busy" @click="dialog?.close()">
          取消</button
        ><button class="primary" :disabled="busy || !selected.length">
          {{ busy ? "提交中…" : "开始同步" }}
        </button>
      </footer>
    </form>
  </dialog>
</template>
<style scoped>
dialog {
  width: min(460px, 94vw);
  color: #152d35;
  border: none;
  border-radius: 15px;
  padding: 0;
  box-shadow: 0 20px 80px #0e263447;
}
dialog::backdrop {
  background: #0d202b73;
  backdrop-filter: blur(2px);
}
form {
  padding: 22px;
}
.bar,
footer,
label {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
h2 {
  margin: 0;
  font-size: 19px;
}
h2 + button {
  font-size: 24px;
  line-height: 1;
  color: #58707a;
}
.summary,
p {
  font-size: 13px;
  margin: 14px 0;
}
.summary,
p:not([role]) {
  color: #637583;
}
label {
  justify-content: start;
  border: 1px solid #dce6e7;
  border-radius: 9px;
  cursor: pointer;
  padding: 10px;
  gap: 10px;
  margin-top: 8px;
}
label:has(:checked) {
  border-color: #a3d4c6;
  background: #f3faf8;
}
input {
  accent-color: #08775f;
  width: 17px;
  height: 17px;
}
small {
  display: block;
}
footer {
  justify-content: flex-end;
  gap: 15px;
  margin-top: 18px;
}
</style>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { bytes, importDaily } from "../api/processes";

const emit = defineEmits<{ close: []; started: [id: string] }>();
const dialog = ref<HTMLDialogElement>();
const file = ref<File>();
const replace = ref(false);
const error = ref("");
const percent = ref(0);
const uploading = ref(false);
let controller: AbortController | undefined;

onMounted(() => dialog.value?.showModal());
onUnmounted(() => controller?.abort());

function select(event: Event) {
  const input = event.target as HTMLInputElement;
  const selected = input.files?.[0];
  input.value = "";
  replace.value = false;
  file.value = undefined;
  error.value = "";
  if (!selected) return;
  if (!selected.name.toLowerCase().endsWith(".sfk") || !selected.size) {
    error.value = "请选择非空的 .sfk 文件";
    return;
  }
  file.value = selected;
}

async function submit() {
  if (!file.value || uploading.value) return;
  if (
    replace.value &&
    !confirm(
      "将用所选文件替换全部日线、停牌、复权因子和 Qlib 数据，文件中没有的本地行情也会删除。确认覆盖？",
    )
  )
    return;
  controller = new AbortController();
  uploading.value = true;
  percent.value = 0;
  error.value = "";
  try {
    const id = await importDaily(
      file.value,
      replace.value,
      controller.signal,
      (n) => (percent.value = n),
    );
    emit("started", id);
  } catch (e) {
    error.value = e instanceof Error ? e.message : "上传失败";
  } finally {
    uploading.value = false;
    controller = undefined;
  }
}
</script>

<template>
  <dialog
    ref="dialog"
    aria-labelledby="import-title"
    @close="emit('close')"
    @cancel="uploading && $event.preventDefault()"
  >
    <form @submit.prevent="submit">
      <h2 id="import-title">离线导入日 K</h2>
      <p>
        选择 StockFarm 导出的 .sfk
        文件。导入期间行情查询和下载暂时不可用，可在进程管理中查看进度。
      </p>
      <label class="picker">
        <input
          type="file"
          accept=".sfk"
          :disabled="uploading"
          @change="select"
        />
        <b>{{ file?.name || "选择离线文件" }}</b>
        <span>{{
          file ? bytes(file.size) + " · 点击重新选择" : "仅支持 .sfk 格式"
        }}</span>
      </label>
      <label class="option">
        <input
          v-model="replace"
          type="checkbox"
          :disabled="uploading || !file"
        />
        覆盖已有行情
      </label>
      <p :class="{ warning: replace }">
        {{
          replace
            ? "全量替换日线、停牌、复权因子和 Qlib 数据，不自动备份。自选股和任务记录保留。"
            : "默认只初始化空日线库。已有行情时，任务会停止并保留原数据。"
        }}
      </p>
      <div v-if="uploading" role="status">
        {{
          percent < 100
            ? "正在上传 " + percent + "%"
            : "上传完成，等待任务确认…"
        }}
        <progress :value="percent" max="100" />
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <footer>
        <button v-if="uploading" type="button" @click="controller?.abort()">
          停止上传
        </button>
        <button v-else type="button" @click="dialog?.close()">取消</button>
        <button
          class="primary"
          :class="{ danger: replace }"
          :disabled="!file || uploading"
        >
          {{ uploading ? "提交中…" : replace ? "覆盖并导入" : "开始导入" }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
dialog {
  width: min(460px, 94vw);
  padding: 22px;
  color: #152d35;
  border: 0;
  border-radius: 15px;
  box-shadow: 0 20px 80px #0e263447;
}
dialog::backdrop {
  background: #0d202b73;
  backdrop-filter: blur(2px);
}
h2 {
  margin: 0;
  font-size: 19px;
}
p,
.picker span {
  font-size: 13px;
}
p:not([role], .warning),
.picker span {
  color: #637583;
}
.picker {
  position: relative;
  display: grid;
  text-align: center;
  gap: 4px;
  padding: 20px 12px;
  border: 1px dashed #85b7ab;
  border-radius: 10px;
  background: #f3faf8;
  color: #08775f;
  overflow-wrap: anywhere;
}
.picker:focus-within {
  outline: 2px solid #08775f;
}
.picker input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
}
.option,
footer {
  display: flex;
  gap: 10px;
  align-items: center;
  margin-top: 18px;
}
.option input {
  margin: 0;
  accent-color: #bd423b;
}
.warning {
  color: #ad3833;
}
.danger {
  background: #ad3833;
}
progress {
  width: 100%;
}
footer {
  justify-content: flex-end;
}
</style>

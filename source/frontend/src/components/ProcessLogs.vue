<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { request, states, type Run, type Detail } from "../api/processes";

const props = defineProps<{ run: Run }>();
defineEmits<{ close: [] }>();
const dialog = ref<HTMLDialogElement>();
const detail = ref<Detail>();
const error = ref("");
let timer: number, stopped = false, pending = false;
async function update() {
  clearTimeout(timer);
  if (stopped || pending || document.hidden) return;
  pending = true;
  try {
    detail.value = await request<Detail>("processes/" + props.run.id);
    error.value = "";
  } catch (e) {
    error.value = e instanceof Error ? e.message : "日志加载失败";
  } finally {
    pending = false;
  }
  if (!stopped && !document.hidden && dialog.value?.open && !detail.value?.finished_at) {
    timer = window.setTimeout(update, 1000);
  }
}
const time = new Intl.DateTimeFormat("zh-CN", {
  timeStyle: "medium",
  hour12: false,
  timeZone: "Asia/Shanghai",
});
function visibilityChanged() {
  clearTimeout(timer);
  if (!document.hidden && dialog.value?.open) void update();
}
onMounted(() => {
  document.addEventListener("visibilitychange", visibilityChanged);
  dialog.value?.showModal();
  update();
});
onUnmounted(() => {
  stopped = true;
  clearTimeout(timer);
  document.removeEventListener("visibilitychange", visibilityChanged);
});
</script>
<template>
  <dialog
    ref="dialog"
    aria-labelledby="log-title"
    @close="$emit('close')"
    @click.self="dialog?.close()"
  >
    <div>
      <div class="log-titlebar">
        <div>
          <h2 id="log-title">
            进程日志
            <span class="badge" :class="(detail ?? run).state">{{
              states[(detail ?? run).state]
            }}</span>
          </h2>
          <span
            >{{ run.name }} · PID {{ (detail ?? run).pid ?? "—" }} ·
            {{ run.id.slice(0, 8) }}</span
          >
        </div>
        <button autofocus aria-label="关闭日志" @click="dialog?.close()">
          ×
        </button>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <div class="console" tabindex="0">
        <div
          v-for="(log, i) in [...(detail?.logs ?? [])].reverse()"
          :key="log.time + '-' + (detail!.logs.length - i)"
        >
          <time>{{ time.format(log.time) }}</time><span :class="log.level">{{
            log.level.toUpperCase()
          }}</span
          ><code>{{ log.message }}</code>
        </div>
        <span v-if="!detail?.logs.length">{{
          detail || error ? "暂无日志" : "正在加载日志…"
        }}</span>
      </div>
      <footer>
        {{ detail?.logs.length ?? 0 }} 条记录 · 最新在前
        <span>{{ detail?.finished_at ? "进程已结束" : "每秒刷新" }}</span>
      </footer>
    </div>
  </dialog>
</template>
<style scoped>
dialog {
  width: min(860px, 94vw);
  padding: 0;
  border: 0;
  border-radius: 14px;
  box-shadow: 0 20px 80px #0e263447;
  color: #152d35;
}
dialog::backdrop {
  background: #0d202b73;
  backdrop-filter: blur(2px);
}
.log-titlebar,
footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 18px 24px;
  color: #657883;
  font-size: 13px;
}
h2 {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 18px;
  color: #152d35;
  margin: 0 0 3px;
}
button {
  font-size: 24px;
  color: #39525b;
  background: #f2f6f6;
  border-radius: 8px;
  width: 34px;
  line-height: 34px;
}
footer {
  padding-block: 12px;
  font-size: 12px;
}
p {
  padding-inline: 24px;
}
.console {
  min-height: 140px;
}
</style>

<script setup lang="ts">
import { ref, onMounted } from "vue";
import { request } from "../api/processes";
type Settings = {
  daily: boolean;
  daily_time: string;
  financial: boolean;
  financial_time: string;
};
const settings = ref<Settings>(),
  enabled = ref(false),
  busy = ref(false),
  error = ref(""),
  saved = ref(false);
const endpoint = "processes/schedule";
async function sync(save = false) {
  busy.value = true;
  error.value = "";
  saved.value = false;
  try {
    const data = await request<{ enabled: boolean; settings: Settings }>(
      endpoint,
      save ? "PUT" : "GET",
      save ? settings.value : undefined,
    );
    settings.value = data.settings;
    enabled.value = data.enabled;
    saved.value = save;
  } catch (e) {
    error.value = e instanceof Error ? e.message : "配置请求失败";
  } finally {
    busy.value = false;
  }
}
onMounted(() => sync());
</script>
<template>
  <details class="schedule">
    <summary>
      定时增量
      <span v-if="settings">{{
        enabled
          ? "日 K " +
            (settings.daily ? settings.daily_time : "关闭") +
            "　财务 " +
            (settings.financial ? settings.financial_time : "关闭")
          : "服务端已停用"
      }}</span>
    </summary>
    <form v-if="settings" @submit.prevent="sync(true)" @input="saved = false">
      <fieldset :disabled="busy">
        <div>
          <label
            ><input type="checkbox" v-model="settings.daily" />日 K 增量</label
          ><small>交易日 · 元数据、日 K 与宽基 · 最早 18:00</small
          ><input
            aria-label="日 K 执行时间"
            type="time"
            required
            min="18:00"
            v-model="settings.daily_time"
          />
        </div>
        <div>
          <label
            ><input
              type="checkbox"
              v-model="settings.financial"
            />财务增量</label
          ><small>每天 · 东方财富 · 今年和去年</small
          ><input
            aria-label="财务执行时间"
            type="time"
            required
            v-model="settings.financial_time"
          />
        </div>
      </fieldset>
      <footer>
        <small>{{
          enabled
            ? "北京时间 · 已过设定时间且今天未调度的任务可能立即启动。"
            : "服务端已禁用定时调度，保存只更新配置。"
        }}</small><span role="status" v-if="saved">已保存</span
        ><button class="primary" :disabled="busy">保存计划</button>
      </footer>
    </form>
    <p v-if="error" role="alert">
      {{ error }} <button v-if="!settings" @click="sync()">重新加载</button>
    </p>
  </details>
</template>
<style scoped>
.schedule {
  margin-bottom: 12px;
  background: white;
  border: 1px solid #dce7e3;
  border-radius: 12px;
  padding: 14px 18px;
  font-size: 14px;
}
summary {
  cursor: pointer;
  font-weight: 650;
}
summary span {
  margin-left: 12px;
  color: #327660;
  font-size: 13px;
}
fieldset {
  min-width: 0;
  border: 0;
  padding: 0;
  margin: 14px 0;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 365px), 1fr));
  gap: 10px;
}
fieldset div {
  display: grid;
  grid-template-columns: 1fr auto;
  align-items: center;
  gap: 5px;
  background: #f4f9f7;
  padding: 12px;
  border-radius: 8px;
}
label {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
}
input[type="checkbox"] {
  accent-color: #327660;
  width: 16px;
  height: 16px;
  margin: 0;
}
input[type="time"] {
  grid-column: 2;
  grid-row: 1/3;
  padding: 6px;
  border: 1px solid #dce7e3;
  border-radius: 6px;
  background: white;
  min-width: 0;
}
small {
  font-size: 12px;
  color: #647681;
}
footer {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  color: #327660;
}
footer small {
  margin-right: auto;
}
p {
  color: #ba4234;
}
</style>

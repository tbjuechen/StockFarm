<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
const props = defineProps<{
  value: string;
  items: Record<string, string>;
  system: Record<string, string>;
  sources?: Record<string, string>;
}>();
const emit = defineEmits<{ select: [id: string] }>();
const open = ref(false),
  query = ref(""),
  index = ref(0);
const search = ref<HTMLInputElement>(),
  trigger = ref<HTMLButtonElement>(),
  root = ref<HTMLElement>();
const keys = computed(() =>
  Object.keys(props.items).filter((k) =>
    (k + " " + props.items[k])
      .toLowerCase()
      .includes(query.value.trim().toLowerCase()),
  ),
);
const group = (k: string) =>
  Object.hasOwn(props.system, k) ? `${props.sources?.system ?? "系统算子"} · 只读` : props.sources?.custom ?? "自定义算子";
function reveal() {
  nextTick(() =>
    root.value?.querySelector(".active")?.scrollIntoView({ block: "nearest" }),
  );
}
watch(query, () => {
  index.value = 0;
  reveal();
});
async function toggle() {
  open.value = !open.value;
  if (open.value) {
    query.value = "";
    await nextTick();
    index.value = Math.max(0, keys.value.indexOf(props.value));
    search.value?.focus();
    reveal();
  }
}
function close() {
  open.value = false;
  trigger.value?.focus();
}
function move(delta: number) {
  const count = keys.value.length;
  if (count) index.value = (index.value + delta + count) % count;
  reveal();
}
function choose(id: string) {
  if (id) {
    emit("select", id);
    close();
  }
}
function blur(e: FocusEvent) {
  if (!root.value?.contains(e.relatedTarget as Node)) open.value = false;
}
</script>
<template>
  <div class="picker" ref="root" @focusout="blur">
    <button
      ref="trigger"
      class="trigger"
      aria-label="选择算子"
      aria-haspopup="listbox"
      :aria-expanded="open"
      @click="toggle"
      @keydown.down.prevent="toggle"
    >
      <b>{{ value || "新建自定义算子" }}</b
      ><span>{{ items[value] }}</span
      ><svg width="16" height="16" viewBox="0 0 16 16" fill="none">
        <path d="m4 6 4 4 4-4" stroke="currentColor" stroke-width="1.6" />
      </svg>
    </button>
    <div v-if="open" class="popup" @mousedown="($event.target as HTMLElement).tagName !== 'INPUT' && $event.preventDefault()">
      <input
        ref="search"
        v-model="query"
        role="combobox"
        aria-expanded="true"
        aria-controls="op-list"
        :aria-activedescendant="
          keys[index] ? 'option-' + keys[index] : undefined
        "
        aria-label="搜索算子"
        placeholder="搜索名称或代码"
        @keydown.down.prevent="move(1)"
        @keydown.up.prevent="move(-1)"
        @keydown.enter.prevent="!$event.isComposing && choose(keys[index])"
        @keydown.esc.stop.prevent="close"
      />
      <div role="listbox" id="op-list" aria-label="算子列表">
        <template v-for="(k, i) in keys" :key="k">
          <small v-if="!i || group(k) !== group(keys[i - 1])">{{
            group(k)
          }}</small>
          <div
            role="option"
            :id="'option-' + k"
            :aria-selected="value === k"
            :class="{ active: index === i }"
            @click="choose(k)"
            @mousemove="index = i"
          >
            <b>{{ k }}</b
            ><span>{{ items[k] }}</span
            ><strong v-if="value === k">✓</strong>
          </div>
        </template>
        <small v-if="!keys.length">未找到匹配的算子</small>
      </div>
    </div>
  </div>
</template>
<style scoped>
.picker {
  position: relative;
  flex: 1 1 250px;
  min-width: 0;
}
.trigger,
[role="option"] {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 9px 12px;
  cursor: pointer;
  border-radius: 7px;
  text-align: left;
  font-size: 14px;
  color: #203a40;
}
.trigger {
  background: white;
  border: 1px solid #cedddc;
  width: 100%;
}
.trigger[aria-expanded="true"] {
  border-color: #16866d;
}
span {
  flex: 1;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  color: #50666c;
}
b,
strong {
  font:
    600 13px ui-monospace,
    monospace;
  color: #08775f;
}
.popup {
  position: absolute;
  top: calc(100% + 5px);
  width: 100%;
  background: white;
  z-index: 20;
  box-sizing: border-box;
  padding: 8px;
  border: 1px solid #dbe7e4;
  border-radius: 12px;
  box-shadow: 0 12px 32px #123f3921;
}
input {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid #cbddd9;
  border-radius: 7px;
  padding: 9px;
}
[role="listbox"] {
  max-height: min(265px, 35vh);
  overflow: auto;
  overscroll-behavior: contain;
}
small {
  display: block;
  padding: 10px 12px 5px;
  color: #71828d;
}
.active {
  background: #e6f5ef;
}
</style>

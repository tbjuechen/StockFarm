<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
const props = defineProps<{
  modelValue: string;
  items: { id: string; revision: number; default_version_id?: string | null }[];
}>();
const emit = defineEmits<{ "update:modelValue": [id: string] }>();
const open = ref(false);
const container = ref<HTMLElement>();
const trigger = ref<HTMLButtonElement>();
const selected = computed(() =>
  props.items.find((item) => item.id === props.modelValue),
);
function dismiss(event: PointerEvent) {
  if (!container.value?.contains(event.target as Node)) open.value = false;
}
function choose(id: string) {
  emit("update:modelValue", id);
  open.value = false;
  trigger.value?.focus();
}
function close() {
  open.value = false;
  trigger.value?.focus();
}
function move(event: KeyboardEvent) {
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  open.value = true;
  requestAnimationFrame(() => {
    const options = [
      ...(container.value?.querySelectorAll<HTMLButtonElement>(
        '[role="option"]',
      ) ?? []),
    ];
    const index = options.indexOf(document.activeElement as HTMLButtonElement);
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? options.length - 1
          : (index + (event.key === "ArrowUp" ? -1 : 1) + options.length) %
            options.length;
    options[next]?.focus();
  });
}
onMounted(() => document.addEventListener("pointerdown", dismiss));
onUnmounted(() => document.removeEventListener("pointerdown", dismiss));
</script>
<template>
  <div
    ref="container"
    class="version-picker"
    @keydown.esc.stop.prevent="close"
    @keydown="move"
    @focusout="
      (event) => {
        if (!container?.contains(event.relatedTarget as Node)) open = false;
      }
    "
  >
    <button
      ref="trigger"
      class="version-trigger"
      aria-label="选择版本"
      aria-haspopup="listbox"
      :aria-expanded="open"
      @click="open = !open"
    >
      <span class="version-prefix">版本</span
      ><span>v{{ selected?.revision }}</span
      ><span
        v-if="selected?.id === selected?.default_version_id"
        class="default-tag"
        >默认</span
      ><svg
        viewBox="0 0 16 16"
        width="14"
        height="14"
        fill="none"
        aria-hidden="true"
        :class="{ rotated: open }"
      >
        <path
          d="m4 6 4 4 4-4"
          stroke="currentColor"
          stroke-width="1.5"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    </button>
    <div v-if="open" class="version-menu" role="listbox" aria-label="版本">
      <div class="menu-caption">
        切换版本 <span>{{ items.length }}</span>
      </div>
      <button
        v-for="item in items"
        :key="item.id"
        role="option"
        :aria-selected="item.id === modelValue"
        class="version-option"
        @click="choose(item.id)"
      >
        <span class="version-number">v{{ item.revision }}</span
        ><span v-if="item.id === item.default_version_id" class="default-tag"
          >默认版本</span
        ><span v-if="item.id === modelValue" class="check" aria-hidden="true"
          >✓</span
        >
      </button>
    </div>
  </div>
</template>
<style scoped>
.version-picker {
  position: relative;
  flex-shrink: 0;
  color: #345448;
  font-size: 12px;
}
.version-trigger {
  display: flex;
  align-items: center;
  gap: 9px;
  min-height: 34px;
  padding: 6px 10px;
  border: 1px solid #dfe7e2;
  border-radius: 8px;
  background: #fff;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.version-trigger:hover,
.version-trigger[aria-expanded="true"] {
  border-color: #9ebfac;
  background: #f8fbf9;
}
.version-prefix {
  color: #87978e;
  font-size: 11px;
}
.default-tag {
  color: #698676;
  background: #edf4ef;
  font-size: 10px;
  line-height: 18px;
  padding: 0 5px;
  border-radius: 4px;
  font-weight: 400;
  white-space: nowrap;
}
svg {
  color: #86998e;
  transition: transform 0.15s;
}
.rotated {
  transform: rotate(180deg);
}
.version-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  width: 200px;
  max-width: calc(100vw - 40px);
  z-index: 30;
  padding: 5px;
  border: 1px solid #e0e8e2;
  border-radius: 10px;
  background: white;
  box-shadow: 0 6px 24px #213e301a;
  max-height: 280px;
  overflow-y: auto;
}
.menu-caption {
  display: flex;
  justify-content: space-between;
  padding: 7px 9px 9px;
  color: #94a198;
  font-size: 10px;
}
.version-option {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px;
  border: none;
  border-radius: 6px;
  color: #50655a;
  background: transparent;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.version-option:hover,
.version-option:focus-visible {
  background: #f3f7f4;
}
.version-option[aria-selected="true"] {
  background: #edf5ef;
  color: #317254;
}
.version-number {
  font-weight: 600;
}
.check {
  margin-left: auto;
  font-size: 13px;
}
button:focus-visible {
  outline: 2px solid #83ad95;
  outline-offset: 2px;
}
</style>

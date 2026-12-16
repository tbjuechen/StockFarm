<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";

export interface PickerOption {
  value: string | number;
  label: string;
  tag?: string;
  hint?: string;
}

const props = withDefaults(
  defineProps<{
    modelValue: string | number;
    options: PickerOption[];
    prefix?: string;
    placeholder?: string;
    caption?: string;
    align?: "left" | "right";
    disabled?: boolean;
  }>(),
  {
    align: "left",
    disabled: false,
  },
);

const emit = defineEmits<{ "update:modelValue": [value: string | number] }>();
const open = ref(false);
const container = ref<HTMLElement>();
const trigger = ref<HTMLButtonElement>();
const menuStyle = ref<Record<string, string>>({});

const selected = computed(() =>
  props.options.find((item) => item.value === props.modelValue),
);

function positionMenu() {
  const rect = trigger.value?.getBoundingClientRect();
  if (!rect) return;
  const gap = 6;
  const maxMenuHeight = 260;
  const spaceBelow = window.innerHeight - rect.bottom - gap;
  const openUp = spaceBelow < 180 && rect.top > spaceBelow;
  const style: Record<string, string> = {
    minWidth: `${Math.max(176, Math.round(rect.width))}px`,
  };
  if (openUp) {
    style.bottom = `${Math.round(window.innerHeight - rect.top + gap)}px`;
    style.maxHeight = `${Math.min(maxMenuHeight, Math.max(120, Math.round(rect.top - gap - 12)))}px`;
  } else {
    style.top = `${Math.round(rect.bottom + gap)}px`;
    style.maxHeight = `${Math.min(maxMenuHeight, Math.max(120, Math.round(spaceBelow - 12)))}px`;
  }
  if (props.align === "right") {
    style.right = `${Math.max(12, Math.round(window.innerWidth - rect.right))}px`;
  } else {
    style.left = `${Math.max(12, Math.round(rect.left))}px`;
  }
  menuStyle.value = style;
}

function dismiss(event: PointerEvent) {
  if (!container.value?.contains(event.target as Node)) open.value = false;
}

function reposition() {
  if (open.value) positionMenu();
}

function toggle() {
  if (props.disabled) return;
  open.value = !open.value;
  if (open.value) positionMenu();
}

function choose(value: string | number) {
  emit("update:modelValue", value);
  open.value = false;
  trigger.value?.focus();
}

function close() {
  open.value = false;
  trigger.value?.focus();
}

function move(event: KeyboardEvent) {
  if (props.disabled) return;
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  if (!open.value) {
    open.value = true;
    positionMenu();
  }
  requestAnimationFrame(() => {
    const items = [
      ...(container.value?.querySelectorAll<HTMLButtonElement>(
        '[role="option"]',
      ) ?? []),
    ];
    const index = items.indexOf(document.activeElement as HTMLButtonElement);
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? items.length - 1
          : (index + (event.key === "ArrowUp" ? -1 : 1) + items.length) %
            items.length;
    items[next]?.focus();
  });
}

onMounted(() => {
  document.addEventListener("pointerdown", dismiss);
  window.addEventListener("resize", reposition);
  window.addEventListener("scroll", reposition, true);
});
onUnmounted(() => {
  document.removeEventListener("pointerdown", dismiss);
  window.removeEventListener("resize", reposition);
  window.removeEventListener("scroll", reposition, true);
});
</script>
<template>
  <div
    ref="container"
    class="option-picker"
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
      type="button"
      class="picker-trigger"
      :aria-label="prefix || caption || '选择'"
      aria-haspopup="listbox"
      :aria-expanded="open"
      :disabled="disabled"
      @click="toggle"
    >
      <span v-if="prefix" class="picker-prefix">{{ prefix }}</span
      ><span
        class="picker-value"
        :class="{ placeholder: !selected && placeholder }"
        >{{ selected?.label ?? placeholder ?? modelValue }}</span
      ><span v-if="selected?.tag" class="option-tag">{{ selected.tag }}</span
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
    <div
      v-if="open"
      class="picker-menu"
      :style="menuStyle"
      role="listbox"
      :aria-label="caption || prefix || '选项'"
    >
      <div v-if="caption" class="menu-caption">
        {{ caption }} <span>{{ options.length }}</span>
      </div>
      <button
        v-for="item in options"
        :key="String(item.value)"
        type="button"
        role="option"
        :aria-selected="item.value === modelValue"
        class="picker-option"
        @click="choose(item.value)"
      >
        <span class="option-label">{{ item.label }}</span
        ><span v-if="item.tag" class="option-tag">{{ item.tag }}</span
        ><span v-if="item.hint" class="option-hint">{{ item.hint }}</span
        ><span
          v-if="item.value === modelValue"
          class="check"
          aria-hidden="true"
          >✓</span
        >
      </button>
    </div>
  </div>
</template>
<style scoped>
.option-picker {
  position: relative;
  flex-shrink: 0;
  color: #345448;
  font-size: 12px;
}
.picker-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 34px;
  padding: 0 10px;
  border: 1px solid #dfe7e2;
  border-radius: 8px;
  background: #fff;
  color: inherit;
  font: inherit;
  cursor: pointer;
  white-space: nowrap;
}
.picker-trigger:hover:not(:disabled),
.picker-trigger[aria-expanded="true"] {
  filter: none;
  border-color: #9ebfac;
  background: #f8fbf9;
}
.picker-trigger:disabled {
  cursor: not-allowed;
  opacity: 0.65;
}
.picker-prefix {
  color: #87978e;
  font-size: 11px;
}
.picker-value {
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}
.picker-value.placeholder {
  color: #7b9086;
  font-weight: 400;
}
.option-tag {
  color: #698676;
  background: #edf4ef;
  font-size: 10px;
  line-height: 18px;
  padding: 0 5px;
  border-radius: 4px;
  font-weight: 400;
  white-space: nowrap;
}
.option-hint {
  margin-left: auto;
  padding-left: 12px;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  color: #82968d;
  font: 11px ui-monospace, monospace;
}
svg {
  color: #86998e;
  transition: transform 0.15s;
}
.rotated {
  transform: rotate(180deg);
}
.picker-menu {
  position: fixed;
  max-width: calc(100vw - 24px);
  z-index: 100;
  padding: 5px;
  border: 1px solid #e0e8e2;
  border-radius: 10px;
  background: #fff;
  box-shadow: 0 8px 28px #213e3026;
  overflow-y: auto;
}
.menu-caption {
  display: flex;
  justify-content: space-between;
  padding: 6px 9px 8px;
  color: #94a198;
  font-size: 10px;
}
.picker-option {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 9px;
  border: none;
  border-radius: 6px;
  color: #50655a;
  background: transparent;
  font: inherit;
  text-align: left;
  cursor: pointer;
  white-space: nowrap;
}
.picker-option:hover,
.picker-option:focus-visible {
  filter: none;
  background: #f3f7f4;
}
.picker-option[aria-selected="true"] {
  background: #edf5ef;
  color: #317254;
}
.option-label {
  font-weight: 500;
  font-variant-numeric: tabular-nums;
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

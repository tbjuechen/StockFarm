<script setup lang="ts">
defineProps<{
  items: { key: string; name: string; kind: string }[];
  unavailable?: string;
}>();
defineEmits<{ select: [key: string] }>();
</script>
<template>
  <div class="references">
    <div class="references-heading">
      <span>被引用</span
      ><span v-if="!unavailable" class="reference-count">{{
        items.length
      }}</span>
      <span class="references-caption">因子与衍生字段</span>
    </div>
    <p v-if="unavailable" class="references-empty">{{ unavailable }}</p>
    <div v-else-if="items.length" class="reference-list">
      <button
        v-for="item in items"
        :key="item.key"
        class="reference-item"
        @click="$emit('select', item.key)"
      >
        <span class="reference-icon" aria-hidden="true">{{
          item.kind === "因子" ? "ƒ" : "F"
        }}</span>
        <span class="reference-identity"
          ><strong>{{ item.name }}</strong
          ><code>{{ item.key }}</code></span
        >
        <span class="reference-kind">{{ item.kind }}</span><span
          class="reference-arrow"
          aria-hidden="true"
          >↗</span
        >
      </button>
    </div>
    <p v-else class="references-empty">暂无引用</p>
  </div>
</template>
<style scoped>
.references {
  border-top: 1px solid #e9eeec;
  padding-top: 16px;
  margin-top: 18px;
}
.references-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #354c48;
}
.reference-count {
  padding: 1px 7px;
  border-radius: 5px;
  background: #edf3f0;
  color: #507168;
  font:
    12px/1.5 ui-monospace,
    monospace;
}
.references-caption {
  margin-left: auto;
  font-size: 11px;
  color: #8a9893;
  font-weight: 400;
}
.references-empty {
  font-size: 12px;
  line-height: 1.6;
  color: #8a9692;
  margin: 10px 0 0;
}
.reference-list {
  display: grid;
  gap: 4px;
  margin-top: 10px;
  max-height: 300px;
  overflow: auto;
}
.reference-item {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  padding: 10px 8px;
  text-align: left;
  cursor: pointer;
  color: #29413b;
  transition:
    background 0.15s,
    border-color 0.15s;
}
.reference-item:hover {
  background: #f4f8f6;
  border-color: #dfebe5;
}
.reference-item:focus-visible {
  outline: 2px solid #80b7a5;
  outline-offset: -2px;
}
.reference-icon {
  display: grid;
  place-items: center;
  flex: 0 0 30px;
  height: 30px;
  border: 1px solid #dfebe5;
  border-radius: 8px;
  background: #f1f7f4;
  color: #497d69;
  font:
    15px Georgia,
    serif;
}
.reference-identity {
  display: grid;
  gap: 3px;
  min-width: 0;
}
.reference-identity strong {
  font-size: 13px;
  font-weight: 500;
  overflow-wrap: anywhere;
}
.reference-identity code {
  font-size: 11px;
  color: #89958f;
  overflow-wrap: anywhere;
}
.reference-kind {
  margin-left: auto;
  flex-shrink: 0;
  font-size: 11px;
  color: #89958f;
}
.reference-arrow {
  color: #8fa59a;
  font-size: 15px;
}
@media (max-width: 450px) {
  .references-caption,
  .reference-kind {
    display: none;
  }
  .reference-arrow {
    margin-left: auto;
  }
}
</style>

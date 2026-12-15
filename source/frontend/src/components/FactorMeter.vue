<script setup lang="ts">
defineProps<{ percent?: number; stage: string; summary?: string }>();
</script>
<template>
  <div class="meter">
    <span>{{ stage }}</span>
    <b v-if="percent != null">{{ percent }}%</b>
  </div>
  <progress :aria-label="stage" :value="percent" max="100" />
  <div v-if="summary" class="meter summary">{{ summary }}</div>
</template>
<style scoped>
b {
  color: #08775f;
  font-variant-numeric: tabular-nums;
}
.summary {
  margin-top: 5px;
}
</style>

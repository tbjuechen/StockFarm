<script setup lang="ts">
import { computed, ref, onUnmounted } from "vue";
import Processes from "./views/Processes.vue";
import Instruments from "./views/Instruments.vue";

const pages = [
  { path: "#/processes", label: "进程管理", view: Processes },
  { path: "#/instruments", label: "证券列表", view: Instruments },
];
const hash = ref(location.hash);
const current = computed(
  () => pages.find((p) => p.path === hash.value) ?? pages[0],
);
function navigate() {
  hash.value = location.hash;
}
window.addEventListener("hashchange", navigate);
onUnmounted(() => window.removeEventListener("hashchange", navigate));
</script>
<template>
  <div class="layout">
    <aside>
      <strong
        ><svg viewBox="0 0 32 32" width="32">
          <rect width="32" height="32" rx="9" fill="#08775f" />
          <path
            d="M8 22V13M16 24V7M24 19v-9"
            stroke="white"
            stroke-width="3.5"
            stroke-linecap="round"
          /></svg
        >StockFarm</strong
      >
      <nav aria-label="功能列表">
        <a
          v-for="page in pages"
          :key="page.path"
          :href="page.path"
          :aria-current="page.path === current.path ? 'page' : undefined"
          >{{ page.label }}</a
        >
      </nav>
    </aside>
    <component :is="current.view" />
  </div>
</template>
<style scoped>
.layout {
  display: grid;
  grid-template-columns: 190px minmax(0, 1fr);
  min-height: 100vh;
}
aside {
  background: white;
  border-right: 1px solid #dfe6e9;
  padding: 24px 14px;
}
strong {
  padding: 0 6px;
}
aside nav {
  display: grid;
  gap: 4px;
  height: auto;
  padding: 0;
  margin-top: 30px;
  border: 0;
}
a {
  display: block;
  padding: 11px 16px;
  color: #405460;
  text-decoration: none;
  border-radius: 7px;
}
a:hover {
  background: #f5f7f8;
}
a[aria-current] {
  background: #e4f5ee;
  color: #08775f;
  font-weight: 600;
}
@media (max-width: 720px) {
  .layout {
    grid-template-columns: 1fr;
    grid-template-rows: auto 1fr;
  }
  aside {
    padding: 12px;
    border: 0;
    border-bottom: 1px solid #dfe6e9;
  }
  aside nav {
    display: flex;
    margin-top: 12px;
  }
  a {
    padding: 6px 12px;
  }
}
</style>

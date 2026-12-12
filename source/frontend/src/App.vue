<script setup lang="ts">
import { computed, ref, onUnmounted } from "vue";
import Processes from "./views/Processes.vue";
import Instruments from "./views/Instruments.vue";
import TradingCalendar from "./views/TradingCalendar.vue";

const pages = [
  {
    path: "#/processes",
    label: "进程管理",
    icon: "M2 12h5l3-8 4 16 3-8h5",
    view: Processes,
  },
  {
    path: "#/instruments",
    label: "证券列表",
    icon: "M4 5h16M4 12h16M4 19h16M9 5v14",
    view: Instruments,
  },
  {
    path: "#/calendar",
    label: "交易日历",
    icon: "M3 5h18v16H3zM3 10h18M8 3v4M16 3v4M7 14h3M14 14h3M7 17h3",
    view: TradingCalendar,
  },
];
const sidebarKey = "stockfarm.sidebar.collapsed";
const collapsed = ref(localStorage.getItem(sidebarKey) === "true");
const toggleLabel = computed(() => (collapsed.value ? "展开侧栏" : "收起侧栏"));
function toggleSidebar() {
  collapsed.value = !collapsed.value;
  localStorage.setItem(sidebarKey, String(collapsed.value));
}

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
  <div class="layout" :class="{ collapsed }">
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
        ><span>StockFarm</span></strong
      >
      <button
        type="button"
        :aria-label="toggleLabel"
        :title="toggleLabel"
        aria-controls="sidebar-links"
        :aria-expanded="!collapsed"
        @click="toggleSidebar"
      >
        <svg viewBox="0 0 20 20" width="16" aria-hidden="true">
          <path d="M12 5l-5 5 5 5" />
        </svg>
      </button>
      <nav id="sidebar-links" aria-label="功能列表">
        <a
          v-for="page in pages"
          :key="page.path"
          :href="page.path"
          :aria-label="page.label"
          :title="collapsed ? page.label : undefined"
          :aria-current="page.path === current.path ? 'page' : undefined"
          ><svg width="18" viewBox="0 0 24 24" aria-hidden="true">
            <path :d="page.icon" /></svg
          ><span>{{ page.label }}</span></a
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
  display: flex;
  align-items: center;
  gap: 10px;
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
aside {
  position: sticky;
  top: 0;
  align-self: start;
  height: 100vh;
  z-index: 1;
}
button {
  position: absolute;
  top: 27px;
  right: -13px;
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  padding: 0;
  background: white;
  color: #536574;
  border: 1px solid #dfe6e9;
  border-radius: 50%;
}
button:hover {
  color: #08775f;
  background: #f0faf7;
}
button svg,
a svg {
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.8;
}
.collapsed button svg {
  transform: rotate(180deg);
}
@media (min-width: 721px) {
  .layout.collapsed {
    grid-template-columns: 68px minmax(0, 1fr);
  }
  .collapsed aside {
    padding-inline: 10px;
  }
  .collapsed span {
    display: none;
  }
  .collapsed a,
  .collapsed strong {
    justify-content: center;
    padding-inline: 0;
  }
}
@media (max-width: 720px) {
  aside {
    height: auto;
    position: relative;
  }
  button {
    top: 15px;
    right: 16px;
  }
  button svg {
    transform: rotate(90deg);
  }
  .collapsed button svg {
    transform: rotate(-90deg);
  }
  .collapsed aside nav {
    display: none;
  }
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
    flex-wrap: wrap;
    margin-top: 12px;
  }
  a {
    padding: 6px 12px;
  }
}
</style>

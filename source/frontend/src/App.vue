<script setup lang="ts">
import { computed, ref, onUnmounted } from "vue";
import MetadataCatalog from "./views/MetadataCatalog.vue";
import DailyBackfill from "./views/DailyBackfill.vue";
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
  {
    path: "#/trading-status",
    label: "交易状态",
    icon: "M3 12h4l3-6 4 12 3-6h4",
    view: MetadataCatalog,
  },
  {
    path: "#/industries",
    label: "行业分类",
    icon: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    view: MetadataCatalog,
  },
  {
    path: "#/sources",
    label: "数据源与同步版本",
    icon: "M4 6a8 3 0 1 0 16 0a8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
    view: MetadataCatalog,
  },
];
const historyPages = [
  {
    path: "#/daily",
    label: "日 K 回补",
    icon: "M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
    view: DailyBackfill,
  },
  {
    path: "#/coverage",
    label: "日 K 覆盖日历",
    icon: pages[2].icon,
    view: TradingCalendar,
  },
];
const historyOpen = ref(true);
const groupOpen = ref(true);
const sidebarKey = "stockfarm.sidebar.collapsed";
const collapsed = ref(localStorage.getItem(sidebarKey) === "true");
const toggleLabel = computed(() => (collapsed.value ? "展开侧栏" : "收起侧栏"));
function toggleSidebar() {
  collapsed.value = !collapsed.value;
  localStorage.setItem(sidebarKey, String(collapsed.value));
}

const hash = ref(location.hash);
const current = computed(
  () =>
    [...pages, ...historyPages].find((p) => p.path === hash.value) ?? pages[0],
);
function navigate() {
  hash.value = location.hash;
  if (historyPages.some((p) => p.path === hash.value)) historyOpen.value = true;
  else if (current.value !== pages[0]) groupOpen.value = true;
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
        class="toggle"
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
          :href="pages[0].path"
          :aria-current="current === pages[0] ? 'page' : undefined"
          aria-label="进程管理"
          title="进程管理"
        >
          <svg width="18" viewBox="0 0 24 24" aria-hidden="true">
            <path :d="pages[0].icon" /></svg
          ><span>进程管理</span>
        </a>
        <button
          class="group"
          aria-label="元数据管理"
          title="元数据管理"
          aria-controls="metadata-links"
          :aria-expanded="groupOpen"
          @click="groupOpen = !groupOpen"
        >
          <svg width="18" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3 6h7l2 2h9v12H3z" />
          </svg>
          <span>元数据管理</span>
          <svg class="arrow" width="14" viewBox="0 0 16 16" aria-hidden="true">
            <path d="m5 3 5 5-5 5" />
          </svg>
        </button>
        <div id="metadata-links" v-show="groupOpen">
          <a
            v-for="page in pages.slice(1)"
            :key="page.path"
            :href="page.path"
            :aria-label="page.label"
            :title="collapsed ? page.label : undefined"
            :aria-current="page === current ? 'page' : undefined"
          >
            <svg width="18" viewBox="0 0 24 24" aria-hidden="true">
              <path :d="page.icon" />
            </svg>
            <span>{{ page.label }}</span></a
          >
        </div>
        <button
          class="group"
          aria-label="历史数据管理"
          title="历史数据管理"
          aria-controls="history-links"
          :aria-expanded="historyOpen"
          @click="historyOpen = !historyOpen"
        >
          <svg width="18" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M3 6h7l2 2h9v12H3z" />
          </svg>
          <span>历史数据管理</span>
          <svg class="arrow" width="14" viewBox="0 0 16 16" aria-hidden="true">
            <path d="m5 3 5 5-5 5" />
          </svg>
        </button>
        <div id="history-links" v-show="historyOpen">
          <a
            v-for="page in historyPages"
            :key="page.path"
            :href="page.path"
            :aria-label="page.label"
            :title="collapsed ? page.label : undefined"
            :aria-current="page === current ? 'page' : undefined"
          >
            <svg width="18" viewBox="0 0 24 24" aria-hidden="true">
              <path :d="page.icon" />
            </svg>
            <span>{{ page.label }}</span></a
          >
        </div>
      </nav>
    </aside>
    <component
      :is="current.view"
      :key="current.path"
      v-bind="
        current.path === '#/coverage'
          ? { coverage: true }
          : current.view === MetadataCatalog
            ? { page: current.path.slice(2), title: current.label }
            : {}
      "
    />
  </div>
</template>
<style scoped>
.layout {
  display: grid;
  grid-template-columns: 210px minmax(0, 1fr);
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
  max-height: calc(100vh - 118px);
  overflow-y: auto;
  border: 0;
}
.group,
a {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 16px;
  color: #405460;
  text-decoration: none;
  border-radius: 7px;
}
.group:hover,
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
.toggle {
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
.toggle:hover {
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
.collapsed .toggle svg {
  transform: rotate(180deg);
}
.group {
  margin: 0;
  height: auto;
  border: 0;
  white-space: nowrap;
}
.arrow {
  margin-left: auto;
}
.group[aria-expanded="true"] .arrow {
  transform: rotate(90deg);
}
:is(#metadata-links, #history-links) {
  display: grid;
  gap: 3px;
  margin-left: 24px;
  border-left: 1px solid #dfe6e9;
  padding-left: 8px;
}
:is(#metadata-links, #history-links) a {
  font-size: 13px;
  padding: 10px 8px;
  gap: 7px;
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
  .collapsed .arrow {
    display: none;
  }
  .collapsed :is(#metadata-links, #history-links) {
    margin: 0;
    padding: 0;
    border: 0;
  }
  .collapsed .group,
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
  .toggle {
    top: 15px;
    right: 16px;
  }
  .toggle svg {
    transform: rotate(90deg);
  }
  .collapsed .toggle svg {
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
  :is(#metadata-links, #history-links) {
    display: flex;
    flex-wrap: wrap;
    margin: 0;
    border: none;
    padding: 0;
    width: 100%;
  }
  .group,
  a {
    padding: 6px 12px;
  }
}
</style>

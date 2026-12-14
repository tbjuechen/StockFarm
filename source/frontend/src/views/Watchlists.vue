<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import { request } from "../api/processes";
type Stock = { name: string; symbol: string };
type Group = {
  id: number;
  name: string;
  code: string | null;
  day: number | null;
  count: number;
  items?: Stock[];
};
const groups = ref<Group[]>([]),
  id = ref(0),
  date = ref(""),
  filter = ref(""),
  name = ref(""),
  query = ref(""),
  results = ref<Stock[]>(),
  busy = ref(false),
  error = ref(""),
  creating = ref(false);
const current = computed(() => groups.value.find((g) => g.id === id.value));
const visible = computed(
  () =>
    current.value?.items?.filter((s) =>
      (s.symbol + s.name)
        .toUpperCase()
        .includes(filter.value.trim().toUpperCase()),
    ) ?? [],
);
async function run(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await action();
  } catch (e) {
    error.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
async function load(key = id.value, day = date.value) {
  groups.value = await request<Group[]>(
    "watchlists?group=" + key + (day ? "&as_of=" + day : ""),
  );
  id.value = key;
  date.value = day;
  results.value = undefined;
  filter.value = "";
  query.value = "";
}
function create() {
  run(async () => {
    const group = await request<{ id: number }>("watchlists", "POST", {
      name: name.value,
    });
    creating.value = false;
    name.value = "";
    await load(group.id, "");
  });
}
function search() {
  run(async () => {
    results.value = await request<Stock[]>(
      "daily/search?q=" + encodeURIComponent(query.value.trim()),
    );
  });
}
function edit(s: Stock, add: boolean) {
  run(async () => {
    await request(
      "watchlists/" + id.value + "/items/" + s.symbol,
      add ? "PUT" : "DELETE",
    );
    await load();
  });
}
function refresh() {
  run(async () => {
    await request("watchlists/" + id.value + "/refresh", "POST");
    await load();
  });
}
onMounted(() => run(() => load()));
</script>
<template>
  <main class="wrap">
    <div class="heading">
      <h1>自选股</h1>
      <button class="primary" @click="creating = !creating">
        {{ creating ? "取消" : "＋ 新建分组" }}
      </button>
    </div>
    <form v-if="creating" @submit.prevent="create">
      <input
        v-model.trim="name"
        placeholder="分组名称"
        required
        maxlength="32"
      /><button class="primary" :disabled="busy || !name">创建</button>
    </form>
    <p v-if="error" role="alert">
      {{ error }} <button @click="run(() => load())">重新加载</button>
    </p>
    <div class="workspace">
      <section class="groups">
        <template v-for="preset in [false, true]" :key="String(preset)">
          <h3>{{ preset ? "指数成分" : "自定义分组" }}</h3>
          <button
            v-for="g in groups.filter((x) => !!x.code === preset)"
            :key="g.id"
            :disabled="busy"
            :aria-pressed="g.id === id"
            @click="run(() => load(g.id))"
          >
            {{ g.name }}<span>{{ g.count }}</span>
          </button>
        </template>
      </section>
      <section v-if="current">
        <header>
          <h2>{{ current.name }}</h2>
          <span>{{ current.count }} 只</span>
          <input
            type="date"
            aria-label="查询截至日期"
            :disabled="busy"
            :value="date"
            @change="
              run(() => load(id, ($event.target as HTMLInputElement).value))
            "
          />
          <button v-if="date" :disabled="busy" @click="run(() => load(id, ''))">
            返回最新
          </button>
          <button v-else-if="current.code" :disabled="busy" @click="refresh">
            更新成分
          </button>
        </header>
        <p>
          {{ current.code ? "中证指数 · " + current.code : "个人股票池" }} ·
          {{
            current.day
              ? "快照 " +
                String(current.day).replace(/(....)(..)(..)/, "$1-$2-$3")
              : "暂无快照"
          }}
        </p>
        <form v-if="!date && !current.code" @submit.prevent="search">
          <input
            type="search"
            placeholder="输入股票代码或简称"
            v-model="query"
            @input="results = undefined"
          />
          <button class="primary" :disabled="busy || !query.trim()">
            搜索添加
          </button>
        </form>
        <div v-if="results" class="results">
          <p v-if="!results.length">未找到匹配证券</p>
          <div class="row" v-for="s in results" :key="s.symbol">
            {{ s.name }} {{ s.symbol
            }}<button
              :disabled="
                busy || current.items?.some((i) => i.symbol === s.symbol)
              "
              @click="edit(s, true)"
            >
              加入分组
            </button>
          </div>
        </div>
        <form v-if="current.count" @submit.prevent>
          <input
            v-model="filter"
            type="search"
            placeholder="筛选组内股票"
          /><span>{{ visible.length }} 只</span>
        </form>
        <p v-if="busy">正在处理…</p>
        <p class="empty" v-else-if="!visible.length">
          {{
            current.count
              ? "组内没有匹配的股票"
              : date && !current.day
                ? "该日期及以前没有快照"
                : current.code
                  ? "更新成分后即可查看股票"
                  : "分组为空，搜索股票后即可加入"
          }}
        </p>
        <div class="list">
          <div class="row" v-for="s in visible" :key="s.symbol">
            <a :href="'#/stock/' + s.symbol"
              >{{ s.name }} <small>{{ s.symbol }}</small></a
            ><a :href="'#/reports/' + s.symbol">财报 ↗</a
            ><button
              v-if="!current.code && !date"
              :disabled="busy"
              @click="edit(s, false)"
            >
              移除
            </button>
          </div>
        </div>
      </section>
    </div>
  </main>
</template>
<style scoped>
main {
  min-width: 0;
}
.workspace {
  display: grid;
  grid-template-columns: 210px minmax(0, 1fr);
  gap: 18px;
  align-items: start;
}
section {
  padding: 20px;
  min-width: 0;
}
h3,
p,
span {
  font-size: 13px;
  color: #687e89;
  font-weight: 400;
}
h2 {
  margin: 0;
  font-size: 19px;
  overflow-wrap: anywhere;
}
.groups {
  padding: 12px;
}
h3 {
  margin: 12px 10px 6px;
}
.groups button,
.row,
header,
form {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.groups button {
  width: 100%;
  justify-content: space-between;
  text-align: left;
  overflow-wrap: anywhere;
  padding: 11px;
  border: 0;
}
.groups button[aria-pressed="true"],
.results {
  background: #edf8f4;
  color: #08775f;
}
button,
input {
  padding: 8px 11px;
  border: 1px solid #dbe5e6;
  border-radius: 7px;
  font: inherit;
  min-width: 0;
}
button:not(.primary) {
  background: white;
  color: #226854;
}
button:not(:disabled):hover {
  background: #e2f3ed;
  color: #075740;
}
header input {
  margin-left: auto;
}
form {
  margin: 14px 0;
}
form input {
  flex: 1;
}
.row {
  padding: 12px 6px;
  border-bottom: 1px solid #edf1f2;
  font-size: 13px;
}
.row > a:first-child,
.results button {
  margin-right: auto;
  font-weight: 600;
  color: #19353e;
  font-size: 14px;
}
.results button {
  margin: 0 0 0 auto;
}
a {
  color: #08775f;
  text-decoration: none;
}
small {
  margin-left: 6px;
}
.list,
.results {
  max-height: 62vh;
  overflow: auto;
}
.empty {
  text-align: center;
  padding: 40px 0;
}
@media (max-width: 800px) {
  .workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .groups {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
  }
  .groups button {
    width: auto;
    font-size: 13px;
    padding: 8px;
  }
  .groups h3 {
    display: none;
  }
  header input {
    margin-left: 0;
  }
  section {
    padding: 12px;
  }
  small {
    display: block;
    margin: 0;
  }
}
</style>

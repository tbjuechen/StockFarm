<script setup lang="ts">
import { computed, shallowRef, watch, ref } from "vue";
import {
  VueFlow,
  Background,
  Controls,
  Handle,
  Position,
  MarkerType,
  type Edge,
  type Node,
} from "@xyflow/vue";
import "@xyflow/vue/dist/style.css";
import "@xyflow/vue/dist/xy-theme.css";
import type { Topology, TopologyNode } from "../api/factors";

const expanded = ref(false);
const props = defineProps<{ graph: Topology }>();
const emit = defineEmits<{
  (event: "select", key: string, version?: string): void;
  (event: "inspect", kind: string, key: string): void;
  (event: "close"): void;
}>();

type GraphNode = Node<{ item: TopologyNode; root: boolean }>;
const layout = computed<GraphNode[]>(() => {
  const outgoing = new Map<string, string[]>();
  props.graph.edges.forEach((edge) =>
    outgoing.set(edge.source, [
      ...(outgoing.get(edge.source) ?? []),
      edge.target,
    ]),
  );
  const rankCache = new Map<string, number>();
  const rank = (id: string, seen = new Set<string>()): number => {
    if (rankCache.has(id)) return rankCache.get(id)!;
    if (seen.has(id)) return 0;
    const next = new Set(seen).add(id);
    const parents = outgoing.get(id) ?? [];
    const value = parents.length
      ? 1 + Math.max(...parents.map((p) => rank(p, next)))
      : 0;
    rankCache.set(id, value);
    return value;
  };
  props.graph.nodes.forEach((node) => rank(node.id));
  const cols = new Map<number, TopologyNode[]>();
  props.graph.nodes.forEach((n) =>
    cols.set(rankCache.get(n.id)!, [
      ...(cols.get(rankCache.get(n.id)!) ?? []),
      n,
    ]),
  );
  const positions = new Map<string, { x: number; y: number }>();
  cols.forEach((col, x) =>
    col.forEach((node, y) =>
      positions.set(node.id, {
        x: (Math.max(...cols.keys()) - x) * 270,
        y:
          (Math.max(...[...cols.values()].map((items) => items.length)) -
            col.length) *
            65 +
          y * 130,
      }),
    ),
  );
  return props.graph.nodes.map((node) => ({
    id: node.id,
    type: "topology",
    position: positions.get(node.id)!,
    data: { item: node, root: node.id === props.graph.root.id },
  }));
});
const nodes = shallowRef<GraphNode[]>([]);
watch(
  layout,
  (value) => {
    nodes.value = value;
  },
  { immediate: true },
);
const edgeLayout = computed<Edge[]>(() =>
  props.graph.edges.map((edge, i) => ({
    id: `${edge.source}-${edge.target}-${i}`,
    source: edge.source,
    target: edge.target,
    type: "smoothstep",
    markerEnd: { type: MarkerType.ArrowClosed },
    animated: false,
    style: { stroke: "#8a9aa3", strokeWidth: 2 },
  })),
);
const edges = shallowRef<Edge[]>([]);
watch(
  edgeLayout,
  (value) => {
    edges.value = value;
  },
  { immediate: true },
);
function nodeClick({ node }: { node: Node }) {
  const item = (node.data as { item: TopologyNode }).item;
  if (item.type === "field") emit("inspect", "field", item.key ?? item.label);
  if (
    item.type === "operator" &&
    item.operator &&
    /^[a-z]/i.test(item.operator)
  )
    emit("inspect", "operator", item.operator);
  if (item.type === "factor" && item.id !== props.graph.root.id && item.key)
    emit("select", item.key, item.version_id);
}
</script>
<template>
  <div class="topology" :class="{ expanded }" @keydown.esc="expanded = false">
    <div class="graph-toolbar">
      <div class="graph-title">
        <span class="graph-symbol" aria-hidden="true">◇</span
        ><strong>依赖拓扑</strong
        ><span class="graph-caption"
          >{{ graph.nodes.length }} 个节点 ·
          {{ graph.edges.length }} 条连线</span
        >
      </div>
      <div class="graph-actions">
        <button
          :aria-label="expanded ? '退出全屏' : '放大画布'"
          @click="expanded = !expanded"
        >
          {{ expanded ? "退出全屏" : "放大" }}
        </button>
        <span class="toolbar-separator" />
        <button aria-label="收起拓扑" @click="$emit('close')">收起</button>
      </div>
    </div>
    <div class="graph-frame">
      <VueFlow
        v-model:nodes="nodes"
        v-model:edges="edges"
        fit-view
        :nodes-connectable="false"
        :edges-reconnectable="false"
        :delete-key-code="null"
        :min-zoom="0.05"
        :max-zoom="2"
        @node-click="nodeClick"
      >
        <template #node-topology="{ data }">
          <div
            class="topology-node"
            :class="[
              'kind-' + data.item.type,
              'status-' + (data.item.status ?? 'neutral'),
              { clickable: data.item.type !== 'constant' && !data.root },
            ]"
          >
            <Handle
              v-if="data.item.type === 'operator' || data.root"
              type="target"
              :position="Position.Left"
            />
            <div class="node-heading">
              <span class="node-icon" aria-hidden="true">{{
                data.item.type === "factor"
                  ? "ƒ"
                  : data.item.type === "operator"
                    ? "ƒx"
                    : data.item.type === "constant"
                      ? "#"
                      : "F"
              }}</span
              ><span class="node-type">{{
                data.root
                  ? "当前因子"
                  : data.item.type === "factor"
                    ? "依赖因子"
                    : data.item.type === "operator"
                      ? "算子"
                      : data.item.type === "constant"
                        ? "常量"
                        : "行情字段"
              }}</span
              ><span v-if="data.item.type === 'factor'" class="health-dot" />
            </div>
            <strong class="node-label">{{ data.item.label }}</strong>
            <div v-if="data.item.type === 'factor'" class="node-meta">
              <span>v{{ data.item.revision ?? "?" }}</span
              ><span class="health">{{
                data.item.status === "normal"
                  ? "正常"
                  : data.item.status === "stale"
                    ? "未补到最新"
                    : "不可用"
              }}</span>
            </div>
            <Handle
              v-if="!data.root"
              type="source"
              :position="Position.Right"
            />
          </div>
        </template>
        <Background color="#dce5df" :gap="20" :size="1" /><Controls
          :show-interactive="false"
        />
      </VueFlow>
    </div>
    <div class="graph-footer">
      <div class="legend">
        <span><i class="normal" />正常</span
        ><span><i class="stale" />未补到最新</span
        ><span><i class="unavailable" />不可用</span>
      </div>
      <span class="graph-hint">拖拽移动 · 滚轮缩放 · 点击查看详情</span>
    </div>
  </div>
</template>
<style scoped>
.topology {
  margin-top: 12px;
  border: 1px solid #dfe7e2;
  border-radius: 12px;
  overflow: hidden;
  background: #fff;
}
.graph-toolbar {
  min-height: 46px;
  box-sizing: border-box;
  padding: 10px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border-bottom: 1px solid #e8ede9;
}
.graph-title,
.graph-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.graph-title strong {
  font-size: 12px;
  font-weight: 600;
  color: #345344;
  white-space: nowrap;
}
.graph-symbol {
  color: #65937c;
  font-size: 18px;
}
.graph-caption {
  color: #8a9a91;
  font-size: 10px;
}
.graph-actions button {
  padding: 3px 5px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: #698175;
  font-size: 11px;
  font-weight: 400;
  cursor: pointer;
  white-space: nowrap;
}
.graph-actions button:hover {
  background: #edf4ef;
  color: #315d46;
}
.toolbar-separator {
  width: 1px;
  height: 12px;
  background: #e2e9e4;
}
.graph-frame {
  height: 360px;
  width: 100%;
  background: #f8faf8;
}
.topology-node {
  width: 168px;
  padding: 11px 13px;
  border: 1px solid #d5e2da;
  border-radius: 9px;
  background: #fff;
  box-sizing: border-box;
  color: #30483b;
  box-shadow: 0 2px 6px #234a3510;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.node-heading {
  display: flex;
  align-items: center;
  gap: 7px;
}
.node-icon {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 5px;
  background: #edf5ef;
  color: #588369;
  font:
    12px Georgia,
    serif;
}
.node-type {
  font-size: 10px;
  font-weight: 400;
  color: #8b9a91;
}
.node-label {
  font-size: 13px;
  font-weight: 600;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
.node-meta {
  display: flex;
  justify-content: space-between;
  font-size: 10px;
  color: #8b9a91;
}
.kind-operator .node-icon {
  background: #edf1f8;
  color: #7185a8;
}
.kind-operator {
  border-color: #d9e0eb;
}
.kind-constant .node-icon {
  background: #f2f3f2;
  color: #939b95;
}
.kind-constant {
  border-color: #e0e5e1;
}
.kind-factor {
  border-color: #a3c8b1;
  background: #f7fcf8;
}
.status-stale {
  border-color: #e6cb86;
  background: #fffdf6;
}
.status-unavailable {
  border-color: #e5b1ac;
  background: #fff9f8;
}
.health-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  margin-left: auto;
  background: #5caa79;
}
.status-stale .health-dot {
  background: #d4a33d;
}
.status-unavailable .health-dot {
  background: #d36b61;
}
.health {
  color: #609172;
}
.status-stale .health {
  color: #b08932;
}
.status-unavailable .health {
  color: #c36b64;
}
.clickable {
  cursor: pointer;
}
.clickable:hover {
  border-color: #8ab59c;
  box-shadow: 0 3px 12px #234a3520;
}
.graph-footer {
  padding: 10px 14px;
  border-top: 1px solid #e8ede9;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.legend {
  display: flex;
  gap: 12px;
}
.legend span {
  display: flex;
  align-items: center;
  gap: 5px;
  color: #84958a;
  font-size: 10px;
}
.legend i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
}
.normal {
  background: #5caa79;
}
.stale {
  background: #d4a33d;
}
.unavailable {
  background: #d36b61;
}
.graph-hint {
  font-size: 10px;
  color: #9aa69f;
}
.expanded {
  position: fixed;
  inset: 24px;
  z-index: 1000;
  margin: 0;
  display: flex;
  flex-direction: column;
  box-shadow: 0 16px 80px #183b3529;
}
.expanded .graph-frame {
  flex: 1;
  height: auto;
  min-height: 0;
}
:deep(.vue-flow__node-topology) {
  border: 0;
  padding: 0;
  background: transparent;
  width: auto;
  box-shadow: none;
  border-radius: 9px;
}
:deep(.vue-flow__handle) {
  width: 4px;
  height: 4px;
  min-width: 4px;
  min-height: 4px;
  background: #c1d1c6;
  border: 2px solid #fff;
}
:deep(.vue-flow__controls) {
  display: flex;
  border: 1px solid #dfe8e1;
  border-radius: 7px;
  box-shadow: 0 2px 6px #234a350a;
  overflow: hidden;
}
:deep(.vue-flow__controls-button) {
  width: 28px;
  height: 28px;
  background: #fff;
  color: #6d8a78;
  border: 0;
  border-right: 1px solid #edf1ed;
  padding: 7px;
  box-sizing: border-box;
}
:deep(.vue-flow__controls-button:hover) {
  background: #edf5ef;
}
:deep(.vue-flow__controls-button svg) {
  max-width: 12px;
  max-height: 12px;
}
:deep(.vue-flow__attribution) {
  font-size: 8px;
  opacity: 0.55;
  background: transparent;
}
@media (max-width: 600px) {
  .graph-caption,
  .graph-hint {
    display: none;
  }
  .graph-frame {
    height: 320px;
  }
  .expanded {
    inset: 8px;
  }
}
</style>

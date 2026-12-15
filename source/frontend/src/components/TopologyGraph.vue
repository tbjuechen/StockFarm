<script setup lang="ts">
import type { Topology } from "../api/factors";
defineProps<{ graph: Topology }>();
const emit = defineEmits<{ (e: "select", key: string, version?: string): void }>();
const width = 760, row = 92;
</script>
<template>
  <svg class="topology" :viewBox="`0 0 ${width} ${Math.max(180, graph.nodes.length * row)}`" role="img">
    <g v-for="(node, i) in graph.nodes" :key="node.id" :transform="`translate(${node.type === 'factor' ? 560 : node.type === 'operator' ? 320 : 70},${80 + i * row})`">
      <line v-if="i" x1="-250" y1="0" x2="-20" y2="0" class="edge" />
      <rect :class="['node', node.type, node.status]" x="-70" y="-24" width="140" height="48" rx="8" />
      <text text-anchor="middle" dominant-baseline="middle">{{ node.label }}</text>
      <a v-if="node.type === 'factor' && node.key !== graph.root.key" @click.prevent="emit('select', node.key!, node.version_id)"><text y="40" text-anchor="middle" class="link">查看拓扑</text></a>
    </g>
  </svg>
</template>
<style scoped>
.topology { width:100%; min-height:260px; background:#fafafa; border:1px solid #ddd; }
.node { stroke-width:2; fill:#fff; } .factor { stroke:#7c3aed; } .normal { fill:#dcfce7; } .stale { fill:#fef3c7; } .unavailable { fill:#fee2e2; } .operator { stroke:#2563eb; } .field { stroke:#059669; }
.edge { stroke:#aaa; stroke-width:2; } text { font-size:13px; fill:#222; } .link { fill:#2563eb; cursor:pointer; font-size:11px; }
</style>

import type { Topology } from "./factors";

export const NODE_WIDTH = 168;
export const NODE_HEIGHT = 74;
export const FACTOR_HEIGHT = 96;
export const COL_GAP = 108;
export const COL_STEP = NODE_WIDTH + COL_GAP;
const REAL_SLOT = 110;
const DUMMY_SLOT = 34;
const ROW_GAP = 18;

function nodeHeightOf(type: string): number {
  return type === "factor" ? FACTOR_HEIGHT : NODE_HEIGHT;
}

export interface Point {
  x: number;
  y: number;
}

export interface RoutedEdgePlan {
  id: string;
  source: string;
  target: string;
  waypoints: Point[];
  corridorOffset: number;
  parallelOffset: number;
  sourceCol: number;
  targetCol: number;
}

export interface TopologyLayoutPlan {
  positions: Map<string, Point>;
  edges: RoutedEdgePlan[];
}

interface LayerItem {
  id: string;
  col: number;
  dummy: boolean;
  edgeIndex?: number;
  order: number;
}

export function buildTopologyLayout(graph: Topology): TopologyLayoutPlan {
  const outgoing = new Map<string, string[]>();
  graph.edges.forEach((edge) => {
    const list = outgoing.get(edge.source);
    if (list) list.push(edge.target);
    else outgoing.set(edge.source, [edge.target]);
  });

  // Reverse longest-path rank from root (0) to leaves (maxRank).
  const rankCache = new Map<string, number>();
  const computeRank = (id: string, seen = new Set<string>()): number => {
    if (rankCache.has(id)) return rankCache.get(id)!;
    if (seen.has(id)) return 0;
    const next = new Set(seen).add(id);
    const parents = outgoing.get(id) ?? [];
    const value = parents.length
      ? 1 + Math.max(...parents.map((p) => computeRank(p, next)))
      : 0;
    rankCache.set(id, value);
    return value;
  };
  graph.nodes.forEach((node) => computeRank(node.id));
  const maxRank = Math.max(0, ...rankCache.values());

  const colOf = new Map<string, number>();
  graph.nodes.forEach((node) => {
    colOf.set(node.id, maxRank - (rankCache.get(node.id) ?? 0));
  });

  // Build layered columns including virtual dummy waypoints for skip-column edges.
  const columns = new Map<number, LayerItem[]>();
  const ensureCol = (c: number) => {
    let list = columns.get(c);
    if (!list) {
      list = [];
      columns.set(c, list);
    }
    return list;
  };
  graph.nodes.forEach((node, idx) => {
    const c = colOf.get(node.id) ?? 0;
    ensureCol(c).push({ id: node.id, col: c, dummy: false, order: idx });
  });

  // Build adjacency for barycenter ordering across adjacent columns.
  const prevAdj = new Map<string, string[]>();
  const nextAdj = new Map<string, string[]>();
  const link = (a: string, b: string) => {
    const na = nextAdj.get(a);
    if (na) na.push(b);
    else nextAdj.set(a, [b]);
    const pb = prevAdj.get(b);
    if (pb) pb.push(a);
    else prevAdj.set(b, [a]);
  };

  // Group duplicate parallel edges so they get separate offsets instead of overlapping.
  const pairGroups = new Map<string, number[]>();
  graph.edges.forEach((edge, i) => {
    const key = `${edge.source}->${edge.target}`;
    const list = pairGroups.get(key);
    if (list) list.push(i);
    else pairGroups.set(key, [i]);
  });

  const edgeDummies = new Map<number, string[]>();
  let dummyOrder = graph.nodes.length;
  graph.edges.forEach((edge, idx) => {
    const c0 = colOf.get(edge.source) ?? 0;
    const c1 = colOf.get(edge.target) ?? 0;
    if (c1 - c0 > 1) {
      let prevId = edge.source;
      const chain: string[] = [];
      for (let c = c0 + 1; c < c1; c++) {
        const dId = `__dummy_${idx}_${c}`;
        ensureCol(c).push({
          id: dId,
          col: c,
          dummy: true,
          edgeIndex: idx,
          order: dummyOrder++,
        });
        link(prevId, dId);
        chain.push(dId);
        prevId = dId;
      }
      link(prevId, edge.target);
      edgeDummies.set(idx, chain);
    } else if (c1 > c0) {
      link(edge.source, edge.target);
    }
  });

  // Sugiyama barycenter crossing minimization (4 right-to-left + left-to-right sweeps).
  const rowIndex = new Map<string, number>();
  const refreshIndices = () => {
    columns.forEach((items) => {
      items.forEach((item, idx) => rowIndex.set(item.id, idx));
    });
  };
  const sortCol = (c: number, neighborMap: Map<string, string[]>) => {
    const items = columns.get(c);
    if (!items || items.length <= 1) return;
    const scores = new Map<string, number>();
    items.forEach((item, idx) => {
      const neighbors = neighborMap.get(item.id);
      if (!neighbors || !neighbors.length) {
        scores.set(item.id, idx);
      } else {
        const avg =
          neighbors.reduce((sum, nId) => sum + (rowIndex.get(nId) ?? idx), 0) /
          neighbors.length;
        scores.set(item.id, avg);
      }
    });
    items.sort((a, b) => {
      const diff = (scores.get(a.id) ?? 0) - (scores.get(b.id) ?? 0);
      if (Math.abs(diff) > 1e-6) return diff;
      const curDiff = (rowIndex.get(a.id) ?? a.order) - (rowIndex.get(b.id) ?? b.order);
      if (curDiff !== 0) return curDiff;
      return a.order - b.order;
    });
    items.forEach((item, idx) => rowIndex.set(item.id, idx));
  };

  refreshIndices();
  for (let pass = 0; pass < 4; pass++) {
    for (let c = maxRank - 1; c >= 0; c--) sortCol(c, nextAdj);
    for (let c = 1; c <= maxRank; c++) sortCol(c, prevAdj);
  }
  // Finish with a right-to-left sweep toward the converging root so upper/lower branches never invert.
  for (let c = maxRank - 1; c >= 0; c--) sortCol(c, nextAdj);

  const nodeById = new Map(graph.nodes.map((n) => [n.id, n]));
  const itemHeight = (item: LayerItem) =>
    item.dummy ? DUMMY_SLOT : Math.max(REAL_SLOT, nodeHeightOf(nodeById.get(item.id)?.type ?? "operator") + 18);

  // Stack items vertically per column, centered around y = 0.
  const centerY = new Map<string, number>();
  columns.forEach((items) => {
    let total = 0;
    items.forEach((item, i) => {
      if (i > 0) total += ROW_GAP;
      total += itemHeight(item);
    });
    let cursor = -total / 2;
    items.forEach((item) => {
      const h = itemHeight(item);
      centerY.set(item.id, cursor + h / 2);
      cursor += h + ROW_GAP;
    });
  });

  // Gentle vertical alignment pass: pull items toward connected neighbors' average Y without overlapping siblings.
  const relaxColumn = (c: number, neighborMap: Map<string, string[]>) => {
    const items = columns.get(c);
    if (!items || !items.length) return;
    const desired = items.map((item) => {
      const neighbors = neighborMap.get(item.id);
      if (!neighbors || !neighbors.length) return centerY.get(item.id) ?? 0;
      return (
        neighbors.reduce((sum, nId) => sum + (centerY.get(nId) ?? 0), 0) /
        neighbors.length
      );
    });
    // Forward pass: enforce minimum spacing from top to bottom.
    const ys = [...desired];
    for (let i = 1; i < items.length; i++) {
      const minGap = (itemHeight(items[i - 1]) + itemHeight(items[i])) / 2 + ROW_GAP;
      if (ys[i] < ys[i - 1] + minGap) ys[i] = ys[i - 1] + minGap;
    }
    // Backward pass: recenter shift while keeping strict spacing.
    const shift =
      desired.reduce((acc, d, i) => acc + (d - ys[i]), 0) / items.length;
    for (let i = 0; i < items.length; i++) ys[i] += shift;
    for (let i = items.length - 2; i >= 0; i--) {
      const minGap = (itemHeight(items[i]) + itemHeight(items[i + 1])) / 2 + ROW_GAP;
      if (ys[i] > ys[i + 1] - minGap) ys[i] = ys[i + 1] - minGap;
    }
    items.forEach((item, i) => centerY.set(item.id, ys[i]));
  };
  for (let pass = 0; pass < 3; pass++) {
    for (let c = maxRank - 1; c >= 0; c--) relaxColumn(c, nextAdj);
    for (let c = 1; c <= maxRank; c++) relaxColumn(c, prevAdj);
  }

  // Shift all Y coordinates so top-most element starts cleanly near y = 20.
  let minY = Infinity;
  columns.forEach((items) => {
    items.forEach((item) => {
      const cy = centerY.get(item.id) ?? 0;
      const half = (item.dummy ? DUMMY_SLOT : nodeHeightOf(nodeById.get(item.id)?.type ?? "operator")) / 2;
      if (cy - half < minY) minY = cy - half;
    });
  });
  const shiftY = Number.isFinite(minY) ? 20 - minY : 20;
  centerY.forEach((cy, id) => centerY.set(id, cy + shiftY));

  // Flatten multi-column dummy chains when a single horizontal rail stays clear of all real nodes.
  const realBoxesByCol = new Map<number, Array<[number, number]>>();
  columns.forEach((items, c) => {
    const boxes: Array<[number, number]> = [];
    items.forEach((item) => {
      if (!item.dummy) {
        const cy = centerY.get(item.id) ?? 0;
        const h = nodeHeightOf(nodeById.get(item.id)?.type ?? "operator");
        boxes.push([cy - h / 2 - 14, cy + h / 2 + 14]);
      }
    });
    realBoxesByCol.set(c, boxes);
  });

  edgeDummies.forEach((chain) => {
    if (chain.length < 2) return;
    const ys = chain.map((id) => centerY.get(id) ?? 0);
    const candidates = [Math.min(...ys), Math.max(...ys), ys.reduce((a, b) => a + b, 0) / ys.length];
    const isClear = (y: number) =>
      chain.every((id) => {
        const c = Number(id.slice(id.lastIndexOf("_") + 1));
        const boxes = realBoxesByCol.get(c) ?? [];
        return boxes.every(([top, bottom]) => y < top || y > bottom);
      });
    const flatY = candidates.find(isClear);
    if (flatY !== undefined) {
      chain.forEach((id) => centerY.set(id, flatY));
    }
  });

  const positions = new Map<string, Point>();
  graph.nodes.forEach((node) => {
    const c = colOf.get(node.id) ?? 0;
    const cy = centerY.get(node.id) ?? 0;
    const h = nodeHeightOf(node.type);
    positions.set(node.id, {
      x: c * COL_STEP,
      y: Math.round(cy - h / 2),
    });
  });

  // Assign distinct horizontal corridor offsets for adjacent-column edges sharing the same gap.
  const gapSegments = new Map<number, number[]>();
  graph.edges.forEach((edge, i) => {
    const c0 = colOf.get(edge.source) ?? 0;
    const c1 = colOf.get(edge.target) ?? 0;
    if (c1 === c0 + 1) {
      const sy = centerY.get(edge.source) ?? 0;
      const ty = centerY.get(edge.target) ?? 0;
      if (Math.abs(sy - ty) > 2) {
        const list = gapSegments.get(c0);
        if (list) list.push(i);
        else gapSegments.set(c0, [i]);
      }
    }
  });
  const corridorOffsets = new Map<number, number>();
  gapSegments.forEach((edgeIndices) => {
    if (edgeIndices.length <= 1) return;
    edgeIndices.sort((a, b) => {
      const ea = graph.edges[a];
      const eb = graph.edges[b];
      const sa = centerY.get(ea.source) ?? 0;
      const sb = centerY.get(eb.source) ?? 0;
      if (Math.abs(sa - sb) > 1) return sa - sb;
      return (centerY.get(ea.target) ?? 0) - (centerY.get(eb.target) ?? 0);
    });
    const step = Math.min(14, 52 / Math.max(1, edgeIndices.length - 1));
    const start = -((edgeIndices.length - 1) * step) / 2;
    edgeIndices.forEach((edgeIdx, k) => {
      corridorOffsets.set(edgeIdx, Math.round(start + k * step));
    });
  });

  const edges: RoutedEdgePlan[] = graph.edges.map((edge, i) => {
    const c0 = colOf.get(edge.source) ?? 0;
    const c1 = colOf.get(edge.target) ?? 0;
    const dummies = edgeDummies.get(i) ?? [];
    const waypoints: Point[] = dummies.map((dId) => {
      const c = Number(dId.slice(dId.lastIndexOf("_") + 1));
      return {
        x: Math.round(c * COL_STEP + NODE_WIDTH / 2),
        y: Math.round(centerY.get(dId) ?? 0),
      };
    });
    const pairKey = `${edge.source}->${edge.target}`;
    const group = pairGroups.get(pairKey) ?? [i];
    const pIdx = group.indexOf(i);
    const parallelOffset =
      group.length > 1 ? Math.round((pIdx - (group.length - 1) / 2) * 14) : 0;

    return {
      id: `${edge.source}-${edge.target}-${i}`,
      source: edge.source,
      target: edge.target,
      waypoints,
      corridorOffset: corridorOffsets.get(i) ?? 0,
      parallelOffset,
      sourceCol: c0,
      targetCol: c1,
    };
  });

  return { positions, edges };
}

/**
 * Build a crisp rounded orthogonal SVG path from (sx, sy) to (tx, ty)
 * honoring intermediate waypoints, corridor X offset, and parallel edge offset.
 */
export function buildRoutedEdgePath(
  sx: number,
  sy: number,
  tx: number,
  ty: number,
  plan?: Pick<RoutedEdgePlan, "waypoints" | "corridorOffset" | "parallelOffset">,
): string {
  const waypoints = plan?.waypoints ?? [];
  const corridorOffset = plan?.corridorOffset ?? 0;
  const parallelOffset = plan?.parallelOffset ?? 0;
  const pts: Point[] = [{ x: sx, y: sy }];

  if (waypoints.length > 0 && tx > sx + 40) {
    // Route cleanly through dedicated intermediate dummy lanes.
    const first = waypoints[0];
    const last = waypoints[waypoints.length - 1];
    const leadX = Math.max(
      sx + 18,
      Math.min(
        first.x - NODE_WIDTH / 2 - 18,
        (sx + first.x - NODE_WIDTH / 2) / 2 + corridorOffset,
      ),
    );
    const exitX = Math.min(
      tx - 18,
      Math.max(
        last.x + NODE_WIDTH / 2 + 18,
        (last.x + NODE_WIDTH / 2 + tx) / 2 + corridorOffset,
      ),
    );

    pts.push({ x: leadX, y: sy });
    pts.push({ x: leadX, y: first.y + parallelOffset });
    for (let i = 1; i < waypoints.length; i++) {
      const prev = waypoints[i - 1];
      const cur = waypoints[i];
      if (Math.abs(cur.y - prev.y) > 1) {
        const midX = (prev.x + cur.x) / 2;
        pts.push({ x: midX, y: prev.y + parallelOffset });
        pts.push({ x: midX, y: cur.y + parallelOffset });
      }
    }
    pts.push({ x: exitX, y: last.y + parallelOffset });
    pts.push({ x: exitX, y: ty });
  } else if (parallelOffset !== 0 && tx > sx + 40) {
    // Separate duplicate parallel edges (e.g. close / close) while anchoring at both handles.
    const leadX = sx + 20;
    const exitX = tx - 20;
    const midY = (sy + ty) / 2 + parallelOffset;
    pts.push({ x: leadX, y: sy });
    pts.push({ x: leadX, y: midY });
    pts.push({ x: exitX, y: midY });
    pts.push({ x: exitX, y: ty });
  } else if (Math.abs(ty - sy) > 1) {
    const rawMid = (sx + tx) / 2 + corridorOffset;
    const midX =
      tx > sx + 32 ? Math.max(sx + 16, Math.min(tx - 16, rawMid)) : rawMid;
    pts.push({ x: midX, y: sy });
    pts.push({ x: midX, y: ty });
  }
  pts.push({ x: tx, y: ty });

  return polylineToRoundedPath(simplifyOrthogonal(pts), 10);
}

function simplifyOrthogonal(points: Point[]): Point[] {
  const dedup: Point[] = [];
  for (const p of points) {
    const prev = dedup[dedup.length - 1];
    if (!prev || Math.abs(prev.x - p.x) > 0.5 || Math.abs(prev.y - p.y) > 0.5) {
      dedup.push(p);
    }
  }
  const clean: Point[] = [];
  for (const p of dedup) {
    if (clean.length >= 2) {
      const a = clean[clean.length - 2];
      const b = clean[clean.length - 1];
      const sameX = Math.abs(a.x - b.x) < 0.5 && Math.abs(b.x - p.x) < 0.5;
      const sameY = Math.abs(a.y - b.y) < 0.5 && Math.abs(b.y - p.y) < 0.5;
      if (sameX || sameY) {
        clean[clean.length - 1] = p;
        continue;
      }
    }
    clean.push(p);
  }
  return clean;
}

function polylineToRoundedPath(pts: Point[], radius: number): string {
  if (!pts.length) return "";
  if (pts.length === 1) return `M ${pts[0].x} ${pts[0].y}`;
  if (pts.length === 2) {
    return `M ${pts[0].x} ${pts[0].y} L ${pts[1].x} ${pts[1].y}`;
  }
  const parts = [`M ${pts[0].x} ${pts[0].y}`];
  for (let i = 1; i < pts.length - 1; i++) {
    const prev = pts[i - 1];
    const cur = pts[i];
    const next = pts[i + 1];
    const dx1 = cur.x - prev.x;
    const dy1 = cur.y - prev.y;
    const dx2 = next.x - cur.x;
    const dy2 = next.y - cur.y;
    const len1 = Math.hypot(dx1, dy1);
    const len2 = Math.hypot(dx2, dy2);
    const r = Math.min(radius, len1 / 2, len2 / 2);
    if (r < 0.5) {
      parts.push(`L ${cur.x} ${cur.y}`);
      continue;
    }
    const p1x = cur.x - (dx1 / len1) * r;
    const p1y = cur.y - (dy1 / len1) * r;
    const p2x = cur.x + (dx2 / len2) * r;
    const p2y = cur.y + (dy2 / len2) * r;
    parts.push(`L ${p1x.toFixed(1)} ${p1y.toFixed(1)} Q ${cur.x.toFixed(1)} ${cur.y.toFixed(1)} ${p2x.toFixed(1)} ${p2y.toFixed(1)}`);
  }
  const last = pts[pts.length - 1];
  parts.push(`L ${last.x} ${last.y}`);
  return parts.join(" ");
}

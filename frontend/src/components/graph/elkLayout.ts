import type { ELK, ElkExtendedEdge, ElkNode, ElkPoint } from "elkjs/lib/elk.bundled.js";

export type { ElkPoint } from "elkjs/lib/elk.bundled.js";

/**
 * Layout engine for the architecture map.
 *
 * Layouts are computed with ELK (Eclipse Layout Kernel), the layered layout
 * used by many diagram tools. It keeps edges flowing in one direction, routes
 * them around nodes, and minimises crossings, which is what makes a large
 * architecture picture readable at a glance.
 */

export interface LayoutNodeSpec {
  id: string;
  width: number;
  height: number;
}

export interface LayoutEdgeSpec {
  id: string;
  source: string;
  target: string;
}

export interface PlacedNode {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface GraphLayout {
  nodes: Map<string, PlacedNode>;
  edgePoints: Map<string, ElkPoint[]>;
  width: number;
  height: number;
}

export type LayoutDirection = "RIGHT" | "DOWN";

let elkInstance: ELK | null = null;

async function getElk(): Promise<ELK> {
  if (!elkInstance) {
    const mod = await import("elkjs/lib/elk.bundled.js");
    elkInstance = new mod.default();
  }
  return elkInstance;
}

export async function layoutWithElk(
  nodes: LayoutNodeSpec[],
  edges: LayoutEdgeSpec[],
  direction: LayoutDirection = "RIGHT",
  padding = 32,
): Promise<GraphLayout> {
  const empty: GraphLayout = { nodes: new Map(), edgePoints: new Map(), width: 0, height: 0 };
  if (nodes.length === 0) return empty;

  const nodeIds = new Set(nodes.map((n) => n.id));
  const usableEdges = edges.filter(
    (e) => e.source !== e.target && nodeIds.has(e.source) && nodeIds.has(e.target),
  );

  const graph: ElkNode = {
    id: "__root__",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": direction,
      "elk.edgeRouting": "ORTHOGONAL",
      "elk.hierarchyHandling": "INCLUDE_CHILDREN",
      "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
      "elk.layered.crossingMinimization.strategy": "LAYER_SWEEP",
      "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
      "elk.layered.spacing.nodeNodeBetweenLayers": direction === "RIGHT" ? "104" : "58",
      "elk.spacing.nodeNode": "26",
      "elk.spacing.edgeNode": "26",
      "elk.spacing.edgeEdge": "14",
      "elk.padding": `[top=${padding},left=${padding},bottom=${padding},right=${padding}]`,
    },
    children: nodes.map((n) => ({ id: n.id, width: n.width, height: n.height })),
    edges: usableEdges.map((e) => ({
      id: e.id,
      sources: [e.source],
      targets: [e.target],
    })),
  };

  const result = await (await getElk()).layout(graph);

  const placed = new Map<string, PlacedNode>();
  for (const child of result.children ?? []) {
    placed.set(child.id, {
      x: child.x ?? 0,
      y: child.y ?? 0,
      width: child.width ?? 0,
      height: child.height ?? 0,
    });
  }

  const edgePoints = new Map<string, ElkPoint[]>();
  for (const edge of (result.edges ?? []) as ElkExtendedEdge[]) {
    const points: ElkPoint[] = [];
    for (const section of edge.sections ?? []) {
      points.push(section.startPoint, ...(section.bendPoints ?? []), section.endPoint);
    }
    if (points.length >= 2) {
      edgePoints.set(String(edge.id), dedupePoints(points));
    }
  }

  return {
    nodes: placed,
    edgePoints,
    width: result.width ?? 0,
    height: result.height ?? 0,
  };
}

export function offsetPoints(points: ElkPoint[], dx: number, dy: number): ElkPoint[] {
  return points.map((p) => ({ x: p.x + dx, y: p.y + dy }));
}

function dedupePoints(points: ElkPoint[]): ElkPoint[] {
  return points.filter(
    (p, i) => i === 0 || Math.abs(p.x - points[i - 1].x) > 0.5 || Math.abs(p.y - points[i - 1].y) > 0.5,
  );
}

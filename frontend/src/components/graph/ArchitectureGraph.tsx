"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactFlow, {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeChange,
  type EdgeChange,
  type OnSelectionChangeParams,
  applyNodeChanges,
  applyEdgeChanges,
  MarkerType,
} from "reactflow";
import "reactflow/dist/style.css";

import { api } from "@/lib/api";
import type { ArchGraphData, ArchGraphEdge, ArchGraphNode, CommitImpactGraph, GraphLevel } from "@/lib/graphTypes";
import { NODE_TYPE_META, EDGE_TYPE_META, isCommitImpactGraph } from "@/lib/graphTypes";
import {
  GraphNodeComponent,
  moduleAccent,
  type GraphNodeData,
} from "./GraphNodeComponent";
import { GraphEdgeComponent } from "./GraphEdgeComponent";
import { GraphHubComponent, type GraphHubData } from "./GraphHubComponent";
import { GraphClusterComponent, type GraphClusterData } from "./GraphClusterComponent";
import { NodeDetailsPanel } from "./NodeDetailsPanel";
import { GraphSearch } from "./GraphSearch";
import { GraphLegend } from "./GraphLegend";
import {
  layoutWithElk,
  offsetPoints,
  type ElkPoint,
  type PlacedNode,
} from "./elkLayout";
import {
  Loader2,
  AlertTriangle,
  Layers,
  FileCode,
  Braces,
  GitCommitHorizontal,
  RefreshCw,
  Maximize2,
  ShieldAlert,
  Info,
  Sparkles,
  MousePointerClick,
  ArrowRight,
} from "lucide-react";
import { cn, shortSha } from "@/lib/utils";

// ── React Flow node/edge type maps ─────────────────────────

const NODE_TYPES = {
  custom: GraphNodeComponent,
  hub: GraphHubComponent,
  cluster: GraphClusterComponent,
};
const EDGE_TYPES = { custom: GraphEdgeComponent };

// ── Sizing ─────────────────────────────────────────────────

const MAP_NODE_W = 186;
const MAP_NODE_H = 84;
const HUB_W = 236;
const HUB_H = 148;
const NODE_W = 176;
const DENSE_NODE_W = 168;
const NODE_H = 64;
const CLUSTER_PAD = 16;
const CLUSTER_HEADER = 38;
const CLUSTER_PAD_BOTTOM = 10;
const CLUSTER_GAP = 44;
const MAX_ROW_WIDTH = 1460;

const FILE_PER_AREA = 5;
const FILE_AREA_LIMIT = 8;
const SYMBOL_PER_AREA = 6;
const SYMBOL_AREA_LIMIT = 8;

interface BuiltGraph {
  nodes: Node[];
  edges: Edge[];
  shownSymbols: number;
}

interface InnerLayout {
  positions: Map<string, PlacedNode>;
  points: Map<string, ElkPoint[]>;
  width: number;
  height: number;
}

function degree(node: ArchGraphNode): number {
  return (node.incoming_count ?? 0) + (node.outgoing_count ?? 0);
}

function shortPath(path: string | null): string {
  if (!path) return "";
  const parts = path.split("/");
  return parts.length > 1 ? parts.slice(0, -1).join("/") : path;
}

function shortModule(module: string | null): string {
  if (!module) return "Project root";
  return module.split("/").filter(Boolean).pop() ?? module;
}

function makeEdge(edge: ArchGraphEdge, points: ElkPoint[] | null): Edge {
  const color = EDGE_TYPE_META[edge.relation_type]?.color ?? "#5eead4";
  return {
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: "custom",
    data: {
      relation_type: edge.relation_type,
      evidence_class: edge.evidence_class,
      line_number: edge.line_number,
      source_file: edge.source_file,
      target_file: edge.target_file,
      source_symbol: edge.source_symbol,
      target_symbol: edge.target_symbol,
      evidence: edge.evidence,
      relationship_count: edge.relationship_count,
      impact_kind: edge.impact_kind,
      dependency_hop: edge.dependency_hop,
      points,
      dimmed: false,
      highlighted: edge.impact_kind === "changed",
    },
    markerEnd: {
      type: MarkerType.ArrowClosed,
      width: 9,
      height: 9,
      color: `${color}aa`,
    },
  };
}

// ── Module view: the project flows into its areas ──────────
//
// ELK places the project card first, then the areas it contains, and routes
// the links between areas around the cards instead of through them.

function visibleModuleNodes(
  data: ArchGraphData,
  showDeadCode: boolean,
  impactMode: boolean,
): ArchGraphNode[] {
  return data.nodes.filter((n) => showDeadCode || impactMode || !n.is_possibly_dead);
}

async function buildModuleLayout(
  data: ArchGraphData,
  repoName: string,
  showDeadCode: boolean,
  impactMode: boolean,
): Promise<BuiltGraph> {
  const modules = visibleModuleNodes(data, showDeadCode, impactMode);
  if (modules.length === 0) return { nodes: [], edges: [], shownSymbols: 0 };
  const moduleIds = new Set(modules.map((m) => m.id));

  const realEdges = data.edges.filter(
    (edge) => moduleIds.has(edge.source) && moduleIds.has(edge.target),
  );
  const spokes = modules.map((mod) => ({
    id: `hub-${mod.id}`,
    source: "__project__",
    target: mod.id,
  }));

  const layout = await layoutWithElk(
    [
      { id: "__project__", width: HUB_W, height: HUB_H },
      ...modules.map((mod) => ({ id: mod.id, width: MAP_NODE_W, height: MAP_NODE_H })),
    ],
    [...spokes, ...realEdges.map((e) => ({ id: e.id, source: e.source, target: e.target }))],
    "DOWN",
    40,
  );

  const hubPos = layout.nodes.get("__project__") ?? { x: 0, y: 0 };
  const nodes: Node[] = [
    {
      id: "__project__",
      type: "hub",
      position: { x: hubPos.x, y: hubPos.y },
      width: HUB_W,
      height: HUB_H,
      data: {
        name: repoName || "This project",
        areas: modules.length,
        symbols: data.total_symbols,
        files: data.total_files,
        links: realEdges.length,
      } satisfies GraphHubData,
      style: { width: HUB_W, height: HUB_H },
      draggable: false,
      selectable: false,
      zIndex: 2,
    },
  ];

  modules.forEach((mod) => {
    const pos = layout.nodes.get(mod.id);
    if (!pos) return;
    nodes.push({
      id: mod.id,
      type: "custom",
      position: { x: pos.x, y: pos.y },
      width: MAP_NODE_W,
      height: MAP_NODE_H,
      data: {
        ...mod,
        dimmed: false,
        changed: Boolean(mod.is_changed),
        selected: false,
        is_possibly_dead: mod.is_possibly_dead ?? false,
        accent: moduleAccent(mod.module ?? mod.label),
        context: mod.language ?? shortModule(mod.module),
      } satisfies GraphNodeData,
      style: { width: MAP_NODE_W, height: MAP_NODE_H },
      zIndex: 1,
    });
  });

  const edges: Edge[] = [];

  // The centre connects to every area, so the map still shows structure even
  // when the analyser found no relationships between areas.
  modules.forEach((mod) => {
    const accent = moduleAccent(mod.module ?? mod.label);
    const id = `hub-${mod.id}`;
    edges.push({
      id,
      source: "__project__",
      target: mod.id,
      type: "custom",
      data: {
        relation_type: "contains",
        evidence_class: "statically_verified",
        source_file: null,
        target_file: mod.file_path,
        source_symbol: repoName,
        target_symbol: mod.label,
        accent,
        points: layout.edgePoints.get(id) ?? null,
        dimmed: false,
        highlighted: false,
        quiet: true,
      },
      markerEnd: { type: MarkerType.ArrowClosed, width: 8, height: 8, color: `${accent}88` },
    });
  });

  realEdges.forEach((edge) => edges.push(makeEdge(edge, layout.edgePoints.get(edge.id) ?? null)));

  return { nodes, edges, shownSymbols: 0 };
}

// ── File/symbol view: one island per area, ELK inside islands ─

function gridInner(members: ArchGraphNode[], nodeW: number): InnerLayout {
  const cols = Math.max(1, Math.min(3, Math.ceil(Math.sqrt(members.length))));
  const gapX = 14;
  const gapY = 12;
  const positions = new Map<string, PlacedNode>();
  members.forEach((member, i) => {
    positions.set(member.id, {
      x: CLUSTER_PAD + (i % cols) * (nodeW + gapX),
      y: CLUSTER_PAD + Math.floor(i / cols) * (NODE_H + gapY),
      width: nodeW,
      height: NODE_H,
    });
  });
  const rows = Math.ceil(members.length / cols);
  return {
    positions,
    points: new Map(),
    width: cols * nodeW + (cols - 1) * gapX + CLUSTER_PAD * 2,
    height: rows * NODE_H + (rows - 1) * gapY + CLUSTER_PAD * 2,
  };
}

async function buildClusterLayout(
  data: ArchGraphData,
  level: GraphLevel,
  showDeadCode: boolean,
  impactMode: boolean,
  focusMode: boolean = false,
): Promise<BuiltGraph> {
  const allVisible = data.nodes.filter((n) => showDeadCode || impactMode || !n.is_possibly_dead);

  // In focus mode, build the cross-area edge set first, then filter to only
  // nodes with cross-area connections. This gives an instant skeleton of the
  // architecture without clutter.
  let visible = allVisible;
  if (focusMode && !impactMode) {
    const crossAreaSet = new Set<string>();
    for (const edge of data.edges) {
      const srcModule = data.nodes.find((n) => n.id === edge.source)?.module;
      const tgtModule = data.nodes.find((n) => n.id === edge.target)?.module;
      if (srcModule && tgtModule && srcModule !== tgtModule) {
        crossAreaSet.add(edge.source);
        crossAreaSet.add(edge.target);
      }
    }
    // Fall back to all visible if no cross-area edges exist (e.g. single-module repo)
    const focused = allVisible.filter((n) => crossAreaSet.has(n.id));
    visible = focused.length > 0 ? focused : allVisible;
  }
  const nodeW = level === "symbol" ? DENSE_NODE_W : NODE_W;

  const groups = new Map<string, ArchGraphNode[]>();
  for (const node of visible) {
    const key = node.module || "(project root)";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(node);
  }

  // Rank areas so the busiest ones are always on screen, then cap how much
  // each area contributes. Without the cap a single dense folder turns the
  // picture into a wall of cards.
  //
  // Within each area, rank nodes by importance:
  //   1. Nodes with cross-module edges (they connect the architecture)
  //   2. Security-sensitive nodes (they matter to reviewers)
  //   3. Highest degree (most connected within the area)
  //
  // The rest are hidden and shown as a "+N more" count so reviewers know
  // how much is not visible without being overwhelmed by it.
  const perArea = level === "symbol" ? SYMBOL_PER_AREA : FILE_PER_AREA;
  const areaLimit = level === "symbol" ? SYMBOL_AREA_LIMIT : FILE_AREA_LIMIT;

  // Build a set of node IDs that have at least one cross-area edge
  const crossAreaNodes = new Set<string>();
  for (const edge of data.edges) {
    const srcModule = data.nodes.find((n) => n.id === edge.source)?.module;
    const tgtModule = data.nodes.find((n) => n.id === edge.target)?.module;
    if (srcModule && tgtModule && srcModule !== tgtModule) {
      crossAreaNodes.add(edge.source);
      crossAreaNodes.add(edge.target);
    }
  }

  function nodeScore(n: ArchGraphNode): number {
    return (
      (crossAreaNodes.has(n.id) ? 100 : 0) +
      (n.is_security_sensitive ? 50 : 0) +
      (n.is_changed ? 30 : 0) +
      (degree(n) * 2) +
      (n.symbol_count ?? 0)
    );
  }

  const ranked = [...groups.entries()]
    .map(([module, members]) => {
      const sorted = [...members].sort((a, b) => nodeScore(b) - nodeScore(a));
      return {
        module,
        members: sorted.slice(0, perArea),
        hidden: Math.max(0, sorted.length - perArea),
        total: sorted.length,
      };
    })
    .sort((a, b) => {
      // Areas with cross-module connections come first
      const aCross = a.members.filter((m) => crossAreaNodes.has(m.id)).length;
      const bCross = b.members.filter((m) => crossAreaNodes.has(m.id)).length;
      return bCross - aCross || b.total - a.total || a.module.localeCompare(b.module);
    })
    .slice(0, areaLimit);

  for (const group of ranked) {
    group.members = group.members.slice(0, perArea);
  }

  const groupOf = new Map<string, string>();
  for (const group of ranked) {
    for (const member of group.members) groupOf.set(member.id, group.module);
  }

  const relatedEdges = data.edges.filter(
    (edge) => groupOf.has(edge.source) && groupOf.has(edge.target),
  );

  const nodes: Node[] = [];
  const edges: Edge[] = [];
  let cursorX = 0;
  let cursorY = 0;
  let rowHeight = 0;
  let shown = 0;

  for (const group of ranked) {
    const module = group.module;
    const color = moduleAccent(module);
    const memberIds = new Set(group.members.map((m) => m.id));
    const innerEdges = relatedEdges.filter(
      (edge) => memberIds.has(edge.source) && memberIds.has(edge.target),
    );

    // ElK is only useful where there are links to route; an island of
    // unrelated files reads better as a compact grid.
    let inner: InnerLayout;
    if (innerEdges.length > 0) {
      const elk = await layoutWithElk(
        group.members.map((m) => ({ id: m.id, width: nodeW, height: NODE_H })),
        innerEdges.map((e) => ({ id: e.id, source: e.source, target: e.target })),
        "DOWN",
        CLUSTER_PAD,
      );
      inner = {
        positions: elk.nodes,
        points: elk.edgePoints,
        width: elk.width,
        height: elk.height,
      };
    } else {
      inner = gridInner(group.members, nodeW);
    }

    const width = Math.max(inner.width + 8, 190);
    const height = CLUSTER_HEADER + inner.height + CLUSTER_PAD_BOTTOM;

    if (cursorX > 0 && cursorX + width > MAX_ROW_WIDTH) {
      cursorX = 0;
      cursorY += rowHeight + CLUSTER_GAP;
      rowHeight = 0;
    }

    nodes.push({
      id: `cluster:${module}`,
      type: "cluster",
      position: { x: cursorX, y: cursorY },
      width,
      height,
      data: {
        title: shortModule(module),
        subtitle: module,
        color,
        count: group.members.length,
        hidden_count: group.hidden ?? 0,
        total: group.total ?? group.members.length,
        width,
        height,
      } satisfies GraphClusterData,
      style: { width, height },
      draggable: false,
      selectable: false,
      connectable: false,
      zIndex: 0,
    });

    for (const node of group.members) {
      const pos = inner.positions.get(node.id);
      if (!pos) continue;
      nodes.push({
        id: node.id,
        type: "custom",
        position: { x: cursorX + pos.x, y: cursorY + CLUSTER_HEADER + pos.y },
        width: nodeW,
        height: NODE_H,
        data: {
          ...node,
          dimmed: false,
          changed: Boolean(node.is_changed),
          selected: false,
          is_possibly_dead: node.is_possibly_dead ?? false,
          accent: color,
          context:
            level === "file"
              ? shortPath(node.file_path)
              : (node.file_path?.split("/").pop() ?? ""),
        } satisfies GraphNodeData,
        style: { width: nodeW, height: NODE_H },
        zIndex: 1,
      });
    }

    for (const edge of innerEdges) {
      const points = inner.points.get(edge.id);
      edges.push(
        makeEdge(
          edge,
          points ? offsetPoints(points, cursorX, cursorY + CLUSTER_HEADER) : null,
        ),
      );
    }

    cursorX += width + CLUSTER_GAP;
    rowHeight = Math.max(rowHeight, height);
    shown += group.members.length;
  }

  // Links that cross islands are not projected onto the islands; a curve from
  // card to card is enough and stays readable at every zoom level.
  for (const edge of relatedEdges) {
    if (groupOf.get(edge.source) === groupOf.get(edge.target)) continue;
    edges.push(makeEdge(edge, null));
  }

  return { nodes, edges, shownSymbols: level === "symbol" ? shown : 0 };
}

// ── Level config ───────────────────────────────────────────

const LEVELS: { id: GraphLevel; label: string; icon: React.ReactNode; description: string }[] = [
  {
    id: "module",
    label: "Map",
    icon: <Layers className="h-3.5 w-3.5" />,
    description: "The whole project as areas around its centre",
  },
  {
    id: "file",
    label: "Files",
    icon: <FileCode className="h-3.5 w-3.5" />,
    description: "Files grouped by area, with links between them",
  },
  {
    id: "symbol",
    label: "Parts",
    icon: <Braces className="h-3.5 w-3.5" />,
    description: "The most connected functions, classes and methods",
  },
];

const EMPTY_COPY: Record<GraphLevel, { title: string; hint: string }> = {
  module: {
    title: "No folders to map yet.",
    hint: "Wait for indexing to finish, then press refresh.",
  },
  file: {
    title: "This project has no files to show yet.",
    hint: "Wait for indexing to finish, or open the Map view.",
  },
  symbol: {
    title: "No functions or classes were found here.",
    hint: "The Map view still shows how this project is organised.",
  },
};

// ── Main component ─────────────────────────────────────────

interface ArchitectureGraphProps {
  repoId: string;
  repoName?: string;
  branch?: string;
  commitSha?: string;
  className?: string;
}

export function ArchitectureGraph({ repoId, repoName = "", branch, commitSha, className }: ArchitectureGraphProps) {
  return (
    <ReactFlowProvider>
      <ArchitectureGraphInner repoId={repoId} repoName={repoName} branch={branch} commitSha={commitSha} className={className} />
    </ReactFlowProvider>
  );
}

function ArchitectureGraphInner({ repoId, repoName = "", branch, commitSha, className }: ArchitectureGraphProps) {
  const { fitView } = useReactFlow();

  const [level, setLevel] = useState<GraphLevel>(commitSha ? "file" : "module");
  const [limit, setLimit] = useState(300);
  const requestKey = JSON.stringify([repoId, branch, commitSha, level, limit]);
  const [graphState, setGraphState] = useState<{ key: string; data: ArchGraphData | CommitImpactGraph } | null>(null);
  const [requestStatus, setRequestStatus] = useState({ key: requestKey, loading: true, error: null as string | null });
  const [layingOut, setLayingOut] = useState(false);

  const [nodes, setNodes] = useState<Node[]>([]);
  const [edges, setEdges] = useState<Edge[]>([]);
  const [layoutTick, setLayoutTick] = useState(0);

  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [showDeadCode, setShowDeadCode] = useState(false);
  // Focus mode: only show nodes with cross-module connections — instant
  // clarity for large repos. Can be toggled off to see all nodes.
  const [focusMode, setFocusMode] = useState(false);
  const [shownSymbols, setShownSymbols] = useState(0);
  const canvasRef = useRef<HTMLDivElement>(null);
  const graphRequestRef = useRef(0);
  const requestKeyRef = useRef(requestKey);
  requestKeyRef.current = requestKey;
  const graphData = graphState?.key === requestKey ? graphState.data : null;
  const loading = Boolean(branch) && (requestStatus.key !== requestKey || requestStatus.loading);
  const error = requestStatus.key === requestKey ? requestStatus.error : null;

  const fitOptions = useMemo(
    () => ({ padding: level === "module" ? 0.14 : 0.08, maxZoom: 1.05, duration: 0 }),
    [level],
  );

  // The toolbar wraps to two rows as text settles, which changes the canvas
  // height after the first fit. Re-fit whenever the canvas actually resizes.
  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    let lastW = el.clientWidth;
    let lastH = el.clientHeight;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const w = el.clientWidth;
        const h = el.clientHeight;
        if (Math.abs(w - lastW) < 4 && Math.abs(h - lastH) < 4) return;
        lastW = w;
        lastH = h;
        fitView(fitOptions);
      });
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [fitView, fitOptions]);

  // React Flow measures nodes after they render, so wait a frame before
  // framing the finished layout.
  useEffect(() => {
    if (layoutTick === 0) return;
    let raf = 0;
    const timer = window.setTimeout(() => {
      raf = requestAnimationFrame(() => {
        raf = requestAnimationFrame(() => fitView(fitOptions));
      });
    }, 60);
    return () => {
      window.clearTimeout(timer);
      cancelAnimationFrame(raf);
    };
  }, [layoutTick, fitView, fitOptions]);

  // ── Fetch graph data ──────────────────────────────────────

  const fetchGraph = useCallback(
    async (lvl: GraphLevel) => {
      const requestId = ++graphRequestRef.current;
      const key = JSON.stringify([repoId, branch, commitSha, lvl, limit]);
      setGraphState(null);
      setNodes([]);
      setEdges([]);
      setSelectedNodeId(null);
      setLayingOut(false);
      if (!branch) {
        setRequestStatus({ key, loading: false, error: null });
        return;
      }
      setRequestStatus({ key, loading: true, error: null });
      try {
        const scope = { branch, commitSha };
        const data = commitSha
          ? await api.getCommitImpact(repoId, commitSha, branch, limit)
          : await api.getArchitectureGraph(repoId, lvl, limit, scope);
        if (requestId !== graphRequestRef.current || key !== requestKeyRef.current) return;
        setLayingOut(true);
        setGraphState({ key, data });
        setRequestStatus({ key, loading: false, error: null });
      } catch (e) {
        if (requestId !== graphRequestRef.current || key !== requestKeyRef.current) return;
        setRequestStatus({ key, loading: false, error: e instanceof Error ? e.message : "Failed to load graph" });
      }
    },
    [repoId, branch, commitSha, limit],
  );

  useEffect(() => {
    if (commitSha) setLevel("file");
  }, [commitSha]);

  useEffect(() => {
    fetchGraph(level);
  }, [level, fetchGraph]);

  useEffect(() => () => {
    graphRequestRef.current += 1;
  }, []);

  // Parts with no detected links are hidden by default. If the index found no
  // links at all, hiding them would leave an empty picture, so show them.
  useEffect(() => {
    if (!graphData || showDeadCode || commitSha) return;
    if (level !== "symbol" || graphData.level !== level) return;
    const linked = graphData.nodes.filter((n) => degree(n) > 0).length;
    if (linked === 0 && graphData.nodes.length > 0) setShowDeadCode(true);
  }, [graphData, showDeadCode, level, commitSha]);

  // ── Build the layout for the current level ────────────────

  useEffect(() => {
    if (!graphData) return;
    if (graphData.level !== level) {
      setLayingOut(false);
      return;
    }
    let cancelled = false;
    setLayingOut(true);

    const build =
      level === "module"
        ? buildModuleLayout(graphData, repoName, showDeadCode, Boolean(commitSha))
        : buildClusterLayout(graphData, level, showDeadCode, Boolean(commitSha), focusMode);

    build
      .then((layout) => {
        if (cancelled) return;
        setNodes(layout.nodes);
        setEdges(layout.edges);
        setShownSymbols(layout.shownSymbols);
        setLayoutTick((t) => t + 1);
      })
      .catch((e) => {
        if (cancelled || requestKey !== requestKeyRef.current) return;
        setRequestStatus({ key: requestKey, loading: false, error: e instanceof Error ? e.message : "Failed to lay out the map" });
      })
      .finally(() => {
        if (!cancelled) setLayingOut(false);
      });

    return () => {
      cancelled = true;
    };
  }, [graphData, level, showDeadCode, focusMode, repoName, commitSha, requestKey]);

  // ── Selection: highlight neighbourhood, dim others ────────

  const handleNodeSelect = useCallback((nodeId: string | null) => {
    setSelectedNodeId(nodeId);

    if (!nodeId) {
      setNodes((ns) =>
        ns.map((n) => ({ ...n, selected: false, data: { ...n.data, dimmed: false } })),
      );
      setEdges((es) => es.map((e) => ({ ...e, data: { ...e.data, dimmed: false, highlighted: false } })));
      return;
    }

    setEdges((currentEdges) => {
      const connectedNodeIds = new Set<string>([nodeId]);
      const connectedEdgeIds = new Set<string>();

      currentEdges.forEach((e) => {
        if (e.source === nodeId || e.target === nodeId) {
          connectedEdgeIds.add(e.id);
          connectedNodeIds.add(e.source);
          connectedNodeIds.add(e.target);
        }
      });

      setNodes((ns) =>
        ns.map((n) => ({
          ...n,
          selected: n.id === nodeId,
          data: {
            ...n.data,
            dimmed: n.type !== "cluster" && !connectedNodeIds.has(n.id),
            selected: n.id === nodeId,
          },
        })),
      );

      return currentEdges.map((e) => ({
        ...e,
        data: {
          ...e.data,
          dimmed: !connectedEdgeIds.has(e.id),
          highlighted: connectedEdgeIds.has(e.id),
        },
      }));
    });
  }, []);

  // ── React Flow event handlers ─────────────────────────────

  const onNodesChange = useCallback(
    (changes: NodeChange[]) => setNodes((ns) => applyNodeChanges(changes, ns)),
    [],
  );

  const onEdgesChange = useCallback(
    (changes: EdgeChange[]) => setEdges((es) => applyEdgeChanges(changes, es)),
    [],
  );

  const onSelectionChange = useCallback(
    ({ nodes: selNodes }: OnSelectionChangeParams) => {
      if (selNodes.length === 1) {
        handleNodeSelect(selNodes[0].id);
      } else if (selNodes.length === 0) {
        handleNodeSelect(null);
      }
    },
    [handleNodeSelect],
  );

  const navigateToNode = useCallback(
    (nodeId: string) => {
      handleNodeSelect(nodeId);
      setNodes((ns) => {
        const target = ns.find((n) => n.id === nodeId);
        if (target) {
          fitView({ nodes: [target], padding: 0.6, duration: 550 });
        }
        return ns;
      });
    },
    [handleNodeSelect, fitView],
  );

  // ── At-a-glance summary in plain language ─────────────────

  const counts = useMemo(() => {
    const cards = nodes.filter((n) => n.type === "custom").length;
    const areas = nodes.filter((n) => n.type === "cluster").length;
    return { cards, areas, edges: edges.length };
  }, [nodes, edges]);

  const summary = useMemo(() => {
    if (!graphData) return "";

    if (level === "module") {
      const modules = visibleModuleNodes(graphData, showDeadCode, Boolean(commitSha));
      const moduleIds = new Set(modules.map((n) => n.id));
      const links = graphData.edges.filter(
        (edge) => moduleIds.has(edge.source) && moduleIds.has(edge.target),
      ).length;
      if (graphData.total_symbols === 0) {
        return `${modules.length} areas · ${graphData.total_files} files · the code could not be read, so this map shows folders`;
      }
      const busiest = [...modules].sort(
        (a, b) =>
          (b.file_count ?? b.symbol_count ?? 0) - (a.file_count ?? a.symbol_count ?? 0),
      )[0];
      return `${modules.length} areas · ${links} links between areas${
        busiest ? ` · ${busiest.label} is the busiest area` : ""
      }`;
    }

    if (level === "file") {
      const totalFiles = graphData.total_files;
      const hiddenFiles = totalFiles - counts.cards;
      const focusSuffix = focusMode ? " · focused on cross-area connections" : "";
      if (hiddenFiles > 0) {
        return `${counts.cards} of ${totalFiles} files across ${counts.areas} areas · ${hiddenFiles} hidden (most connected shown)${focusSuffix}`;
      }
      return `${counts.cards} files across ${counts.areas} areas · ${counts.edges} links${focusSuffix}`;
    }

    const total = graphData.total_symbols || graphData.nodes.length;
    const hidden = total - Math.min(shownSymbols, graphData.nodes.length);
    const focusSuffix = focusMode ? " · focused view" : "";
    if (hidden > 0) {
      return `${Math.min(shownSymbols, graphData.nodes.length)} of ${total} parts across ${counts.areas} areas · ${hidden} hidden${focusSuffix}`;
    }
    return `${Math.min(shownSymbols, graphData.nodes.length)} of ${total} parts across ${counts.areas} areas · ${counts.edges} direct links${focusSuffix}`;
  }, [graphData, level, shownSymbols, counts, showDeadCode, focusMode, commitSha]);

  const deadCount = graphData?.nodes.filter((n) => n.is_possibly_dead).length ?? 0;
  const sensitiveCount =
    graphData?.nodes.filter((n) => n.is_security_sensitive).length ?? 0;
  const limitations = graphData?.coverage?.limitations ?? [];
  const impactData = graphData && isCommitImpactGraph(graphData) ? graphData : null;
  const sourceSha = impactData?.impact_snapshot_sha ?? graphData?.snapshot?.commit_sha;
  const truncated = Boolean(graphData?.nodes_truncated || graphData?.relationships_truncated || graphData?.symbols_truncated);
  const isEmpty = !loading && !layingOut && !error && nodes.length === 0;
  const emptyCopy = EMPTY_COPY[level];
  const emptyTitle = !branch
    ? "No accessible branch is available to map."
    : graphData && graphData.nodes.length === 0
      ? emptyCopy.title
      : deadCount > 0
        ? "Only unlinked parts are hidden in this view."
        : emptyCopy.title;
  const emptyHint = !branch
    ? "Sync the repository or restore branch access, then refresh."
    : graphData?.snapshot
      ? deadCount > 0
        ? "Use “Show unlinked” to display parts with no detected relationships."
        : emptyCopy.hint
      : limitations[0] || "Sync or finish branch analysis to create an analyzed snapshot, then refresh.";

  // ── Render ────────────────────────────────────────────────

  return (
    <div
      className={cn("prism-graph relative flex flex-col overflow-hidden rounded-2xl border", className)}
      style={{
        backgroundColor: "#06090d",
        borderColor: "#16202a",
        boxShadow: "0 24px 70px rgba(0,0,0,0.45)",
      }}
    >
      {/* Top toolbar */}
      <div
        className="flex shrink-0 flex-wrap items-center gap-3 border-b px-4 py-2.5"
        style={{
          borderColor: "#141c25",
          background: "linear-gradient(180deg, #0b1118 0%, #080c11 100%)",
        }}
      >
        <div
          className="flex items-center gap-1 rounded-lg border p-0.5"
          style={{ borderColor: "#1b2632", backgroundColor: "#070b10" }}
        >
          {LEVELS.map((l) => (
            <button
              key={l.id}
              onClick={() => setLevel(l.id)}
              title={commitSha && l.id !== "file" ? "Commit impact is shown at file level" : l.description}
              disabled={loading || Boolean(commitSha && l.id !== "file")}
              className={cn(
                "flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-all",
                level === l.id
                  ? "bg-teal-400/15 text-teal-300 shadow-[inset_0_0_0_1px_rgba(45,212,191,0.25)]"
                  : "text-slate-500 hover:text-slate-300",
              )}
            >
              {l.icon}
              {l.label}
            </button>
          ))}
        </div>

        <GraphSearch repoId={repoId} onSelect={navigateToNode} branch={branch} commitSha={sourceSha} disabled={loading || !sourceSha} />

        {(branch || commitSha) && (
          <span className="max-w-44 truncate rounded-full border border-sky-400/20 bg-sky-400/[0.06] px-2.5 py-1 text-[10px] text-sky-200" title={commitSha ? `Commit ${commitSha}` : `Branch ${branch}`}>
            {commitSha ? "commit impact" : branch}
          </span>
        )}

        <div className="flex-1" />

        {truncated && (
          <button
            onClick={() => setLimit((current) => Math.min(current + 300, 1500))}
            disabled={loading || limit >= 1500}
            className="rounded-full border border-white/10 px-2.5 py-1 text-[10px] text-slate-400 transition-colors hover:border-prism-mint/30 hover:text-prism-mint disabled:opacity-40"
          >
            {limit >= 1500 ? "Limit reached" : "Show more"}
          </button>
        )}

        {deadCount > 0 && (
          <button
            onClick={() => setShowDeadCode((v) => !v)}
            className={cn(
              "flex items-center gap-1 rounded-full border px-2.5 py-1 text-[10px] transition-all",
              showDeadCode
                ? "border-slate-600/40 bg-slate-500/10 text-slate-400"
                : "border-slate-700/40 text-slate-600",
            )}
            title={showDeadCode ? "Hide parts with no detected links" : "Show parts with no detected links"}
          >
            <span className="h-2 w-2 rounded-full border border-dashed border-slate-500" />
            {showDeadCode ? "Hide" : "Show"} {deadCount} unlinked
          </button>
        )}

        {/* Focus toggle — only for file/symbol levels */}
        {level !== "module" && !commitSha && (
          <button
            onClick={() => setFocusMode((v) => !v)}
            className={cn(
              "flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10px] font-medium transition-all",
              focusMode
                ? "border-teal-500/40 bg-teal-500/10 text-teal-400"
                : "border-slate-700/40 text-slate-500 hover:text-slate-300",
            )}
            title={
              focusMode
                ? "Showing only files with cross-area connections — click to show all"
                : "Focus: show only files that connect different parts of the project"
            }
          >
            <Sparkles className="h-2.5 w-2.5" />
            {focusMode ? "Focused" : "Focus"}
          </button>
        )}

        {sensitiveCount > 0 && (
          <span className="flex items-center gap-1 rounded-full border border-red-500/20 bg-red-500/10 px-2.5 py-1 text-[10px] text-red-300">
            <ShieldAlert className="h-3 w-3" />
            {sensitiveCount} sensitive
          </span>
        )}

        <button
          onClick={() => fetchGraph(level)}
          disabled={loading}
          className="text-slate-500 transition-colors hover:text-slate-300"
          title="Refresh graph"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
        </button>

        <button
          onClick={() => fitView({ padding: level === "module" ? 0.18 : 0.08, duration: 500 })}
          className="text-slate-500 transition-colors hover:text-slate-300"
          title="Fit graph to view"
        >
          <Maximize2 className="h-3.5 w-3.5" />
        </button>
      </div>

      {impactData && !isEmpty && (
        <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 border-b border-amber-400/15 bg-amber-400/[0.035] px-4 py-2 text-[11px] text-amber-100/80">
          <span className="flex items-center gap-1.5 font-medium text-amber-200">
            <GitCommitHorizontal className="h-3 w-3" />
            {impactData.changed_components.length} changed file{impactData.changed_components.length === 1 ? "" : "s"}
          </span>
          <span>{impactData.affected_symbols.length} affected part{impactData.affected_symbols.length === 1 ? "" : "s"}</span>
          <span className="font-mono text-[10px] text-slate-500">before {shortSha(impactData.commit_snapshot_sha)} → impact {shortSha(impactData.impact_snapshot_sha)}</span>
          <span className="ml-auto text-slate-500">Amber cards changed in this commit; faint links show possible downstream impact.</span>
        </div>
      )}

      {/* Plain-language summary */}
      {graphData && !isEmpty && !layingOut && !error && (
        <div
          className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b px-4 py-1.5 text-[11px] text-slate-500"
          style={{ borderColor: "#111a22", backgroundColor: "#070b10" }}
        >
          <span className="flex items-center gap-1.5 text-teal-300/90">
            <Sparkles className="h-3 w-3" />
            {summary}
          </span>
          <span className="flex items-center gap-1 text-slate-600">
            <MousePointerClick className="h-3 w-3" />
            Click a card to see what it does
          </span>
          {limitations.length > 0 && (
            <span className="ml-auto flex items-center gap-1 text-amber-600/90">
              <AlertTriangle className="h-3 w-3" />
              {limitations.length} limitation(s)
            </span>
          )}
        </div>
      )}

      {graphData && !isEmpty && limitations.length > 0 && (
        <div className="shrink-0 border-b border-amber-400/15 bg-amber-400/[0.035] px-4 py-2 text-[10px] leading-relaxed text-amber-100/75">
          <p className="mb-1 flex items-center gap-1.5 font-medium text-amber-200"><AlertTriangle className="h-3 w-3" />Analysis limits</p>
          <ul className="space-y-0.5">
            {limitations.map((limitation) => <li key={limitation}>• {limitation}</li>)}
          </ul>
        </div>
      )}

      {/* Main canvas area */}
      <div ref={canvasRef} className="relative min-h-0 flex-1">
        {(loading || layingOut) && (
          <div className="absolute inset-0 z-30 flex items-center justify-center bg-black/65 backdrop-blur-[2px]">
            <div className="flex flex-col items-center gap-3">
              <Loader2 className="h-6 w-6 animate-spin text-teal-400" />
              <span className="text-xs text-slate-400">Drawing the architecture map…</span>
            </div>
          </div>
        )}

        {error && !loading && (
          <div className="absolute inset-0 z-30 flex items-center justify-center">
            <div className="flex max-w-sm flex-col items-center gap-3 p-6 text-center">
              <AlertTriangle className="h-6 w-6 text-amber-400" />
              <p className="text-sm text-slate-300">{error}</p>
              <p className="text-xs leading-relaxed text-slate-500">Check branch access or finish branch analysis, then try again.</p>
              <button onClick={() => fetchGraph(level)} className="text-xs text-teal-400 hover:text-teal-300">
                Try again
              </button>
            </div>
          </div>
        )}

        {isEmpty && (
          <div className="absolute inset-0 z-10 flex items-center justify-center">
            <div className="flex flex-col items-center gap-3 p-6 text-center">
              <Info className="h-6 w-6 text-slate-600" />
              <p className="text-sm text-slate-400">{emptyTitle}</p>
              <p className="max-w-md text-xs leading-relaxed text-slate-600">{emptyHint}</p>
              {limitations.length > 0 && (
                <ul className="max-w-md space-y-1 text-left text-[10px] leading-relaxed text-amber-300/80">
                  {limitations.map((limitation) => <li key={limitation}>• {limitation}</li>)}
                </ul>
              )}
              {deadCount > 0 && !showDeadCode && (
                <button
                  onClick={() => setShowDeadCode(true)}
                  className="mt-1 rounded-md border border-teal-400/30 bg-teal-400/10 px-3 py-1.5 text-xs text-teal-300 transition-colors hover:bg-teal-400/15"
                >
                  Show {deadCount} unlinked part{deadCount === 1 ? "" : "s"}
                </button>
              )}
              {level !== "module" && graphData?.nodes.length ? (
                <button
                  onClick={() => setLevel("module")}
                  className="mt-1 flex items-center gap-1.5 rounded-md border border-teal-400/30 bg-teal-400/10 px-3 py-1.5 text-xs text-teal-300 transition-colors hover:bg-teal-400/15"
                >
                  Open Map view
                  <ArrowRight className="h-3 w-3" />
                </button>
              ) : null}
            </div>
          </div>
        )}

        <ReactFlow
          key={`${level}-${showDeadCode ? "all" : "linked"}-${branch || "default"}-${commitSha || "head"}`}
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          edgeTypes={EDGE_TYPES}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onSelectionChange={onSelectionChange}
          onPaneClick={() => handleNodeSelect(null)}
          nodesConnectable={false}
          fitView
          fitViewOptions={fitOptions}
          minZoom={0.06}
          maxZoom={2.5}
          defaultEdgeOptions={{ type: "custom", animated: false }}
          proOptions={{ hideAttribution: true }}
          style={{
            background:
              "radial-gradient(900px 520px at 50% -10%, rgba(45,212,191,0.075), transparent 65%), radial-gradient(700px 420px at 100% 100%, rgba(96,165,250,0.05), transparent 70%), #06090d",
          }}
        >
          <Background variant={BackgroundVariant.Dots} gap={26} size={1} color="#141d27" />

          <Controls
            showInteractive={false}
            style={{
              backgroundColor: "#0a1017",
              borderColor: "#1a2430",
              boxShadow: "0 8px 24px rgba(0,0,0,0.4)",
            }}
          />

          <MiniMap
            pannable
            zoomable
            nodeColor={(n) => {
              if (n.type === "cluster") return "transparent";
              if (n.type === "hub") return "#2dd4bf";
              const data = n.data as GraphNodeData;
              return data?.accent ?? NODE_TYPE_META[data?.type]?.color ?? "#5eead4";
            }}
            nodeStrokeWidth={0}
            maskColor="rgba(4,7,10,0.82)"
            style={{
              width: 148,
              height: 96,
              backgroundColor: "#080c11",
              border: "1px solid #16202a",
              borderRadius: 8,
              opacity: 0.9,
            }}
          />
        </ReactFlow>

        <div className="pointer-events-none absolute right-3 top-3 z-10 flex flex-col items-end gap-2">
          <div className="pointer-events-auto">
            <GraphLegend />
          </div>
        </div>

        <div className="pointer-events-none absolute bottom-3 left-1/2 z-10 -translate-x-1/2 whitespace-nowrap text-[10px] text-slate-600">
          Scroll to zoom · drag empty space to pan
        </div>

        {selectedNodeId && (
          <NodeDetailsPanel
            repoId={repoId}
            nodeId={selectedNodeId}
            branch={branch}
            commitSha={sourceSha}
            requestedCommitSha={commitSha}
            onClose={() => handleNodeSelect(null)}
            onNavigate={navigateToNode}
          />
        )}
      </div>
    </div>
  );
}

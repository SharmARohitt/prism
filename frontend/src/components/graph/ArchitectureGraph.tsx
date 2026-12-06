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

import { api, type RepositoryOverview } from "@/lib/api";
import type {
  ArchGraphData,
  ArchGraphEdge,
  ArchGraphNode,
  CommitImpactGraph,
  RelationType,
} from "@/lib/graphTypes";
import { EDGE_TYPE_META, NODE_TYPE_META, isCommitImpactGraph } from "@/lib/graphTypes";
import { GraphEdgeComponent } from "./GraphEdgeComponent";
import { GraphHubComponent, type GraphHubData } from "./GraphHubComponent";
import { ModuleBubbleNode, type ModuleBubbleData } from "./ModuleBubbleNode";
import { FileBubbleNode, type FileBubbleData } from "./FileBubbleNode";
import { NodeDetailsPanel } from "./NodeDetailsPanel";
import { GraphSearch } from "./GraphSearch";
import { GraphLegend } from "./GraphLegend";
import { layoutWithElk, type ElkPoint } from "./elkLayout";
import {
  buildRepoUniverseModel,
  classifyFile,
  computeCollapsedModuleDiameter,
  computeFileBubbleDiameter,
  packFileBubbles,
  type FileCategory,
  type ModuleSummary,
  type RepoInsightsSummary,
  type RepoUniverseModel,
} from "./repoModel";
import {
  AlertTriangle,
  ArrowRight,
  Braces,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  FileCode,
  Filter,
  GitCommitHorizontal,
  Home,
  Info,
  Layers,
  Loader2,
  Maximize2,
  MousePointerClick,
  Orbit,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import { cn, shortSha } from "@/lib/utils";

export type ViewMode = "universe" | "modules" | "files" | "symbols";
export type EdgeDensity = "smart" | "all" | "selected";

const NODE_TYPES = {
  moduleBubble: ModuleBubbleNode,
  fileBubble: FileBubbleNode,
  hub: GraphHubComponent,
};

const EDGE_TYPES = { custom: GraphEdgeComponent };

const MAX_FILES_PER_EXPANDED_MODULE = 32;
const SYMBOL_NODE_W = 192;
const SYMBOL_NODE_H = 54;
const MODULE_BUBBLE_W = 186;
const MODULE_BUBBLE_H = 148;
const HUB_W = 236;
const HUB_H = 148;

export interface ExternalGraphCommand {
  nonce: number;
  type: "module" | "file";
  target: string;
}

interface ArchitectureGraphProps {
  repoId: string;
  repoName?: string;
  branch?: string;
  commitSha?: string;
  className?: string;
  onInsightsChange?: (insights: RepoInsightsSummary | null, loading: boolean) => void;
  externalCommand?: ExternalGraphCommand | null;
}

export function ArchitectureGraph(props: ArchitectureGraphProps) {
  return (
    <ReactFlowProvider>
      <ArchitectureGraphInner {...props} />
    </ReactFlowProvider>
  );
}

function makeEdge(
  edge: ArchGraphEdge,
  points: ElkPoint[] | null = null,
  overrides?: { dimmed?: boolean; highlighted?: boolean; accent?: string },
): Edge {
  const color = overrides?.accent ?? EDGE_TYPE_META[edge.relation_type]?.color ?? "#5eead4";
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
      accent: overrides?.accent,
      dimmed: overrides?.dimmed ?? false,
      highlighted: overrides?.highlighted ?? edge.impact_kind === "changed",
    },
    markerEnd: {
      type: MarkerType.ArrowClosed,
      width: 9,
      height: 9,
      color: `${color}aa`,
    },
  };
}

function ArchitectureGraphInner({
  repoId,
  repoName = "",
  branch,
  commitSha,
  className,
  onInsightsChange,
  externalCommand,
}: ArchitectureGraphProps) {
  const { fitView } = useReactFlow();

  const [viewMode, setViewMode] = useState<ViewMode>(commitSha ? "files" : "universe");
  const [focusedModule, setFocusedModule] = useState<string | null>(null);
  const [focusedFile, setFocusedFile] = useState<string | null>(null);
  const [expandedModules, setExpandedModules] = useState<Set<string>>(() => new Set());
  const [fileCategoryFilter, setFileCategoryFilter] = useState<FileCategory | "all">("all");
  const [relationFilter, setRelationFilter] = useState<RelationType | "all">("all");
  const [edgeDensity, setEdgeDensity] = useState<EdgeDensity>("smart");

  const scopeKey = JSON.stringify([repoId, branch, commitSha]);
  const [rawState, setRawState] = useState<{
    key: string;
    overview: RepositoryOverview | null;
    moduleGraph: ArchGraphData | null;
    fileGraph: ArchGraphData | CommitImpactGraph | null;
    symbolGraph: ArchGraphData | null;
  } | null>(null);
  const [fetchStatus, setFetchStatus] = useState({
    key: scopeKey,
    loading: Boolean(branch),
    error: null as string | null,
  });
  const [layingOut, setLayingOut] = useState(false);

  const [nodes, setNodes] = useState<Node[]>([]);
  const [edges, setEdges] = useState<Edge[]>([]);
  const [layoutTick, setLayoutTick] = useState(0);

  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [hoveredNodeId, setHoveredNodeId] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);

  const canvasRef = useRef<HTMLDivElement>(null);
  const requestRef = useRef(0);
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;
  const lastCommandNonceRef = useRef(0);

  const activeData = rawState?.key === scopeKey ? rawState : null;
  const loading = Boolean(branch) && (fetchStatus.key !== scopeKey || fetchStatus.loading);
  const error = fetchStatus.key === scopeKey ? fetchStatus.error : null;

  // Fetch overview + module + file + symbol graphs in parallel for this snapshot
  useEffect(() => {
    const requestId = ++requestRef.current;
    setSelectedNodeId(null);
    setHoveredNodeId(null);
    setFocusedModule(null);
    setFocusedFile(null);
    setFileCategoryFilter("all");
    setRelationFilter("all");

    if (!branch) {
      setRawState(null);
      setFetchStatus({ key: scopeKey, loading: false, error: null });
      onInsightsChange?.(null, false);
      return;
    }

    setFetchStatus({ key: scopeKey, loading: true, error: null });
    onInsightsChange?.(null, true);

    const scope = { branch, commitSha };
    const load = async () => {
      try {
        const [overviewRes, modRes, fileRes, symRes] = await Promise.all([
          api.getOverview(repoId, branch).catch(() => null),
          commitSha
            ? Promise.resolve(null)
            : api.getArchitectureGraph(repoId, "module", 1000, scope),
          commitSha
            ? api.getCommitImpact(repoId, commitSha, branch, 1000)
            : api.getArchitectureGraph(repoId, "file", 1500, scope),
          commitSha
            ? Promise.resolve(null)
            : api.getArchitectureGraph(repoId, "symbol", 2000, scope).catch(() => null),
        ]);

        if (requestId !== requestRef.current || scopeKey !== scopeKeyRef.current) return;

        setRawState({
          key: scopeKey,
          overview: overviewRes,
          moduleGraph: modRes,
          fileGraph: fileRes,
          symbolGraph: symRes,
        });
        setFetchStatus({ key: scopeKey, loading: false, error: null });
      } catch (e) {
        if (requestId !== requestRef.current || scopeKey !== scopeKeyRef.current) return;
        setFetchStatus({
          key: scopeKey,
          loading: false,
          error: e instanceof Error ? e.message : "Failed to load repository architecture",
        });
        onInsightsChange?.(null, false);
      }
    };

    void load();
    return () => {
      requestRef.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [repoId, branch, commitSha, scopeKey, refreshToken]);

  useEffect(() => {
    if (commitSha) setViewMode("files");
  }, [commitSha]);

  // Build unified model from loaded datasets
  const model: RepoUniverseModel | null = useMemo(() => {
    if (!activeData?.fileGraph && !activeData?.moduleGraph) return null;
    return buildRepoUniverseModel({
      overview: activeData.overview,
      moduleGraph: activeData.moduleGraph,
      fileGraph: activeData.fileGraph,
      symbolGraph: activeData.symbolGraph,
    });
  }, [activeData]);

  // Notify parent page of repository insights
  useEffect(() => {
    onInsightsChange?.(model?.insights ?? null, loading);
  }, [model, loading, onInsightsChange]);

  // Smart default expansion when model loads: expand top modules on medium repos
  useEffect(() => {
    if (!model) return;
    const totalFiles = model.insights.totalFiles;
    const initial = new Set<string>();
    const autoCount = totalFiles <= 80 ? model.modules.length : totalFiles <= 250 ? 6 : 4;
    for (const m of model.modules.slice(0, autoCount)) {
      initial.add(m.path);
    }
    setExpandedModules(initial);
  }, [model]);

  const toggleModuleExpand = useCallback((modulePath: string) => {
    setExpandedModules((prev) => {
      const next = new Set(prev);
      if (next.has(modulePath)) next.delete(modulePath);
      else next.add(modulePath);
      return next;
    });
  }, []);

  const drillIntoModule = useCallback((modulePath: string) => {
    setFocusedModule(modulePath);
    setFocusedFile(null);
    setExpandedModules((prev) => new Set([...prev, modulePath]));
    setViewMode("universe");
    setSelectedNodeId(`mod:${modulePath}`);
  }, []);

  const expandFileInternals = useCallback(
    (filePath: string) => {
      const fileNode = model?.fileByPath.get(filePath);
      if (fileNode?.module) {
        setFocusedModule(fileNode.module);
      }
      setFocusedFile(filePath);
      setViewMode("symbols");
      setSelectedNodeId(`file:${filePath}`);
    },
    [model],
  );

  // Handle hotspot clicks from RepoInsightsPanel
  useEffect(() => {
    if (!externalCommand || externalCommand.nonce === lastCommandNonceRef.current || !model) return;
    lastCommandNonceRef.current = externalCommand.nonce;
    if (externalCommand.type === "module") {
      drillIntoModule(externalCommand.target);
    } else if (externalCommand.type === "file") {
      const fileNode = model.fileById.get(externalCommand.target);
      if (fileNode?.module) {
        setExpandedModules((prev) => new Set([...prev, fileNode.module!]));
      }
      setFocusedFile(null);
      if (viewMode === "modules" || viewMode === "symbols") setViewMode("universe");
      setSelectedNodeId(externalCommand.target);
    }
  }, [externalCommand, model, drillIntoModule, viewMode]);

  // ── Layout Builder across all 4 hierarchy levels ───────────

  useEffect(() => {
    if (!model) {
      setNodes([]);
      setEdges([]);
      return;
    }

    let cancelled = false;
    setLayingOut(true);

    const buildLayout = async () => {
      const nextNodes: Node[] = [];
      let nextEdges: Edge[] = [];

      // Filter modules if focusedModule is active
      const scopedModules = focusedModule
        ? model.modules.filter((m) => m.path === focusedModule)
        : model.modules;

      // ── LEVEL 4 / SYMBOL MODE ────────────────────────────────
      if (viewMode === "symbols") {
        const targetSymbols = focusedFile
          ? model.symbolsByFilePath.get(focusedFile) ?? []
          : (activeData?.symbolGraph?.nodes ?? []).filter((s) =>
              focusedModule ? s.module === focusedModule : true,
            );

        const visibleSymbols = targetSymbols.slice(0, 80);
        const visibleIds = new Set(visibleSymbols.map((s) => s.id));

        const symEdges = model.symbolEdges.filter((e) => {
          if (!visibleIds.has(e.source) || !visibleIds.has(e.target)) return false;
          if (relationFilter !== "all" && e.relation_type !== relationFilter) return false;
          return true;
        });

        // Group methods under parent classes cleanly or run ELK over symbols
        if (visibleSymbols.length > 0) {
          const layout = await layoutWithElk(
            visibleSymbols.map((s) => ({ id: s.id, width: SYMBOL_NODE_W, height: SYMBOL_NODE_H })),
            symEdges.map((e) => ({ id: e.id, source: e.source, target: e.target })),
            "DOWN",
            36,
          );

          // Wrap in a parent container bubble if viewing a single file
          let offsetX = 0;
          let offsetY = 0;
          if (focusedFile) {
            const fileNode = model.fileByPath.get(focusedFile);
            const enc = classifyFile(focusedFile, fileNode?.language);
            const containerW = Math.max(360, layout.width + 48);
            const containerH = Math.max(240, layout.height + 84);
            offsetX = 24;
            offsetY = 58;

            nextNodes.push({
              id: `file-container:${focusedFile}`,
              type: "moduleBubble",
              position: { x: 0, y: 0 },
              width: containerW,
              height: containerH,
              data: {
                moduleId: `file:${focusedFile}`,
                name: focusedFile.split("/").pop() ?? focusedFile,
                path: focusedFile,
                color: enc.color,
                fileCount: 1,
                visibleFileCount: visibleSymbols.length,
                hiddenFileCount: Math.max(0, targetSymbols.length - visibleSymbols.length),
                symbolCount: visibleSymbols.length,
                classCount: visibleSymbols.filter((s) => s.type === "class").length,
                functionCount: visibleSymbols.filter((s) => s.type === "function").length,
                methodCount: visibleSymbols.filter((s) => s.type === "method").length,
                incomingCount: fileNode?.incoming_count ?? 0,
                outgoingCount: fileNode?.outgoing_count ?? 0,
                isExpanded: true,
                isSecuritySensitive: Boolean(fileNode?.is_security_sensitive),
                isChanged: Boolean(fileNode?.is_changed),
                languages: fileNode?.language ? [fileNode.language] : [],
                width: containerW,
                height: containerH,
              } satisfies ModuleBubbleData,
              style: { width: containerW, height: containerH },
              draggable: false,
              selectable: false,
              zIndex: 0,
            });
          }

          for (const sym of visibleSymbols) {
            const pos = layout.nodes.get(sym.id) ?? { x: 0, y: 0, width: SYMBOL_NODE_W, height: SYMBOL_NODE_H };
            nextNodes.push({
              id: sym.id,
              type: "fileBubble",
              position: { x: pos.x + offsetX, y: pos.y + offsetY },
              width: SYMBOL_NODE_W,
              height: SYMBOL_NODE_H,
              data: {
                ...sym,
                diameter: SYMBOL_NODE_W,
                selected: sym.id === selectedNodeId,
                dimmed: false,
              } satisfies FileBubbleData,
              style: { width: SYMBOL_NODE_W, height: SYMBOL_NODE_H },
              zIndex: 2,
            });
          }

          nextEdges = symEdges.map((e) =>
            makeEdge(
              e,
              layout.edgePoints.get(e.id)?.map((pt) => ({ x: pt.x + offsetX, y: pt.y + offsetY })) ?? null,
            ),
          );
        }

        return { nextNodes, nextEdges };
      }

      // ── LEVEL 2 / MODULES ARCHITECTURE MAP ───────────────────
      if (viewMode === "modules") {
        const modNodes = scopedModules;
        const modIds = new Set(modNodes.map((m) => m.id));
        const modEdges = model.moduleEdges.filter((e) => {
          if (!modIds.has(e.source) || !modIds.has(e.target)) return false;
          if (relationFilter !== "all" && e.relation_type !== relationFilter) return false;
          return true;
        });

        const spokes = modNodes.map((m) => ({
          id: `hub-${m.id}`,
          source: "__project__",
          target: m.id,
        }));

        const layout = await layoutWithElk(
          [
            { id: "__project__", width: HUB_W, height: HUB_H },
            ...modNodes.map((m) => ({ id: m.id, width: MODULE_BUBBLE_W, height: MODULE_BUBBLE_H })),
          ],
          [...spokes, ...modEdges.map((e) => ({ id: e.id, source: e.source, target: e.target }))],
          "DOWN",
          42,
        );

        const hubPos = layout.nodes.get("__project__") ?? { x: 0, y: 0 };
        nextNodes.push({
          id: "__project__",
          type: "hub",
          position: { x: hubPos.x, y: hubPos.y },
          width: HUB_W,
          height: HUB_H,
          data: {
            name: repoName || "Repository",
            areas: modNodes.length,
            symbols: model.insights.totalSymbols,
            files: model.insights.totalFiles,
            links: modEdges.length,
          } satisfies GraphHubData,
          style: { width: HUB_W, height: HUB_H },
          draggable: false,
          selectable: false,
          zIndex: 2,
        });

        for (const mod of modNodes) {
          const pos = layout.nodes.get(mod.id) ?? { x: 0, y: 0 };
          nextNodes.push({
            id: mod.id,
            type: "moduleBubble",
            position: { x: pos.x, y: pos.y },
            width: MODULE_BUBBLE_W,
            height: MODULE_BUBBLE_H,
            data: {
              moduleId: mod.id,
              name: mod.name,
              path: mod.path,
              color: mod.dominantColor,
              fileCount: mod.fileCount,
              visibleFileCount: mod.fileCount,
              hiddenFileCount: 0,
              symbolCount: mod.symbolCount,
              classCount: mod.classCount,
              functionCount: mod.functionCount,
              methodCount: mod.methodCount,
              incomingCount: mod.incomingCount,
              outgoingCount: mod.outgoingCount,
              isExpanded: false,
              isSecuritySensitive: mod.isSecuritySensitive,
              isChanged: mod.isChanged,
              languages: mod.languages,
              width: MODULE_BUBBLE_W,
              height: MODULE_BUBBLE_H,
              onToggleExpand: () => drillIntoModule(mod.path),
            } satisfies ModuleBubbleData,
            style: { width: MODULE_BUBBLE_W, height: MODULE_BUBBLE_H },
            draggable: false,
            zIndex: 1,
          });
        }

        for (const mod of modNodes) {
          const id = `hub-${mod.id}`;
          nextEdges.push(
            makeEdge(
              {
                id,
                source: "__project__",
                target: mod.id,
                relation_type: "contains",
                evidence_class: "statically_verified",
                line_number: null,
                source_file: null,
                target_file: mod.path,
                source_symbol: repoName || "Repository",
                target_symbol: mod.name,
                evidence: null,
                relationship_count: mod.fileCount,
              },
              layout.edgePoints.get(id) ?? null,
              { accent: mod.dominantColor },
            ),
          );
        }

        for (const e of modEdges) {
          nextEdges.push(makeEdge(e, layout.edgePoints.get(e.id) ?? null));
        }

        return { nextNodes, nextEdges };
      }

      // ── LEVEL 2 + 3: UNIVERSE / FILES NESTED BUBBLE VIEW ────
      const forceAllExpanded = viewMode === "files" || Boolean(focusedModule) || Boolean(commitSha);
      const moduleFilterSet = new Set<string>();
      const containerSpecs: Array<{
        mod: ModuleSummary;
        expanded: boolean;
        width: number;
        height: number;
        visibleFiles: ArchGraphNode[];
        hiddenCount: number;
        packed: ReturnType<typeof packFileBubbles> | null;
      }> = [];

      // Filter files by extension category if active
      for (const mod of scopedModules) {
        const filteredFiles =
          fileCategoryFilter === "all"
            ? mod.files
            : mod.files.filter(
                (f) => classifyFile(f.file_path, f.language).category === fileCategoryFilter,
              );

        if (fileCategoryFilter !== "all" && filteredFiles.length === 0) continue;

        const isExpanded = forceAllExpanded || expandedModules.has(mod.path);
        const cap = focusedModule ? 80 : MAX_FILES_PER_EXPANDED_MODULE;
        const visibleFiles = isExpanded ? filteredFiles.slice(0, cap) : [];
        const hiddenCount = isExpanded ? Math.max(0, filteredFiles.length - cap) : 0;

        let width: number;
        let height: number;
        let packed: ReturnType<typeof packFileBubbles> | null = null;

        if (isExpanded && visibleFiles.length > 0) {
          packed = packFileBubbles(visibleFiles, 48, 22, 12);
          width = packed.width;
          height = packed.height;
        } else {
          const d = computeCollapsedModuleDiameter(mod);
          width = d;
          height = d;
        }

        moduleFilterSet.add(mod.id);
        containerSpecs.push({
          mod,
          expanded: isExpanded && visibleFiles.length > 0,
          width,
          height,
          visibleFiles,
          hiddenCount,
          packed,
        });
      }

      // Arrange module containers cleanly without overlap using ELK
      const containerEdges = model.moduleEdges.filter(
        (e) => moduleFilterSet.has(e.source) && moduleFilterSet.has(e.target),
      );

      let containerPositions = new Map<string, { x: number; y: number }>();
      if (containerSpecs.length > 0) {
        const elkLayout = await layoutWithElk(
          containerSpecs.map((c) => ({ id: c.mod.id, width: c.width, height: c.height })),
          containerEdges.map((e) => ({ id: e.id, source: e.source, target: e.target })),
          "RIGHT",
          36,
        );
        for (const spec of containerSpecs) {
          const p = elkLayout.nodes.get(spec.mod.id);
          if (p) containerPositions.set(spec.mod.id, { x: p.x, y: p.y });
        }
      }

      const visibleFileIds = new Set<string>();
      const fileModuleMap = new Map<string, string>();
      const collapsedModuleOfFile = new Map<string, string>();

      for (const spec of containerSpecs) {
        const mod = spec.mod;
        const pos = containerPositions.get(mod.id) ?? { x: 0, y: 0 };

        nextNodes.push({
          id: mod.id,
          type: "moduleBubble",
          position: pos,
          width: spec.width,
          height: spec.height,
          data: {
            moduleId: mod.id,
            name: mod.name,
            path: mod.path,
            color: mod.dominantColor,
            fileCount: mod.fileCount,
            visibleFileCount: spec.visibleFiles.length,
            hiddenFileCount: spec.hiddenCount,
            symbolCount: mod.symbolCount,
            classCount: mod.classCount,
            functionCount: mod.functionCount,
            methodCount: mod.methodCount,
            incomingCount: mod.incomingCount,
            outgoingCount: mod.outgoingCount,
            isExpanded: spec.expanded,
            isSecuritySensitive: mod.isSecuritySensitive,
            isChanged: mod.isChanged,
            languages: mod.languages,
            width: spec.width,
            height: spec.height,
            selected: mod.id === selectedNodeId,
            onToggleExpand: forceAllExpanded ? undefined : toggleModuleExpand,
            onDrillDown: focusedModule ? undefined : drillIntoModule,
          } satisfies ModuleBubbleData,
          style: { width: spec.width, height: spec.height },
          draggable: false,
          zIndex: 0,
        });

        if (spec.expanded && spec.packed) {
          const itemById = new Map(spec.packed.items.map((it) => [it.id, it]));
          for (const file of spec.visibleFiles) {
            const p = itemById.get(file.id);
            if (!p) continue;
            visibleFileIds.add(file.id);
            fileModuleMap.set(file.id, mod.path);
            nextNodes.push({
              id: file.id,
              type: "fileBubble",
              position: { x: pos.x + p.x, y: pos.y + p.y },
              width: p.diameter,
              height: p.diameter,
              data: {
                ...file,
                diameter: p.diameter,
                selected: file.id === selectedNodeId,
                changed: Boolean(file.is_changed),
              } satisfies FileBubbleData,
              style: { width: p.diameter, height: p.diameter },
              draggable: false,
              zIndex: 2,
            });
          }
        } else {
          for (const file of mod.files) {
            collapsedModuleOfFile.set(file.id, mod.id);
          }
        }
      }

      // Selective edge rendering between visible file bubbles and collapsed module bubbles
      const activeNode = hoveredNodeId ?? selectedNodeId;
      const seenAggEdges = new Set<string>();

      for (const e of model.fileEdges) {
        if (relationFilter !== "all" && e.relation_type !== relationFilter) continue;

        const mappedSrc = visibleFileIds.has(e.source)
          ? e.source
          : collapsedModuleOfFile.get(e.source);
        const mappedTgt = visibleFileIds.has(e.target)
          ? e.target
          : collapsedModuleOfFile.get(e.target);

        if (!mappedSrc || !mappedTgt || mappedSrc === mappedTgt) continue;

        const isTouchingActive = Boolean(
          activeNode && (mappedSrc === activeNode || mappedTgt === activeNode),
        );
        const srcMod = fileModuleMap.get(mappedSrc) ?? mappedSrc;
        const tgtMod = fileModuleMap.get(mappedTgt) ?? mappedTgt;
        const isCrossModule = srcMod !== tgtMod;

        if (edgeDensity === "selected" && !isTouchingActive) continue;
        if (edgeDensity === "smart" && !isCrossModule && !isTouchingActive && !focusedModule) {
          continue;
        }

        const dedupKey = `${mappedSrc}->${mappedTgt}:${e.relation_type}`;
        if (seenAggEdges.has(dedupKey)) continue;
        seenAggEdges.add(dedupKey);

        nextEdges.push(
          makeEdge({
            ...e,
            id: `u:${dedupKey}`,
            source: mappedSrc,
            target: mappedTgt,
          }),
        );
      }

      return { nextNodes, nextEdges: nextEdges.slice(0, 450) };
    };

    buildLayout()
      .then(({ nextNodes, nextEdges }) => {
        if (cancelled) return;
        setNodes(nextNodes);
        setEdges(nextEdges);
        setLayoutTick((t) => t + 1);
      })
      .catch(() => {
        // Ignore stale layout errors on rapid scope switches
      })
      .finally(() => {
        if (!cancelled) setLayingOut(false);
      });

    return () => {
      cancelled = true;
    };
  }, [
    model,
    activeData,
    viewMode,
    focusedModule,
    focusedFile,
    expandedModules,
    fileCategoryFilter,
    relationFilter,
    edgeDensity,
    commitSha,
    repoName,
    toggleModuleExpand,
    drillIntoModule,
  ]);

  // Fit viewport smoothly when layout completes
  useEffect(() => {
    if (layoutTick === 0) return;
    const timer = window.setTimeout(() => {
      requestAnimationFrame(() => fitView({ padding: 0.1, maxZoom: 1.15, duration: 240 }));
    }, 50);
    return () => window.clearTimeout(timer);
  }, [layoutTick, fitView]);

  // Highlight selected or hovered neighbourhood (separating incoming vs outgoing)
  const activeHighlightId = hoveredNodeId ?? selectedNodeId;

  const styledNodes = useMemo(() => {
    if (!activeHighlightId) return nodes;
    const incomingNodes = new Set<string>();
    const outgoingNodes = new Set<string>();

    for (const e of edges) {
      if (e.target === activeHighlightId) incomingNodes.add(e.source);
      if (e.source === activeHighlightId) outgoingNodes.add(e.target);
    }

    return nodes.map((n) => {
      const isSelected = n.id === activeHighlightId;
      const isIncoming = incomingNodes.has(n.id);
      const isOutgoing = outgoingNodes.has(n.id);
      const connected = isSelected || isIncoming || isOutgoing;

      return {
        ...n,
        selected: n.id === selectedNodeId,
        data: {
          ...n.data,
          dimmed: n.type !== "moduleBubble" ? !connected : !connected && n.id !== selectedNodeId,
          relationHighlight: isSelected
            ? "selected"
            : isIncoming
              ? "incoming"
              : isOutgoing
                ? "outgoing"
                : null,
        },
      };
    });
  }, [nodes, edges, activeHighlightId, selectedNodeId]);

  const styledEdges = useMemo(() => {
    if (!activeHighlightId) return edges;
    return edges.map((e) => {
      const isIncoming = e.target === activeHighlightId;
      const isOutgoing = e.source === activeHighlightId;
      const connected = isIncoming || isOutgoing;
      return {
        ...e,
        data: {
          ...e.data,
          dimmed: !connected,
          highlighted: connected,
          accent: isIncoming ? "#60a5fa" : isOutgoing ? "#5eead4" : undefined,
        },
      };
    });
  }, [edges, activeHighlightId]);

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
        const picked = selNodes[0];
        if (picked.id.startsWith("file-container:") || picked.id === "__project__") return;
        setSelectedNodeId(picked.id);
      } else if (selNodes.length === 0) {
        setSelectedNodeId(null);
      }
    },
    [],
  );

  const handleNodeDoubleClick = useCallback(
    (_: React.MouseEvent, node: Node) => {
      if (node.id.startsWith("mod:")) {
        drillIntoModule(node.id.slice(4));
      } else if (node.id.startsWith("file:")) {
        expandFileInternals(node.id.slice(5));
      }
    },
    [drillIntoModule, expandFileInternals],
  );

  const navigateToNode = useCallback(
    (nodeId: string) => {
      if (nodeId.startsWith("file:")) {
        const path = nodeId.slice(5);
        const fileNode = model?.fileByPath.get(path);
        if (fileNode?.module) {
          setExpandedModules((prev) => new Set([...prev, fileNode.module!]));
        }
        if (viewMode === "modules") setViewMode("universe");
        setFocusedFile(null);
      } else if (nodeId.startsWith("symbol:")) {
        const sym = model?.symbolById.get(nodeId);
        if (sym?.file_path) {
          setFocusedFile(sym.file_path);
          setViewMode("symbols");
        }
      } else if (nodeId.startsWith("mod:")) {
        drillIntoModule(nodeId.slice(4));
      }
      setSelectedNodeId(nodeId);
    },
    [model, viewMode, drillIntoModule],
  );

  const resetView = useCallback(() => {
    setFocusedModule(null);
    setFocusedFile(null);
    setFileCategoryFilter("all");
    setRelationFilter("all");
    setEdgeDensity("smart");
    setSelectedNodeId(null);
    setViewMode(commitSha ? "files" : "universe");
    requestAnimationFrame(() => fitView({ padding: 0.1, duration: 250 }));
  }, [commitSha, fitView]);

  const expandAllModules = useCallback(() => {
    if (!model) return;
    setExpandedModules(new Set(model.modules.map((m) => m.path)));
  }, [model]);

  const collapseAllModules = useCallback(() => {
    setExpandedModules(new Set());
  }, []);

  // Context passed to NodeDetailsPanel for Level 4 File Structure
  const selectedFilePath = selectedNodeId?.startsWith("file:") ? selectedNodeId.slice(5) : null;
  const selectedModulePath = selectedNodeId?.startsWith("mod:") ? selectedNodeId.slice(4) : null;
  const selectedFileSymbols = useMemo(
    () => (selectedFilePath ? model?.symbolsByFilePath.get(selectedFilePath) ?? [] : []),
    [model, selectedFilePath],
  );
  const selectedModuleFiles = useMemo(
    () => (selectedModulePath ? model?.moduleById.get(`mod:${selectedModulePath}`)?.files ?? [] : []),
    [model, selectedModulePath],
  );

  const impactData =
    activeData?.fileGraph && isCommitImpactGraph(activeData.fileGraph)
      ? activeData.fileGraph
      : null;
  const sourceSha = impactData?.impact_snapshot_sha ?? activeData?.fileGraph?.snapshot?.commit_sha;
  const limitations = activeData?.fileGraph?.coverage?.limitations ?? [];
  const availableCategories = useMemo(
    () => model?.insights.categoryDistribution ?? [],
    [model],
  );
  const availableRelations = useMemo(
    () => model?.insights.availableRelationTypes ?? [],
    [model],
  );

  const isEmpty = !loading && !layingOut && !error && nodes.length === 0;

  return (
    <div
      className={cn(
        "prism-graph relative flex flex-col overflow-hidden rounded-2xl border",
        className,
      )}
      style={{
        backgroundColor: "#06090d",
        borderColor: "#16202a",
        boxShadow: "0 24px 70px rgba(0,0,0,0.45)",
      }}
    >
      {/* Top Toolbar */}
      <div
        className="flex shrink-0 flex-wrap items-center gap-2 border-b px-4 py-2.5"
        style={{
          borderColor: "#141c25",
          background: "linear-gradient(180deg, #0b1118 0%, #080c11 100%)",
        }}
      >
        {/* Hierarchy Mode Switcher */}
        <div
          className="flex items-center gap-1 rounded-lg border p-0.5"
          style={{ borderColor: "#1b2632", backgroundColor: "#070b10" }}
        >
          {(
            [
              { id: "universe", label: "Universe", icon: <Orbit className="h-3.5 w-3.5" />, tip: "Nested repository → module → file bubbles" },
              { id: "modules", label: "Modules", icon: <Layers className="h-3.5 w-3.5" />, tip: "Module architecture & cross-folder links" },
              { id: "files", label: "Files", icon: <FileCode className="h-3.5 w-3.5" />, tip: "All file bubbles grouped by folder" },
              { id: "symbols", label: "Internals", icon: <Braces className="h-3.5 w-3.5" />, tip: "Classes, functions, and methods" },
            ] as const
          ).map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                if (item.id !== "symbols") setFocusedFile(null);
                setViewMode(item.id);
              }}
              disabled={loading || Boolean(commitSha && item.id !== "files")}
              title={item.tip}
              className={cn(
                "flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-all",
                viewMode === item.id
                  ? "bg-teal-400/15 text-teal-300 shadow-[inset_0_0_0_1px_rgba(45,212,191,0.28)]"
                  : "text-slate-500 hover:text-slate-300 disabled:opacity-40",
              )}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </div>

        {/* Search */}
        <GraphSearch
          repoId={repoId}
          onSelect={navigateToNode}
          branch={branch}
          commitSha={sourceSha}
          disabled={loading || !sourceSha}
        />

        {/* File Type Filter */}
        {availableCategories.length > 0 && viewMode !== "modules" && (
          <div className="flex items-center gap-1">
            <Filter className="h-3 w-3 text-slate-500" />
            <select
              value={fileCategoryFilter}
              onChange={(e) => setFileCategoryFilter(e.target.value as FileCategory | "all")}
              aria-label="Filter by file type"
              className="h-7 rounded-md border border-white/10 bg-[#0c0f14] px-2 text-[11px] text-slate-300 outline-none focus:border-teal-400/40"
            >
              <option value="all">All file types</option>
              {availableCategories.map((c) => (
                <option key={c.category} value={c.category}>
                  {c.label} ({c.count})
                </option>
              ))}
            </select>
          </div>
        )}

        {/* Relationship Type Filter */}
        {availableRelations.length > 0 && (
          <select
            value={relationFilter}
            onChange={(e) => setRelationFilter(e.target.value as RelationType | "all")}
            aria-label="Filter by relationship type"
            className="h-7 rounded-md border border-white/10 bg-[#0c0f14] px-2 text-[11px] text-slate-300 outline-none focus:border-teal-400/40"
          >
            <option value="all">All relationships</option>
            {availableRelations.map((r) => (
              <option key={r} value={r}>
                {EDGE_TYPE_META[r]?.label ?? r}
              </option>
            ))}
          </select>
        )}

        {/* Edge Density Toggle */}
        {(viewMode === "universe" || viewMode === "files") && (
          <select
            value={edgeDensity}
            onChange={(e) => setEdgeDensity(e.target.value as EdgeDensity)}
            aria-label="Edge visibility"
            className="h-7 rounded-md border border-white/10 bg-[#0c0f14] px-2 text-[11px] text-slate-300 outline-none focus:border-teal-400/40"
            title="Control how many dependency edges are rendered"
          >
            <option value="smart">Smart links (cross-module)</option>
            <option value="all">All recorded links</option>
            <option value="selected">Selected node links only</option>
          </select>
        )}

        <div className="flex-1" />

        {/* Expand / Collapse all modules */}
        {viewMode === "universe" && !focusedModule && model && model.modules.length > 1 && (
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={expandAllModules}
              className="flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.02] px-2 py-1 text-[10px] text-slate-400 transition-colors hover:border-teal-400/30 hover:text-teal-300"
              title="Expand all modules"
            >
              <ChevronsUpDown className="h-3 w-3" />
              Expand
            </button>
            <button
              type="button"
              onClick={collapseAllModules}
              className="flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.02] px-2 py-1 text-[10px] text-slate-400 transition-colors hover:border-white/20 hover:text-slate-200"
              title="Collapse all modules"
            >
              <ChevronsDownUp className="h-3 w-3" />
              Collapse
            </button>
          </div>
        )}

        <button
          type="button"
          onClick={resetView}
          className="rounded-md p-1.5 text-slate-500 transition-colors hover:bg-white/[0.05] hover:text-slate-200"
          title="Reset view & filters"
        >
          <RotateCcw className="h-3.5 w-3.5" />
        </button>

        <button
          type="button"
          onClick={() => setRefreshToken((n) => n + 1)}
          disabled={loading}
          className="rounded-md p-1.5 text-slate-500 transition-colors hover:bg-white/[0.05] hover:text-slate-200"
          title="Refresh graph"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
        </button>

        <button
          type="button"
          onClick={() => fitView({ padding: 0.1, duration: 400 })}
          className="rounded-md p-1.5 text-slate-500 transition-colors hover:bg-white/[0.05] hover:text-slate-200"
          title="Fit graph to screen"
        >
          <Maximize2 className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* Breadcrumb Navigation & Live Summary */}
      <div
        className="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b px-4 py-1.5 text-[11px]"
        style={{ borderColor: "#111a22", backgroundColor: "#070b10" }}
      >
        <button
          type="button"
          onClick={() => {
            setFocusedModule(null);
            setFocusedFile(null);
            if (viewMode === "symbols") setViewMode("universe");
          }}
          className={cn(
            "inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-medium transition-colors",
            !focusedModule && !focusedFile
              ? "text-teal-300"
              : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200",
          )}
        >
          <Home className="h-3 w-3" />
          {repoName || "Repository"}
        </button>

        {focusedModule && (
          <>
            <ChevronRight className="h-3 w-3 text-slate-600" />
            <button
              type="button"
              onClick={() => {
                setFocusedFile(null);
                setViewMode("universe");
              }}
              className={cn(
                "inline-flex items-center rounded px-1.5 py-0.5 font-mono text-[11px] transition-colors",
                !focusedFile
                  ? "text-teal-300"
                  : "text-slate-400 hover:bg-white/[0.04] hover:text-slate-200",
              )}
            >
              {focusedModule}
            </button>
          </>
        )}

        {focusedFile && (
          <>
            <ChevronRight className="h-3 w-3 text-slate-600" />
            <span className="font-mono text-[11px] text-teal-300">
              {focusedFile.split("/").pop()}
            </span>
          </>
        )}

        <div className="flex-1" />

        <span className="flex items-center gap-1.5 text-slate-500">
          <Sparkles className="h-3 w-3 text-teal-400/80" />
          <span>
            {styledNodes.filter((n) => n.type === "fileBubble").length} items ·{" "}
            {styledEdges.length} links shown
          </span>
        </span>
        <span className="hidden items-center gap-1 text-slate-600 sm:inline-flex">
          <MousePointerClick className="h-3 w-3" />
          Click to inspect · Double-click folder/file to drill down
        </span>
      </div>

      {/* Commit Impact Banner */}
      {impactData && !isEmpty && (
        <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-1 border-b border-amber-400/15 bg-amber-400/[0.035] px-4 py-2 text-[11px] text-amber-100/80">
          <span className="flex items-center gap-1.5 font-medium text-amber-200">
            <GitCommitHorizontal className="h-3 w-3" />
            {impactData.changed_components.length} changed file
            {impactData.changed_components.length === 1 ? "" : "s"}
          </span>
          <span>
            {impactData.affected_symbols.length} affected part
            {impactData.affected_symbols.length === 1 ? "" : "s"}
          </span>
          <span className="font-mono text-[10px] text-slate-500">
            before {shortSha(impactData.commit_snapshot_sha)} → impact{" "}
            {shortSha(impactData.impact_snapshot_sha)}
          </span>
        </div>
      )}

      {/* Main Canvas Area */}
      <div ref={canvasRef} className="relative min-h-0 flex-1">
        {(loading || layingOut) && (
          <div className="absolute inset-0 z-30 flex items-center justify-center bg-black/65 backdrop-blur-[2px]">
            <div className="flex flex-col items-center gap-3">
              <Loader2 className="h-6 w-6 animate-spin text-teal-400" />
              <span className="text-xs text-slate-400">
                Mapping repository structure…
              </span>
            </div>
          </div>
        )}

        {error && !loading && (
          <div className="absolute inset-0 z-30 flex items-center justify-center">
            <div className="flex max-w-sm flex-col items-center gap-3 p-6 text-center">
              <AlertTriangle className="h-6 w-6 text-amber-400" />
              <p className="text-sm text-slate-300">{error}</p>
              <button
                type="button"
                onClick={() => setRefreshToken((n) => n + 1)}
                className="text-xs text-teal-400 hover:text-teal-300"
              >
                Try again
              </button>
            </div>
          </div>
        )}

        {isEmpty && (
          <div className="absolute inset-0 z-10 flex items-center justify-center">
            <div className="flex max-w-md flex-col items-center gap-3 p-6 text-center">
              <Info className="h-6 w-6 text-slate-600" />
              <p className="text-sm text-slate-300">
                {!branch
                  ? "No accessible branch is available to map."
                  : focusedFile
                    ? "No indexed classes or functions were found in this file."
                    : "No matching components in the current filter."}
              </p>
              {limitations.length > 0 && (
                <p className="text-xs text-amber-300/80">{limitations[0]}</p>
              )}
              {(focusedFile || focusedModule || fileCategoryFilter !== "all" || relationFilter !== "all") && (
                <button
                  type="button"
                  onClick={resetView}
                  className="inline-flex items-center gap-1.5 rounded-md border border-teal-400/30 bg-teal-400/10 px-3 py-1.5 text-xs text-teal-300 transition-colors hover:bg-teal-400/20"
                >
                  Reset filters &amp; return to Universe
                  <ArrowRight className="h-3 w-3" />
                </button>
              )}
            </div>
          </div>
        )}

        <ReactFlow
          key={`${viewMode}-${focusedModule ?? "all"}-${focusedFile ?? "all"}-${branch ?? "default"}-${commitSha ?? "head"}`}
          nodes={styledNodes}
          edges={styledEdges}
          nodeTypes={NODE_TYPES}
          edgeTypes={EDGE_TYPES}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onSelectionChange={onSelectionChange}
          onNodeDoubleClick={handleNodeDoubleClick}
          onNodeMouseEnter={(_, node) => {
            if (!node.id.startsWith("file-container:") && node.id !== "__project__") {
              setHoveredNodeId(node.id);
            }
          }}
          onNodeMouseLeave={() => setHoveredNodeId(null)}
          onPaneClick={() => setSelectedNodeId(null)}
          nodesConnectable={false}
          fitView
          minZoom={0.05}
          maxZoom={2.5}
          defaultEdgeOptions={{ type: "custom", animated: false }}
          proOptions={{ hideAttribution: true }}
          style={{
            background:
              "radial-gradient(900px 520px at 50% -10%, rgba(45,212,191,0.06), transparent 65%), radial-gradient(700px 420px at 100% 100%, rgba(96,165,250,0.04), transparent 70%), #06090d",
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
              if (n.type === "moduleBubble") {
                const d = n.data as ModuleBubbleData;
                return d?.isExpanded ? "transparent" : d?.color ?? "#34d399";
              }
              if (n.type === "hub") return "#2dd4bf";
              const d = n.data as FileBubbleData;
              if (d?.type !== "file" && d?.type !== "module") {
                return NODE_TYPE_META[d?.type]?.color ?? "#5eead4";
              }
              return classifyFile(d?.file_path, d?.language).color;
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

        {/* Legend & Selection Hint */}
        <div className="pointer-events-none absolute right-3 top-3 z-10 flex flex-col items-end gap-2">
          <div className="pointer-events-auto">
            <GraphLegend />
          </div>
          {activeHighlightId && (
            <div className="flex items-center gap-2 rounded-full border border-white/10 bg-[#080c11]/90 px-2.5 py-1 text-[10px] text-slate-300 backdrop-blur">
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-blue-400" />
                Incoming
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-full bg-teal-300" />
                Outgoing
              </span>
            </div>
          )}
        </div>

        {(model?.modules.some((m) => m.isSecuritySensitive) ?? false) && (
          <div className="pointer-events-none absolute bottom-3 left-14 z-10 hidden items-center gap-1.5 rounded-full border border-rose-500/20 bg-rose-500/10 px-2.5 py-1 text-[10px] text-rose-300 sm:flex">
            <ShieldAlert className="h-3 w-3" />
            Security-sensitive components flagged
          </div>
        )}

        <div className="pointer-events-none absolute bottom-3 left-1/2 z-10 -translate-x-1/2 whitespace-nowrap text-[10px] text-slate-600">
          Scroll to zoom · Drag canvas to pan
        </div>

        {selectedNodeId && (
          <NodeDetailsPanel
            repoId={repoId}
            nodeId={selectedNodeId}
            branch={branch}
            commitSha={sourceSha}
            requestedCommitSha={commitSha}
            fileSymbols={selectedFileSymbols}
            moduleFiles={selectedModuleFiles}
            onExpandFile={expandFileInternals}
            onFocusModule={drillIntoModule}
            onClose={() => setSelectedNodeId(null)}
            onNavigate={navigateToNode}
          />
        )}
      </div>
    </div>
  );
}

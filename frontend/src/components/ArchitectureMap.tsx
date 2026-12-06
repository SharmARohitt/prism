"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ChevronRight,
  FileCode2,
  Folder,
  Lock,
  Search,
  Zap,
  X,
  Copy,
  ExternalLink,
  AlertCircle,
  CheckCircle2,
  HelpCircle,
  Network,
  Maximize2,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { type ArchGraphData, type ArchGraphNode, type ArchGraphEdge, type GraphLevel } from "@/lib/graphTypes";
import { api } from "@/lib/api";

interface ArchitectureMapProps {
  repoId: string;
  branch?: string;
  commitSha?: string;
  level?: GraphLevel;
}

/**
 * ArchitectureMap — Interactive Architecture Visualization
 * Like GitDiagram + GitHub Repo Visualization
 * Features:
 * - Zoomable canvas with file/module relationships
 * - Click to drill down into directories
 * - File size indicators
 * - Language-based coloring
 * - Interactive dependency graph
 */
export default function ArchitectureMap({
  repoId,
  branch,
  commitSha,
  level = "module",
}: ArchitectureMapProps) {
  const [graphData, setGraphData] = useState<ArchGraphData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedNode, setSelectedNode] = useState<ArchGraphNode | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [searchQuery, setSearchQuery] = useState("");
  const canvasRef = React.useRef<HTMLCanvasElement>(null);

  // Load architecture graph
  useEffect(() => {
    const loadGraph = async () => {
      setLoading(true);
      setError(null);
      try {
        const data = await api.getArchitectureGraph(repoId, level, 200, {
          branch,
          commitSha,
        });
        setGraphData(data);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load architecture");
      } finally {
        setLoading(false);
      }
    };

    if (branch) {
      loadGraph();
    }
  }, [repoId, branch, commitSha, level]);

  // Draw graph on canvas
  useEffect(() => {
    if (!canvasRef.current || !graphData) return;

    const canvas = canvasRef.current;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    // Set canvas size
    canvas.width = canvas.offsetWidth;
    canvas.height = canvas.offsetHeight;

    // Clear canvas
    ctx.fillStyle = "#faf9f7";
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    // Draw nodes and connections
    if (graphData.nodes.length > 0) {
      drawGraph(ctx, graphData, zoom, pan, selectedNode?.id);
    }
  }, [graphData, zoom, pan, selectedNode?.id]);

  const drawGraph = (
    ctx: CanvasRenderingContext2D,
    data: ArchGraphData,
    zoom: number,
    pan: { x: number; y: number },
    selectedId?: string
  ) => {
    const padding = 50;
    const nodeRadius = 30 * Math.min(zoom, 1.5);
    const cols = Math.ceil(Math.sqrt(data.nodes.length));
    const rows = Math.ceil(data.nodes.length / cols);
    const cellWidth = (ctx.canvas.width - 2 * padding) / cols;
    const cellHeight = (ctx.canvas.height - 2 * padding) / rows;

    // Draw edges first (so they appear behind nodes)
    ctx.strokeStyle = "rgba(107, 144, 128, 0.2)";
    ctx.lineWidth = 1 * zoom;

    data.edges.forEach((edge) => {
      const sourceIdx = data.nodes.findIndex((n) => n.id === edge.source);
      const targetIdx = data.nodes.findIndex((n) => n.id === edge.target);

      if (sourceIdx >= 0 && targetIdx >= 0) {
        const sourceX = padding + (sourceIdx % cols) * cellWidth + cellWidth / 2 + pan.x;
        const sourceY = padding + Math.floor(sourceIdx / cols) * cellHeight + cellHeight / 2 + pan.y;
        const targetX = padding + (targetIdx % cols) * cellWidth + cellWidth / 2 + pan.x;
        const targetY = padding + Math.floor(targetIdx / cols) * cellHeight + cellHeight / 2 + pan.y;

        ctx.beginPath();
        ctx.moveTo(sourceX, sourceY);
        ctx.lineTo(targetX, targetY);
        ctx.stroke();
      }
    });

    // Draw nodes
    data.nodes.forEach((node, idx) => {
      const x = padding + (idx % cols) * cellWidth + cellWidth / 2 + pan.x;
      const y = padding + Math.floor(idx / cols) * cellHeight + cellHeight / 2 + pan.y;
      const isSelected = selectedId === node.id;

      // Node circle
      const nodeColor = getNodeColor(node);
      ctx.fillStyle = isSelected ? "#6b9080" : nodeColor;
      ctx.beginPath();
      ctx.arc(x, y, nodeRadius, 0, Math.PI * 2);
      ctx.fill();

      // Border for selected
      if (isSelected) {
        ctx.strokeStyle = "#2d3f36";
        ctx.lineWidth = 3;
        ctx.stroke();
      }

      // Security badge
      if (node.is_security_sensitive) {
        ctx.fillStyle = "#dc2626";
        ctx.fillRect(x + nodeRadius - 10, y - nodeRadius - 10, 20, 20);
        ctx.fillStyle = "white";
        ctx.font = "12px bold";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("🔒", x + nodeRadius - 5, y - nodeRadius - 5);
      }

      // Label
      ctx.fillStyle = isSelected ? "white" : "#2d3f36";
      ctx.font = `${12 * Math.min(zoom, 1.2)}px sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      const label = node.label.substring(0, 20);
      ctx.fillText(label, x, y);
    });
  };

  const getNodeColor = (node: ArchGraphNode): string => {
    if (node.type === "module") return "#a4b8aa"; // Sage light
    if (node.type === "file") {
      const lang = node.language || "";
      if (lang.includes("python")) return "#3776ab";
      if (lang.includes("javascript") || lang.includes("typescript")) return "#f7df1e";
      if (lang.includes("java")) return "#007396";
      if (lang.includes("go")) return "#00add8";
      if (lang.includes("rust")) return "#ce422b";
      return "#6b9080";
    }
    return "#c9a961"; // Gold
  };

  const handleZoom = (direction: "in" | "out") => {
    const factor = direction === "in" ? 1.2 : 0.8;
    setZoom((prev) => Math.max(0.5, Math.min(3, prev * factor)));
  };

  const handleCanvasClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    if (!graphData || !canvasRef.current) return;

    const rect = canvasRef.current.getBoundingClientRect();
    const clickX = e.clientX - rect.left;
    const clickY = e.clientY - rect.top;

    // Find clicked node
    const nodeRadius = 30 * Math.min(zoom, 1.5);
    const cols = Math.ceil(Math.sqrt(graphData.nodes.length));
    const padding = 50;
    const cellWidth = (canvasRef.current.width - 2 * padding) / cols;
    const cellHeight = (canvasRef.current.height - 2 * padding) / Math.ceil(graphData.nodes.length / cols);

    for (let i = 0; i < graphData.nodes.length; i++) {
      const x = padding + (i % cols) * cellWidth + cellWidth / 2 + pan.x;
      const y = padding + Math.floor(i / cols) * cellHeight + cellHeight / 2 + pan.y;
      const distance = Math.sqrt((clickX - x) ** 2 + (clickY - y) ** 2);

      if (distance < nodeRadius) {
        setSelectedNode(graphData.nodes[i]);
        break;
      }
    }
  };

  const filteredNodes =
    graphData?.nodes.filter(
      (n) =>
        n.label.toLowerCase().includes(searchQuery.toLowerCase()) ||
        n.qualified_name?.toLowerCase().includes(searchQuery.toLowerCase())
    ) || [];

  return (
    <div className="flex flex-col h-full bg-gradient-to-br from-white via-prism-bg-secondary to-white">
      {/* Header */}
      <div className="flex-shrink-0 border-b border-prism-hairline bg-gradient-to-b from-white to-prism-bg-secondary p-4">
        <div className="flex items-center justify-between gap-4 mb-3">
          <div className="flex-1">
            <h2 className="text-lg font-semibold text-prism-forest">Architecture Map</h2>
            <p className="text-xs text-prism-text-muted mt-1">
              {graphData?.nodes.length || 0} components • {graphData?.edges.length || 0} relationships
            </p>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={() => handleZoom("out")}
              className="p-2 rounded hover:bg-prism-bg-secondary transition"
              title="Zoom out"
            >
              <ZoomOut className="w-4 h-4 text-prism-sage" />
            </button>
            <span className="text-xs text-prism-text-muted font-mono w-8 text-center">{Math.round(zoom * 100)}%</span>
            <button
              onClick={() => handleZoom("in")}
              className="p-2 rounded hover:bg-prism-bg-secondary transition"
              title="Zoom in"
            >
              <ZoomIn className="w-4 h-4 text-prism-sage" />
            </button>
          </div>
        </div>

        {/* Search */}
        <div className="relative">
          <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 w-4 h-4 text-prism-text-muted" />
          <input
            type="text"
            placeholder="Search components..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="w-full pl-9 pr-3 py-2 border border-prism-hairline rounded-lg bg-white text-sm text-prism-text placeholder-prism-text-muted focus:outline-none focus:ring-2 focus:ring-prism-sage focus:border-transparent"
          />
          {searchQuery && (
            <button
              onClick={() => setSearchQuery("")}
              className="absolute right-3 top-1/2 transform -translate-y-1/2"
            >
              <X className="w-4 h-4 text-prism-text-muted hover:text-prism-text" />
            </button>
          )}
        </div>
      </div>

      {/* Canvas Area */}
      <div className="flex-1 relative overflow-hidden">
        {loading && (
          <div className="absolute inset-0 flex items-center justify-center bg-white/50 z-10">
            <div className="text-center">
              <div className="inline-block animate-spin rounded-full h-8 w-8 border-2 border-prism-sage border-t-transparent mb-2" />
              <p className="text-sm text-prism-text-muted">Loading architecture...</p>
            </div>
          </div>
        )}

        {error && (
          <div className="absolute inset-0 flex items-center justify-center bg-white/50 z-10">
            <div className="text-center bg-white p-4 rounded-lg border border-red-200">
              <AlertCircle className="w-8 h-8 text-red-600 mx-auto mb-2" />
              <p className="text-sm text-red-700">{error}</p>
            </div>
          </div>
        )}

        <canvas
          ref={canvasRef}
          onClick={handleCanvasClick}
          className="w-full h-full cursor-pointer"
        />

        {/* Legend */}
        <div className="absolute bottom-4 left-4 bg-white rounded-lg border border-prism-hairline shadow-sm p-3">
          <div className="text-xs font-semibold text-prism-forest mb-2">Legend</div>
          <div className="space-y-1.5 text-xs">
            <div className="flex items-center gap-2">
              <div className="w-3 h-3 rounded-full bg-prism-sage" />
              <span>Module</span>
            </div>
            <div className="flex items-center gap-2">
              <div className="w-3 h-3 rounded-full bg-prism-gold" />
              <span>Symbol</span>
            </div>
            <div className="flex items-center gap-2">
              <Lock className="w-3 h-3 text-red-600" />
              <span>Security-sensitive</span>
            </div>
          </div>
        </div>
      </div>

      {/* Detail Panel */}
      {selectedNode && (
        <div className="flex-shrink-0 border-t border-prism-hairline bg-prism-bg-secondary p-4 max-h-48 overflow-y-auto">
          <div className="grid grid-cols-2 gap-4">
            {/* Node Info */}
            <div>
              <h3 className="font-semibold text-prism-forest text-sm mb-2">{selectedNode.label}</h3>
              <div className="space-y-1 text-xs text-prism-text-muted">
                <div>
                  <span className="font-medium">Type:</span> {selectedNode.type}
                </div>
                {selectedNode.language && (
                  <div>
                    <span className="font-medium">Language:</span> {selectedNode.language}
                  </div>
                )}
                {selectedNode.file_path && (
                  <div>
                    <span className="font-medium">Path:</span>
                    <br />
                    <code className="text-[10px] break-all">{selectedNode.file_path}</code>
                  </div>
                )}
              </div>
            </div>

            {/* Stats */}
            <div>
              <h4 className="font-semibold text-prism-forest text-xs mb-2">Relationships</h4>
              <div className="space-y-1 text-xs text-prism-text-muted">
                <div className="flex items-center gap-2">
                  <Zap className="w-3 h-3" />
                  <span>{selectedNode.incoming_count || 0} incoming</span>
                </div>
                <div className="flex items-center gap-2">
                  <Zap className="w-3 h-3 rotate-180" />
                  <span>{selectedNode.outgoing_count || 0} outgoing</span>
                </div>
                <div className="flex items-center gap-2">
                  <FileCode2 className="w-3 h-3" />
                  <span>{selectedNode.change_count || 0} recent changes</span>
                </div>
              </div>
            </div>
          </div>

          {selectedNode.summary && (
            <p className="text-xs text-prism-text-muted mt-2 italic border-t border-prism-hairline pt-2">{selectedNode.summary}</p>
          )}
        </div>
      )}
    </div>
  );
}

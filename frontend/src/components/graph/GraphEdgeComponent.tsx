"use client";

import { memo, useState } from "react";
import {
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  type EdgeProps,
} from "reactflow";
import { EDGE_TYPE_META, EVIDENCE_META, type RelationType, type EvidenceClass } from "@/lib/graphTypes";

export type GraphEdgeData = {
  relation_type: RelationType;
  evidence_class: EvidenceClass;
  line_number?: number | null;
  source_file?: string | null;
  target_file?: string | null;
  source_symbol?: string | null;
  target_symbol?: string | null;
  evidence?: string | null;
  relationship_count?: number;
  impact_kind?: "changed" | "indirect";
  dependency_hop?: number;
  /** Optional accent so hub spokes take the colour of the area they reach. */
  accent?: string;
  /** Route computed by the layout engine. Falls back to a bezier curve. */
  points?: { x: number; y: number }[] | null;
  dimmed?: boolean;
  highlighted?: boolean;
};

/**
 * Custom React Flow edge with:
 * - Directional arrow marker
 * - Color-coded by relationship type
 * - Dashed for inferred/unknown relationships
 * - Hover tooltip with plain-English explanation
 * - Evidence classification label
 */
export const GraphEdgeComponent = memo(function GraphEdgeComponent({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  selected,
  markerEnd,
}: EdgeProps<GraphEdgeData>) {
  const [hovered, setHovered] = useState(false);

  const relType = data?.relation_type ?? "references";
  const evClass = data?.evidence_class ?? "unknown";
  const meta = EDGE_TYPE_META[relType] ?? EDGE_TYPE_META["references"];
  const evMeta = EVIDENCE_META[evClass];

  const isDimmed = data?.dimmed && !selected && !hovered;
  const isHighlighted = data?.highlighted || selected || hovered;

  // Edges placed by ELK follow the route the engine chose, which keeps lines
  // out of node cards. Edges spanning separate islands keep a soft curve.
  const routed = data?.points && data.points.length >= 2 ? data.points : null;
  const [curvePath, curveLabelX, curveLabelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    curvature: 0.4,
  });
  const edgePath = routed ? roundedPath(routed) : curvePath;
  const labelPoint = routed ? routed[Math.floor(routed.length / 2)] : null;
  const labelX = labelPoint?.x ?? curveLabelX;
  const labelY = labelPoint?.y ?? curveLabelY;

  const baseColor = data?.accent ?? meta.color;
  const strokeColor = isDimmed
    ? "#1e2530"
    : isHighlighted
    ? baseColor
    : `${baseColor}77`;

  const strokeWidth = isHighlighted ? 1.8 : 0.9;
  const opacity = isDimmed ? 0.12 : isHighlighted ? 1 : 0.45;
  const flowing = isHighlighted && (meta.dashed || evClass === "inferred");

  // Build plain-English edge explanation
  const explanation = buildExplanation(relType, evClass, data);

  return (
    <>
      <defs>
        <marker
          id={`arrow-${id}`}
          viewBox="0 0 8 8"
          refX="6"
          refY="4"
          markerWidth="6"
          markerHeight="6"
          orient="auto-start-reverse"
        >
          <path d="M0,0 L8,4 L0,8 Z" fill={strokeColor} opacity={opacity} />
        </marker>
      </defs>

      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={`url(#arrow-${id})`}
        style={{
          stroke: strokeColor,
          strokeWidth,
          strokeDasharray:
            flowing ? "7 5" : meta.dashed || evClass === "inferred" ? "4 3" : undefined,
          animation: flowing ? "prism-edge-flow 0.9s linear infinite" : undefined,
          opacity,
          strokeLinejoin: routed ? "round" : undefined,
          strokeLinecap: routed ? "round" : undefined,
          // Keep lines visible when the whole map is zoomed out to fit.
          vectorEffect: "non-scaling-stroke",
          transition: "stroke 0.15s ease, opacity 0.15s ease",
          cursor: "pointer",
        }}
        interactionWidth={14}
      />

      {/* Invisible wider hit area for hover */}
      <path
        d={edgePath}
        fill="none"
        stroke="transparent"
        strokeWidth={14}
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
        style={{ cursor: "pointer" }}
      />

      {/* Hover tooltip */}
      {hovered && (
        <EdgeLabelRenderer>
          <div
            className="absolute z-50 pointer-events-none"
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)` }}
          >
            <div
              className="rounded-md border px-3 py-2 shadow-xl text-xs max-w-[260px]"
              style={{
                backgroundColor: "#0c0f14",
                borderColor: `${meta.color}55`,
                color: "#e2e8f0",
              }}
            >
              {/* Relationship type */}
              <div className="flex items-center gap-2 mb-1.5">
                <span
                  className="px-1.5 py-0.5 rounded text-[10px] font-semibold"
                  style={{ backgroundColor: `${meta.color}22`, color: meta.color }}
                >
                  {meta.label}
                </span>
                <span
                  className="text-[10px]"
                  style={{ color: evMeta.color }}
                >
                  {evMeta.label}
                </span>
              </div>

              {/* Plain-English explanation */}
              <p className="text-[11px] text-slate-300 leading-snug">{explanation}</p>

              {(data?.impact_kind || data?.dependency_hop) && (
                <p className="mt-1 text-[10px] text-amber-300">
                  {data?.impact_kind === "changed" ? "Touches a changed file" : `Possible downstream impact · ${data?.dependency_hop ?? 2} hop${data?.dependency_hop === 1 ? "" : "s"}`}
                </p>
              )}

              {/* Source evidence */}
              {data?.source_file && (
                <div className="mt-1.5 pt-1.5 border-t border-slate-800 text-[10px] text-slate-500 font-mono truncate">
                  {data.source_file}
                  {data?.line_number ? `:${data.line_number}` : ""}
                </div>
              )}
              {data?.evidence && <p className="mt-1 text-[10px] leading-snug text-slate-500">{data.evidence}</p>}
              {(data?.relationship_count ?? 0) > 1 && <p className="mt-1 text-[10px] text-slate-600">{data?.relationship_count} recorded links</p>}
            </div>
          </div>
        </EdgeLabelRenderer>
      )}

      {/* Relationship label when selected */}
      {selected && (
        <EdgeLabelRenderer>
          <div
            className="absolute pointer-events-none"
            style={{ transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)` }}
          >
            <span
              className="text-[9px] font-medium px-1.5 py-0.5 rounded border"
              style={{
                backgroundColor: "#0c0f14",
                borderColor: `${meta.color}55`,
                color: meta.color,
              }}
            >
              {meta.label}
            </span>
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
});

function roundedPath(points: { x: number; y: number }[], radius = 10): string {
  const first = points[0];
  let d = `M ${first.x} ${first.y}`;
  for (let i = 1; i < points.length - 1; i++) {
    const prev = points[i - 1];
    const cur = points[i];
    const next = points[i + 1];
    const inLen = Math.hypot(cur.x - prev.x, cur.y - prev.y);
    const outLen = Math.hypot(next.x - cur.x, next.y - cur.y);
    if (inLen < 0.5 || outLen < 0.5) continue;
    const r = Math.min(radius, inLen / 2, outLen / 2);
    const enterX = cur.x - ((cur.x - prev.x) / inLen) * r;
    const enterY = cur.y - ((cur.y - prev.y) / inLen) * r;
    const exitX = cur.x + ((next.x - cur.x) / outLen) * r;
    const exitY = cur.y + ((next.y - cur.y) / outLen) * r;
    d += ` L ${enterX} ${enterY} Q ${cur.x} ${cur.y} ${exitX} ${exitY}`;
  }
  const last = points[points.length - 1];
  return `${d} L ${last.x} ${last.y}`;
}

function buildExplanation(
  relType: RelationType,
  evClass: EvidenceClass,
  data?: GraphEdgeData | null,
): string {
  const src = data?.source_symbol || data?.source_file || "This component";
  const tgt = data?.target_symbol || data?.target_file || "that component";

  const certaintyNote =
    evClass === "statically_verified"
      ? "This relationship was verified by static analysis."
      : evClass === "inferred"
      ? "This relationship is inferred — static analysis suggests it exists, but it has not been directly confirmed."
      : evClass === "unknown"
      ? "The nature of this relationship is unknown. It may not exist at runtime."
      : "";

  const map: Record<RelationType, string> = {
    contains: `${src} contains ${tgt} as a child component.`,
    imports: `${src} imports ${tgt}, making its exports available.`,
    calls: `${src} calls ${tgt} directly. ${certaintyNote}`,
    references: `${src} references ${tgt}. ${certaintyNote}`,
    implements: `${src} implements the contract defined by ${tgt}.`,
    depends_on: `${src} depends on ${tgt}. Changes to ${tgt} may affect ${src}.`,
    exposes_api: `${src} exposes an API provided by ${tgt}.`,
    exposes: `${src} exposes ${tgt}.`,
    tested_by: `${tgt} contains tests that verify the behavior of ${src}.`,
    tests: `${src} tests ${tgt}.`,
    affected_by: `${src} may be affected by changes to ${tgt}. ${certaintyNote}`,
    protected_by: `${src} is protected by a security control in ${tgt}.`,
    reads_from: `${src} reads data from ${tgt}.`,
    writes_to: `${src} writes data to ${tgt}.`,
    handles: `${src} handles ${tgt}.`,
    modifies: `${src} modifies ${tgt}.`,
    introduces: `${src} introduces ${tgt}.`,
    removes: `${src} removes ${tgt}.`,
  };

  return map[relType] ?? `${src} is related to ${tgt}. ${certaintyNote}`;
}

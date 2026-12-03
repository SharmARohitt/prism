"use client";

import { memo } from "react";
import { Handle, Position, type NodeProps } from "reactflow";
import { NODE_TYPE_META, type ArchGraphNode } from "@/lib/graphTypes";
import { cn } from "@/lib/utils";

export type GraphNodeData = ArchGraphNode & {
  selected?: boolean;
  dimmed?: boolean;
  changed?: boolean;
  is_possibly_dead?: boolean;
  /** Accent colour shared by every node inside the same module cluster. */
  accent?: string;
  /** Short module path shown under the node title. */
  context?: string;
};

export function nodeAccent(node: ArchGraphNode, fallback: string): string {
  return node.module ? moduleAccent(node.module, fallback) : fallback;
}

const CLUSTER_COLORS = [
  "#5eead4",
  "#60a5fa",
  "#c084fc",
  "#fbbf24",
  "#f472b6",
  "#34d399",
  "#fb923c",
  "#a3e635",
];

const accentCache = new Map<string, string>();

export function moduleAccent(module: string, fallback = "#5eead4"): string {
  if (!module) return fallback;
  const cached = accentCache.get(module);
  if (cached) return cached;
  let hash = 0;
  for (let i = 0; i < module.length; i++) {
    hash = (hash * 31 + module.charCodeAt(i)) >>> 0;
  }
  const color = CLUSTER_COLORS[hash % CLUSTER_COLORS.length];
  accentCache.set(module, color);
  return color;
}

/**
 * A single component in the architecture map.
 *
 * Reads like a small card: what it is on the left, which area it belongs to
 * underneath, and how many links it has on the right. Everything else is
 * quiet so a newcomer can scan the picture without prior knowledge.
 */
export const GraphNodeComponent = memo(function GraphNodeComponent({
  data,
  selected,
}: NodeProps<GraphNodeData>) {
  const meta = NODE_TYPE_META[data.type] ?? NODE_TYPE_META["file"];
  const accent = data.accent ?? meta.color;
  const isDimmed = data.dimmed && !selected;
  const isDead = data.is_possibly_dead;
  const degree = (data.incoming_count ?? 0) + (data.outgoing_count ?? 0);
  const isHub = degree >= 5;
  const summary = (data.summary ?? "").trim();

  return (
    <div
      className={cn(
        "group relative flex h-full w-full flex-col justify-center gap-1 rounded-xl border px-2.5 py-2",
        "select-none transition-all duration-200",
        selected ? "shadow-[0_0_0_2px_rgba(94,234,212,0.25),0_12px_32px_rgba(0,0,0,0.65)]" : "",
        isDimmed ? "opacity-20 saturate-50" : "opacity-100",
        isDead ? "hover:opacity-60" : "",
      )}
      style={{
        borderColor: selected
          ? accent
          : isDead
            ? "#3b4757"
            : `${accent}4d`,
        borderStyle: isDead ? "dashed" : "solid",
        background: selected
          ? `linear-gradient(135deg, ${accent}26, #0b1017 55%)`
          : isHub
            ? `linear-gradient(135deg, ${accent}14, #0b1017 60%)`
            : "linear-gradient(135deg, rgba(16,22,30,0.96), rgba(9,13,19,0.96))",
        boxShadow: selected ? undefined : "0 2px 10px rgba(0,0,0,0.35)",
      }}
    >
      <Handle
        type="target"
        position={Position.Left}
        style={{ background: accent, width: 5, height: 5, border: "none", opacity: 0.8 }}
      />
      <Handle
        type="source"
        position={Position.Right}
        style={{ background: accent, width: 5, height: 5, border: "none", opacity: 0.8 }}
      />

      {/* Colour stripe tells you which area the node belongs to */}
      <span
        className="absolute left-0 top-2.5 bottom-2.5 w-[3px] rounded-full"
        style={{ backgroundColor: accent, opacity: selected ? 1 : 0.65 }}
      />

      <div className="flex items-center gap-2 min-w-0 pl-1">
        <span
          className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-[10px] font-bold"
          style={{ color: accent, backgroundColor: `${accent}1f` }}
        >
          {meta.icon}
        </span>
        <span
          className="truncate text-[12px] font-semibold leading-tight"
          style={{ color: selected ? "#f8fafc" : "#dbe4ee" }}
          title={data.qualified_name || data.label}
        >
          {data.label}
        </span>
      </div>

      <div className="flex items-center gap-1.5 pl-1 min-w-0">
        <span className="truncate text-[9px] font-medium" style={{ color: `${accent}cc` }}>
          {meta.label}
        </span>
        <span className="truncate text-[9px] text-slate-500 min-w-0">
          {data.context ?? (data.type === "file" ? null : data.module ?? "")}
        </span>
        <span className="ml-auto shrink-0 text-[9px] tabular-nums text-slate-500">
          {data.type === "module" && (data.file_count ?? 0) > 0
            ? `${data.file_count} file${data.file_count === 1 ? "" : "s"}`
            : (data.type === "file" || data.type === "module") && data.symbol_count > 0
              ? `${data.symbol_count} part${data.symbol_count === 1 ? "" : "s"}`
              : degree > 0
                ? `${degree} link${degree === 1 ? "" : "s"}`
                : "no links"}
        </span>
      </div>

      {data.is_security_sensitive && (
        <span
          className="absolute -right-1 -top-1 flex h-3.5 w-3.5 items-center justify-center rounded-full text-[8px] font-bold text-white"
          style={{ backgroundColor: "#fb7185" }}
          title="Security-sensitive component"
        >
          !
        </span>
      )}

      {/* "What is this?" hover tooltip — plain-English summary from the
          graph payload, no extra network call needed. */}
      {summary && (
        <div
          className={cn(
            "pointer-events-none absolute left-1/2 top-full z-50 mt-2 hidden w-56 -translate-x-1/2",
            "rounded-lg border p-2 text-[10px] leading-snug text-slate-200 shadow-xl",
            "group-hover:block",
          )}
          style={{
            backgroundColor: "#0c1016",
            borderColor: `${accent}55`,
            boxShadow: "0 8px 24px rgba(0,0,0,0.7)",
          }}
          role="tooltip"
        >
          <span
            className="mb-1 block text-[9px] font-semibold uppercase tracking-wide"
            style={{ color: accent }}
          >
            What is this?
          </span>
          {summary}
          <span className="mt-1 block text-[9px] text-slate-500">
            Click for full details
          </span>
        </div>
      )}
      {data.changed && (
        <span
          className="absolute -left-1 -top-1 h-2.5 w-2.5 rounded-full"
          style={{ backgroundColor: "#fbbf24" }}
          title="Recently changed"
        />
      )}
    </div>
  );
});

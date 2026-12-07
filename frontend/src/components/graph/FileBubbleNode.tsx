"use client";

import { memo } from "react";
import { Handle, Position, type NodeProps } from "reactflow";
import { NODE_TYPE_META, type ArchGraphNode } from "@/lib/graphTypes";
import { classifyFile } from "./repoModel";
import { cn } from "@/lib/utils";

export interface FileBubbleData extends ArchGraphNode {
  diameter: number;
  selected?: boolean;
  dimmed?: boolean;
  changed?: boolean;
  relationHighlight?: "selected" | "incoming" | "outgoing" | null;
  context?: string;
}

/**
 * Level 3 (File Bubble) & Level 4 (Symbol Bubble) node.
 *
 * Files render as crisp extension-colored circular bubbles whose diameter scales
 * proportionally with indexed symbol count and connection degree.
 * Symbols (class, function, method, etc.) render as compact structural pills.
 */
export const FileBubbleNode = memo(function FileBubbleNode({
  data,
  selected,
}: NodeProps<FileBubbleData>) {
  const isDimmed = Boolean(data.dimmed && !selected);
  const degree = (data.incoming_count ?? 0) + (data.outgoing_count ?? 0);

  // Level 4: Symbol card/pill inside file internals or symbol view
  if (data.type !== "file" && data.type !== "module") {
    const meta = NODE_TYPE_META[data.type] ?? NODE_TYPE_META.function;
    const accent = meta.color;
    const lineSpan =
      data.start_line != null
        ? data.end_line != null && data.end_line > data.start_line
          ? `L${data.start_line}–${data.end_line}`
          : `L${data.start_line}`
        : null;

    return (
      <div
        className={cn(
          "group relative flex h-full w-full flex-col justify-center gap-0.5 rounded-xl border px-2.5 py-1.5 select-none transition-all duration-150",
          isDimmed ? "opacity-20 saturate-50" : "opacity-100",
        )}
        style={{
          borderColor: selected
            ? "var(--brand-primary)"
            : data.relationHighlight === "incoming"
              ? NODE_TYPE_META.file.color
              : data.relationHighlight === "outgoing"
                ? NODE_TYPE_META.module.color
                : `${accent}4d`,
          background: selected
            ? "var(--brand-soft)"
            : "var(--surface-card)",
          boxShadow: selected ? `0 0 0 2px ${accent}33, 0 10px 24px rgba(15,23,42,0.14)` : "0 2px 8px rgba(15,23,42,0.10)",
        }}
      >
        <Handle type="target" position={Position.Left} style={{ background: accent, width: 5, height: 5, border: "none", opacity: 0.7 }} />
        <Handle type="source" position={Position.Right} style={{ background: accent, width: 5, height: 5, border: "none", opacity: 0.7 }} />

        <div className="flex items-center gap-1.5 min-w-0">
          <span
            className="flex h-4 w-4 shrink-0 items-center justify-center rounded text-[9px] font-bold"
            style={{ backgroundColor: `${accent}22`, color: accent }}
          >
            {meta.icon}
          </span>
          <span className="truncate text-[11px] font-semibold text-slate-900" title={data.qualified_name || data.label}>
            {data.label}
          </span>
        </div>

        <div className="flex items-center justify-between gap-2 text-[9px] font-mono text-slate-500">
          <span style={{ color: `${accent}cc` }}>{meta.label}</span>
          <span>
            {lineSpan ? lineSpan : ""}
            {lineSpan && degree > 0 ? " · " : ""}
            {degree > 0 ? `${degree} links` : ""}
          </span>
        </div>

        {data.is_security_sensitive && (
          <span
            className="absolute -right-1 -top-1 flex h-3.5 w-3.5 items-center justify-center rounded-full bg-rose-500 text-[8px] font-bold text-white"
            title="Security-sensitive symbol"
          >
            !
          </span>
        )}
      </div>
    );
  }

  // Level 3: File Bubble
  const enc = classifyFile(data.file_path, data.language);
  const accent = enc.color;
  const ringColor = selected
    ? "var(--brand-primary)"
    : data.relationHighlight === "incoming"
      ? NODE_TYPE_META.file.color
      : data.relationHighlight === "outgoing"
        ? NODE_TYPE_META.module.color
        : data.changed
          ? "var(--status-warning)"
          : `${accent}66`;

  const showDetailsInside = data.diameter >= 74;

  return (
    <div
      className={cn(
        "group relative flex h-full w-full flex-col items-center justify-center rounded-full border p-1.5 text-center select-none transition-all duration-200",
        isDimmed ? "opacity-20 saturate-50" : "opacity-100",
        data.is_possibly_dead ? "border-dashed" : "border-solid",
      )}
      style={{
        borderColor: ringColor,
        borderWidth: selected || data.relationHighlight ? 2 : 1.25,
        background: selected
          ? "var(--brand-soft)"
          : `radial-gradient(circle at 32% 28%, ${accent}16, #FFFFFF 78%)`,
        boxShadow: selected
          ? "0 0 0 3px rgba(237,27,36,0.14), 0 8px 18px rgba(41,44,49,0.1)"
          : data.relationHighlight === "incoming"
            ? "0 0 0 2px rgba(7,94,232,0.18), 0 8px 20px rgba(41,44,49,0.08)"
            : data.relationHighlight === "outgoing"
              ? "0 0 0 2px rgba(24,189,169,0.18), 0 8px 20px rgba(41,44,49,0.08)"
              : "0 4px 12px rgba(41,44,49,0.08)",
      }}
    >
      <Handle type="target" position={Position.Left} style={{ background: accent, width: 4, height: 4, border: "none", opacity: 0.7 }} />
      <Handle type="source" position={Position.Right} style={{ background: accent, width: 4, height: 4, border: "none", opacity: 0.7 }} />

      {/* Extension badge */}
      <span
        className="rounded-full px-1.5 py-[1px] font-mono text-[8px] font-semibold tracking-wider"
        style={{ backgroundColor: `${accent}24`, color: accent }}
      >
        {enc.badge}
      </span>

      {/* File name */}
      <span
        className="mt-0.5 max-w-[90%] truncate text-[10px] font-medium leading-tight text-slate-900"
        title={data.file_path || data.label}
      >
        {data.label}
      </span>

      {/* Compact metric line */}
      {showDetailsInside && (
        <span className="mt-0.5 font-mono text-[8px] text-slate-400">
          {data.symbol_count > 0 ? `${data.symbol_count}s` : ""}
          {data.symbol_count > 0 && degree > 0 ? "·" : ""}
          {degree > 0 ? `${degree}L` : data.symbol_count === 0 ? "—" : ""}
        </span>
      )}

      {/* Security / Changed badges */}
      {data.is_security_sensitive && (
        <span
          className="absolute -right-0.5 -top-0.5 flex h-3.5 w-3.5 items-center justify-center rounded-full bg-rose-500 text-[8px] font-bold text-white shadow"
          title="Security-sensitive file"
        >
          !
        </span>
      )}
      {data.changed && (
        <span
          className="absolute -left-0.5 -top-0.5 h-2.5 w-2.5 rounded-full bg-amber-400 shadow"
          title="Modified in selected commit"
        />
      )}

      {/* Hover tooltip */}
      <div
        className="pointer-events-none absolute left-1/2 top-full z-50 mt-2 hidden w-56 -translate-x-1/2 rounded-lg border p-2.5 text-left text-[10px] leading-snug text-slate-700 shadow-2xl group-hover:block"
        style={{
          backgroundColor: "var(--surface-card)",
          borderColor: "var(--border-strong)",
          boxShadow: "0 4px 14px rgba(41,44,49,0.14)",
        }}
        role="tooltip"
      >
        <div className="flex items-center justify-between gap-2">
          <span className="font-mono text-[9px] font-semibold" style={{ color: accent }}>
            {enc.label}
          </span>
          <span className="font-mono text-[9px] text-slate-500">
            {data.symbol_count} sym · {degree} links
          </span>
        </div>
        <p className="mt-1 truncate font-mono text-[10px] text-slate-200">
          {data.file_path || data.label}
        </p>
        {data.summary && <p className="mt-1 text-slate-400">{data.summary}</p>}
        <p className="mt-1 text-[9px] text-teal-700">
          Click to inspect · Double-click for classes &amp; functions
        </p>
      </div>
    </div>
  );
});

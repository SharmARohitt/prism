"use client";

import { memo } from "react";
import { Handle, Position, type NodeProps } from "reactflow";
import { ChevronDown, ChevronRight, FolderTree, Maximize2, ShieldAlert } from "lucide-react";
import { cn } from "@/lib/utils";

export interface ModuleBubbleData {
  moduleId: string;
  name: string;
  path: string;
  color: string;
  fileCount: number;
  visibleFileCount: number;
  hiddenFileCount: number;
  symbolCount: number;
  classCount: number;
  functionCount: number;
  methodCount: number;
  incomingCount: number;
  outgoingCount: number;
  isExpanded: boolean;
  isSecuritySensitive: boolean;
  isChanged: boolean;
  languages: string[];
  width: number;
  height: number;
  dimmed?: boolean;
  selected?: boolean;
  onToggleExpand?: (modulePath: string) => void;
  onDrillDown?: (modulePath: string) => void;
}

/**
 * Level 2 — Module / Directory Bubble Container.
 *
 * When expanded, acts as an organic rounded bubble enclosure containing
 * packed file bubbles. When collapsed, renders as a proportional module
 * bubble scaled by contained files and indexed symbols.
 */
export const ModuleBubbleNode = memo(function ModuleBubbleNode({
  data,
  selected,
}: NodeProps<ModuleBubbleData>) {
  const isDimmed = Boolean(data.dimmed && !selected);
  const fnTotal = data.functionCount + data.methodCount;

  if (!data.isExpanded) {
    // Collapsed proportional module bubble
    return (
      <div
        className={cn(
          "group relative flex h-full w-full flex-col items-center justify-center rounded-full border p-3 text-center transition-all duration-200 select-none",
          isDimmed ? "opacity-25 saturate-50" : "opacity-100",
        )}
        style={{
          borderColor: selected ? data.color : `${data.color}55`,
          background: selected
            ? `radial-gradient(circle at 35% 30%, ${data.color}30, rgba(9,13,18,0.94) 75%)`
            : `radial-gradient(circle at 35% 30%, ${data.color}1a, rgba(8,12,17,0.92) 78%)`,
          boxShadow: selected
            ? `0 0 0 2px ${data.color}55, 0 18px 38px rgba(0,0,0,0.65)`
            : `inset 0 1px 0 rgba(255,255,255,0.05), 0 12px 28px rgba(0,0,0,0.45)`,
        }}
      >
        <Handle type="target" position={Position.Left} style={{ opacity: 0 }} />
        <Handle type="source" position={Position.Right} style={{ opacity: 0 }} />

        {data.isSecuritySensitive && (
          <span
            className="absolute right-2 top-2 flex h-4 w-4 items-center justify-center rounded-full bg-rose-500/90 text-white shadow"
            title="Contains security-sensitive code"
          >
            <ShieldAlert className="h-2.5 w-2.5" />
          </span>
        )}

        <span
          className="mb-1 flex h-6 w-6 items-center justify-center rounded-full"
          style={{ backgroundColor: `${data.color}22`, color: data.color }}
        >
          <FolderTree className="h-3.5 w-3.5" />
        </span>

        <span
          className="max-w-full truncate px-1 text-xs font-semibold text-slate-100"
          title={data.path}
        >
          {data.name}
        </span>

        <div className="mt-1 flex flex-wrap items-center justify-center gap-1 text-[9px] font-mono text-slate-400">
          <span>{data.fileCount}f</span>
          <span>·</span>
          <span>{data.symbolCount} sym</span>
        </div>

        {(data.classCount > 0 || fnTotal > 0) && (
          <div className="mt-0.5 text-[9px] font-mono text-slate-500">
            {data.classCount > 0 ? `${data.classCount}c` : ""}
            {data.classCount > 0 && fnTotal > 0 ? " · " : ""}
            {fnTotal > 0 ? `${fnTotal}fn` : ""}
          </div>
        )}

        {data.onToggleExpand && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              data.onToggleExpand?.(data.path);
            }}
            className="nodrag mt-2 inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[9px] font-medium transition-colors hover:brightness-125"
            style={{
              borderColor: `${data.color}55`,
              backgroundColor: `${data.color}18`,
              color: data.color,
            }}
            title="Expand folder to see file bubbles"
          >
            <ChevronRight className="h-2.5 w-2.5" />
            Expand
          </button>
        )}
      </div>
    );
  }

  // Expanded bubble container holding packed files
  return (
    <div
      className={cn(
        "relative h-full w-full rounded-[32px] border transition-all duration-200 select-none",
        isDimmed ? "opacity-30 saturate-50" : "opacity-100",
      )}
      style={{
        borderColor: selected ? data.color : `${data.color}3d`,
        background: `radial-gradient(120% 100% at 25% 15%, ${data.color}14, rgba(8,12,17,0.52) 68%)`,
        boxShadow: selected
          ? `0 0 0 2px ${data.color}44, inset 0 1px 0 rgba(255,255,255,0.06)`
          : "inset 0 1px 0 rgba(255,255,255,0.04), 0 14px 36px rgba(0,0,0,0.35)",
      }}
    >
      <Handle type="target" position={Position.Left} style={{ opacity: 0 }} />
      <Handle type="source" position={Position.Right} style={{ opacity: 0 }} />

      {/* Header bar */}
      <div className="flex items-center gap-1.5 px-4 pt-3">
        <span
          className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md"
          style={{ backgroundColor: `${data.color}20`, color: data.color }}
        >
          <FolderTree className="h-3 w-3" />
        </span>

        <span
          className="min-w-0 truncate text-[11px] font-semibold tracking-wide text-slate-100"
          title={data.path}
        >
          {data.name}
        </span>

        {data.isSecuritySensitive && (
          <span
            className="shrink-0 text-rose-400"
            title="Contains security-sensitive code"
          >
            <ShieldAlert className="h-3 w-3" />
          </span>
        )}

        <div className="ml-auto flex shrink-0 items-center gap-1">
          <span className="rounded-full border border-white/[0.08] bg-black/35 px-1.5 py-0.5 font-mono text-[9px] text-slate-400">
            {data.fileCount}f
            {data.classCount > 0 ? ` · ${data.classCount}c` : ""}
            {fnTotal > 0 ? ` · ${fnTotal}fn` : ""}
          </span>

          {data.hiddenFileCount > 0 && (
            <span
              className="rounded-full border px-1.5 py-0.5 font-mono text-[9px]"
              style={{
                borderColor: `${data.color}44`,
                backgroundColor: `${data.color}18`,
                color: data.color,
              }}
              title={`${data.hiddenFileCount} additional files in this folder — click Focus to inspect all`}
            >
              +{data.hiddenFileCount}
            </span>
          )}

          {data.onDrillDown && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                data.onDrillDown?.(data.path);
              }}
              className="nodrag flex h-5 w-5 items-center justify-center rounded-full border border-white/[0.08] bg-black/35 text-slate-400 transition-colors hover:border-prism-mint/40 hover:text-prism-mint"
              title="Focus on this module"
            >
              <Maximize2 className="h-2.5 w-2.5" />
            </button>
          )}

          {data.onToggleExpand && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                data.onToggleExpand?.(data.path);
              }}
              className="nodrag flex h-5 w-5 items-center justify-center rounded-full border border-white/[0.08] bg-black/35 text-slate-400 transition-colors hover:border-white/25 hover:text-slate-200"
              title="Collapse folder"
            >
              <ChevronDown className="h-3 w-3" />
            </button>
          )}
        </div>
      </div>
    </div>
  );
});

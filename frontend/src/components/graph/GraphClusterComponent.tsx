"use client";

import { memo } from "react";
import type { NodeProps } from "reactflow";
import { FolderTree } from "lucide-react";

export type GraphClusterData = {
  title: string;
  subtitle: string;
  color: string;
  count: number;
  hidden_count: number;
  total: number;
  width: number;
  height: number;
};

/**
 * A titled, tinted region that holds every visible node from one module.
 *
 * Shows the visible count and, when files are hidden, a "+N more" pill so
 * the reviewer knows there is more without being shown all of it at once.
 */
export const GraphClusterComponent = memo(function GraphClusterComponent({
  data,
}: NodeProps<GraphClusterData>) {
  return (
    <div
      className="relative h-full w-full rounded-2xl border border-dashed"
      style={{
        borderColor: `${data.color}3d`,
        background: `linear-gradient(160deg, ${data.color}12, rgba(248,250,252,0.72) 55%)`,
      }}
    >
      <div className="absolute inset-x-0 top-0 flex items-center gap-2 px-3.5 pt-2.5">
        {/* Folder icon */}
        <span
          className="flex h-4 w-4 shrink-0 items-center justify-center rounded"
          style={{ backgroundColor: `${data.color}22`, color: data.color }}
        >
          <FolderTree className="h-2.5 w-2.5" />
        </span>

        {/* Area name */}
        <span
          className="truncate text-[11px] font-semibold tracking-wide"
          style={{ color: data.color }}
          title={data.subtitle}
        >
          {data.title}
        </span>

        {/* Visible count */}
        <span className="ml-auto shrink-0 rounded-full border border-white/5 bg-black/30 px-1.5 py-px text-[9px] text-slate-500">
          {data.count}
        </span>

        {/* "+N more" badge — only shown when files are hidden */}
        {data.hidden_count > 0 && (
          <span
            className="shrink-0 rounded-full px-1.5 py-px text-[9px] font-semibold"
            style={{
              backgroundColor: `${data.color}1a`,
              color: data.color,
              border: `1px solid ${data.color}44`,
            }}
            title={`${data.hidden_count} more ${data.hidden_count === 1 ? "item" : "items"} in this area — the most connected are shown`}
          >
            +{data.hidden_count}
          </span>
        )}
      </div>
    </div>
  );
});

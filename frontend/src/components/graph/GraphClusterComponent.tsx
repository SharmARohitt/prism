"use client";

import { memo } from "react";
import type { NodeProps } from "reactflow";
import { FolderTree } from "lucide-react";

export type GraphClusterData = {
  title: string;
  subtitle: string;
  color: string;
  count: number;
  width: number;
  height: number;
};

/**
 * A titled, tinted region that holds every node from one module.
 * This is the Mermaid-style "subgraph": you can see the areas of the project
 * before reading a single line of the graph.
 */
export const GraphClusterComponent = memo(function GraphClusterComponent({
  data,
}: NodeProps<GraphClusterData>) {
  return (
    <div
      className="relative h-full w-full rounded-2xl border border-dashed"
      style={{
        borderColor: `${data.color}3d`,
        background: `linear-gradient(160deg, ${data.color}0f, rgba(8,12,17,0.35) 55%)`,
      }}
    >
      <div className="absolute inset-x-0 top-0 flex items-center gap-2 px-3.5 pt-2.5">
        <span
          className="flex h-4 w-4 shrink-0 items-center justify-center rounded"
          style={{ backgroundColor: `${data.color}22`, color: data.color }}
        >
          <FolderTree className="h-2.5 w-2.5" />
        </span>
        <span
          className="truncate text-[11px] font-semibold tracking-wide"
          style={{ color: data.color }}
          title={data.subtitle}
        >
          {data.title}
        </span>
        <span className="ml-auto shrink-0 rounded-full border border-white/5 bg-black/30 px-1.5 py-px text-[9px] text-slate-500">
          {data.count}
        </span>
      </div>
    </div>
  );
});

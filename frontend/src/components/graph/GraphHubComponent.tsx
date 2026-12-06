"use client";

import { memo } from "react";
import { Handle, Position, type NodeProps } from "reactflow";
import { Boxes, GitBranch, FileCode2 } from "lucide-react";

export type GraphHubData = {
  name: string;
  areas: number;
  symbols: number;
  files: number;
  links: number;
};

/**
 * The centre of the module view: the project itself.
 * Modules radiate from here, so the picture reads "one project, these parts".
 */
export const GraphHubComponent = memo(function GraphHubComponent({
  data,
}: NodeProps<GraphHubData>) {
  return (
    <div className="relative flex h-full w-full flex-col justify-center overflow-hidden rounded-2xl border border-teal-300 bg-white px-5 py-4 shadow-[0_12px_28px_rgba(15,23,42,0.12)]">
      <Handle
        type="target"
        position={Position.Top}
        style={{ background: "#2dd4bf", width: 6, height: 6, border: "none", opacity: 0.8 }}
      />
      <Handle
        type="source"
        position={Position.Bottom}
        style={{ background: "#2dd4bf", width: 6, height: 6, border: "none", opacity: 0.8 }}
      />
      <span className="prism-hub-pulse pointer-events-none absolute -inset-8 rounded-full bg-teal-400/10 blur-2xl" />
      <div className="relative flex items-center gap-2">
        <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-teal-400/15 text-teal-300">
          <Boxes className="h-4 w-4" />
        </span>
        <div className="min-w-0">
          <p className="text-[9px] uppercase tracking-[0.18em] text-teal-300/70">
            Project
          </p>
          <p className="truncate text-sm font-semibold text-slate-900" title={data.name}>
            {data.name}
          </p>
        </div>
      </div>

      <div className="relative mt-3 grid grid-cols-3 gap-2 text-center">
        <div>
          <p className="text-base font-semibold tabular-nums text-teal-300">{data.areas}</p>
          <p className="text-[9px] uppercase tracking-wide text-slate-500">Areas</p>
        </div>
        <div>
          <p className="flex items-center justify-center gap-1 text-base font-semibold tabular-nums text-slate-200">
            <GitBranch className="h-3 w-3 text-slate-500" />
            {data.links}
          </p>
          <p className="text-[9px] uppercase tracking-wide text-slate-500">Links</p>
        </div>
        <div>
          <p className="flex items-center justify-center gap-1 text-base font-semibold tabular-nums text-slate-200">
            <FileCode2 className="h-3 w-3 text-slate-500" />
            {data.files}
          </p>
          <p className="text-[9px] uppercase tracking-wide text-slate-500">Files</p>
        </div>
      </div>

      <p className="relative mt-2 text-center text-[9px] text-slate-500">
        {data.symbols.toLocaleString()} named parts in total
      </p>
    </div>
  );
});

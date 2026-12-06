"use client";

import { useState } from "react";
import { ChevronUp, Info } from "lucide-react";
import { NODE_TYPE_META, EDGE_TYPE_META, EVIDENCE_META } from "@/lib/graphTypes";

/**
 * Scrollable, always-accessible legend panel.
 * Collapses to a small icon so it never covers the map until opened.
 */
export function GraphLegend() {
  const [open, setOpen] = useState(false);

  if (!open) {
    return (
      <button
        onClick={() => setOpen(true)}
        title="Show legend"
        className="flex h-7 w-7 items-center justify-center rounded-full border backdrop-blur-sm transition-colors hover:border-teal-400/40"
        style={{ backgroundColor: "rgba(255,255,255,0.96)", borderColor: "#CBD5E1" }}
      >
        <Info className="h-3.5 w-3.5 text-teal-400" />
      </button>
    );
  }

  return (
    <div
      className="rounded-lg border overflow-hidden flex flex-col backdrop-blur-sm"
      style={{
      backgroundColor: "rgba(255,255,255,0.97)",
      borderColor: "#CBD5E1",
        maxHeight: 340,
        width: 176,
        transition: "max-height 0.2s ease",
      }}
    >
      {/* Header — click to collapse */}
      <button
        onClick={() => setOpen(false)}
        className="flex items-center justify-between w-full px-3 py-2 text-xs text-slate-700 hover:text-slate-900 transition-colors shrink-0 border-b"
        style={{ borderColor: "#E2E8F0" }}
      >
        <span className="font-semibold flex items-center gap-1.5">
          <Info className="h-3 w-3 text-teal-400" />
          Legend
        </span>
        <ChevronUp className="h-3 w-3" />
      </button>

      {/* Scrollable content area */}
      {open && (
        <div
          className="px-3 py-2.5 space-y-2.5 overflow-y-auto no-scrollbar"
          style={{ scrollbarWidth: "thin" }}
        >
          {/* Bubble Sizing Strategy */}
          <div>
            <p className="text-[9px] uppercase tracking-wider text-slate-500 mb-1.5 font-semibold">
              Sizing Strategy
            </p>
            <p className="text-[10px] leading-relaxed text-slate-600">
              Module size reflects file &amp; symbol volume. File bubble diameter scales with
              √(indexed symbols) + connection count.
            </p>
          </div>

          {/* File Categories */}
          <div className="border-t pt-2" style={{ borderColor: "#111418" }}>
            <p className="text-[9px] uppercase tracking-wider text-slate-600 mb-1.5 font-semibold">
              File Types
            </p>
            <div className="space-y-1">
              {(
                [
                  { label: "Python (.py)", color: "#38bdf8" },
                  { label: "TypeScript (.ts)", color: "#60a5fa" },
                  { label: "React / UI (.tsx/.jsx)", color: "#5eead4" },
                  { label: "JavaScript (.js)", color: "#fbbf24" },
                  { label: "Tests", color: "#84cc16" },
                  { label: "Config / JSON / YAML", color: "#a78bfa" },
                  { label: "Database / SQL", color: "#fb923c" },
                ] as const
              ).map((item) => (
                <div key={item.label} className="flex items-center gap-2">
                  <span
                    className="h-2.5 w-2.5 rounded-full shrink-0 border"
                    style={{ backgroundColor: `${item.color}33`, borderColor: item.color }}
                  />
                  <span className="text-[11px] text-slate-400">{item.label}</span>
                </div>
              ))}
            </div>
          </div>

          {/* Node Types */}
          <div className="border-t pt-2" style={{ borderColor: "#111418" }}>
            <p className="text-[9px] uppercase tracking-wider text-slate-600 mb-1.5 font-semibold">
              Symbol Types
            </p>
            <div className="space-y-1">
              {(
                [
                  "module",
                  "file",
                  "class",
                  "function",
                  "method",
                  "interface",
                  "endpoint",
                  "database_model",
                  "service",
                  "test",
                  "config",
                ] as const
              ).map((type) => {
                const m = NODE_TYPE_META[type];
                return (
                  <div key={type} className="flex items-center gap-2">
                    <span
                      className="text-[10px] w-4 h-4 flex items-center justify-center rounded shrink-0"
                      style={{ backgroundColor: `${m.color}20`, color: m.color }}
                    >
                      {m.icon}
                    </span>
                    <span className="text-[11px] text-slate-400">{m.label}</span>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="border-t pt-2" style={{ borderColor: "#111418" }}>
            <p className="text-[9px] uppercase tracking-wider text-slate-600 mb-1.5 font-semibold">
              Relationship Types
            </p>
            <div className="space-y-1">
              {(
                [
                  "contains",
                  "imports",
                  "calls",
                  "references",
                  "depends_on",
                  "exposes_api",
                  "tested_by",
                  "affected_by",
                  "protected_by",
                  "reads_from",
                  "writes_to",
                ] as const
              ).map((type) => {
                const m = EDGE_TYPE_META[type];
                return (
                  <div key={type} className="flex items-center gap-2">
                    <div
                      className="w-5 shrink-0"
                      style={{
                        borderTop: m.dashed
                          ? `1.5px dashed ${m.color}`
                          : `1.5px solid ${m.color}`,
                      }}
                    />
                    <span className="text-[11px] text-slate-400">{m.label}</span>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="border-t pt-2" style={{ borderColor: "#111418" }}>
            <p className="text-[9px] uppercase tracking-wider text-slate-600 mb-1.5 font-semibold">
              Evidence Quality
            </p>
            <div className="space-y-1">
              {(
                Object.entries(EVIDENCE_META) as [
                  string,
                  { label: string; color: string },
                ][]
              ).map(([key, m]) => (
                <div key={key} className="flex items-center gap-2">
                  <div
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ backgroundColor: m.color }}
                  />
                  <span className="text-[11px] text-slate-400">{m.label}</span>
                </div>
              ))}
            </div>
          </div>

          <div className="border-t pt-2" style={{ borderColor: "#111418" }}>
            <p className="text-[9px] uppercase tracking-wider text-slate-600 mb-1.5 font-semibold">
              Indicators
            </p>
            <div className="space-y-1.5">
              <div className="flex items-center gap-2">
                <div className="w-2 h-2 rounded-full bg-red-400 shrink-0" />
                <span className="text-[11px] text-slate-400">Security-sensitive</span>
              </div>
              <div className="flex items-center gap-2">
                <div className="w-2 h-2 rounded-full bg-amber-400 shrink-0" />
                <span className="text-[11px] text-slate-400">Recently changed</span>
              </div>
              <div className="flex items-center gap-2">
                <div
                  className="w-3 h-3 rounded shrink-0 border border-dashed"
                  style={{ borderColor: "#475569", backgroundColor: "#0c0f14" }}
                />
                <span className="text-[11px] text-slate-400">Possibly dead code</span>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

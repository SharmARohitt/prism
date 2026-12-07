"use client";

import { useState } from "react";
import {
  Boxes,
  ChevronDown,
  ChevronUp,
  Code2,
  FileCode2,
  FolderTree,
  GitFork,
  Layers,
  Link2,
  ShieldAlert,
} from "lucide-react";
import { Card, CardContent } from "@/components/ui/card";
import { formatBytes } from "@/lib/utils";
import type { RepoInsightsSummary } from "./repoModel";

interface RepoInsightsPanelProps {
  insights: RepoInsightsSummary | null;
  loading: boolean;
  onFocusModule?: (modulePath: string) => void;
  onSelectFile?: (fileId: string) => void;
}

/**
 * Compact Level 1 Repository Statistics & Composition Panel.
 *
 * Displays only verified indexed counts and explicitly distinguishes
 * partial/sampled symbol counts or unavailable size metrics from zero.
 */
export function RepoInsightsPanel({
  insights,
  loading,
  onFocusModule,
  onSelectFile,
}: RepoInsightsPanelProps) {
  const [expanded, setExpanded] = useState(false);

  if (loading && !insights) {
    return (
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {[0, 1, 2, 3, 4, 5].map((i) => (
          <div key={i} className="prism-surface h-[74px] animate-pulse" />
        ))}
      </div>
    );
  }

  if (!insights) return null;

  const hasSymbolIndex = insights.totalSymbols > 0;
  const classText = !hasSymbolIndex
    ? "Unavailable"
    : insights.symbolCountsPartial
      ? `${insights.classCount.toLocaleString()}+`
      : insights.classCount.toLocaleString();
  const fnMethodTotal = insights.functionCount + insights.methodCount;
  const fnText = !hasSymbolIndex
    ? "Unavailable"
    : insights.symbolCountsPartial
      ? `${fnMethodTotal.toLocaleString()}+`
      : fnMethodTotal.toLocaleString();

  const totalCategorized =
    insights.sourceFileCount + insights.testFileCount + insights.configDocsCount;
  const testPct =
    totalCategorized > 0 ? Math.round((insights.testFileCount / totalCategorized) * 100) : 0;
  const sourcePct =
    totalCategorized > 0 ? Math.round((insights.sourceFileCount / totalCategorized) * 100) : 0;

  return (
    <Card className="overflow-hidden">
      <CardContent className="space-y-3 p-4">
        {/* Level 1 Key Repository Metrics */}
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
          <StatTile
            icon={<FileCode2 className="h-3.5 w-3.5 text-sky-300" />}
            label="Files"
            value={insights.totalFiles.toLocaleString()}
            hint={
              insights.sourceBytes !== null
                ? formatBytes(insights.sourceBytes)
                : "Size unavailable"
            }
          />
          <StatTile
            icon={<FolderTree className="h-3.5 w-3.5 text-emerald-300" />}
            label="Directories"
            value={insights.totalDirectories.toLocaleString()}
            hint="Indexed modules"
          />
          <StatTile
            icon={<Boxes className="h-3.5 w-3.5 text-purple-300" />}
            label="Classes"
            value={classText}
            hint={
              !hasSymbolIndex
                ? "No parsed symbols"
                : insights.symbolCountsPartial
                  ? `In top ${insights.symbolSampleSize.toLocaleString()} symbols`
                  : `${insights.interfaceCount} interfaces`
            }
          />
          <StatTile
            icon={<Code2 className="h-3.5 w-3.5 text-prism-mint" />}
            label="Functions & methods"
            value={fnText}
            hint={
              !hasSymbolIndex
                ? "No parsed symbols"
                : `${insights.functionCount} fn · ${insights.methodCount} methods`
            }
          />
          <StatTile
            icon={<Layers className="h-3.5 w-3.5 text-cyan-300" />}
            label="Indexed symbols"
            value={insights.totalSymbols.toLocaleString()}
            hint={
              insights.endpointCount > 0
                ? `${insights.endpointCount} endpoints`
                : "Parsed entities"
            }
          />
          <StatTile
            icon={<Link2 className="h-3.5 w-3.5 text-amber-300" />}
            label="Relationships"
            value={insights.totalRelationships.toLocaleString()}
            hint={
              insights.availableRelationTypes.length > 0
                ? `${insights.availableRelationTypes.length} relation types`
                : "Static edges"
            }
          />
        </div>

        {/* File Type Distribution Bar & Toggle */}
        <div className="flex flex-col gap-2 border-t border-white/[0.06] pt-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
              <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-slate-400">
                Composition
              </span>
              {totalCategorized > 0 && (
                <span className="text-[11px] text-slate-400">
                  {sourcePct}% source ({insights.sourceFileCount}) · {testPct}% tests (
                  {insights.testFileCount}) · {insights.configDocsCount} config/docs
                </span>
              )}
            </div>
            {insights.categoryDistribution.length > 0 && (
              <div className="flex h-2 w-full overflow-hidden rounded-full bg-white/[0.05]">
                {insights.categoryDistribution.map((item) => (
                  <div
                    key={item.category}
                    style={{
                      width: `${Math.max(item.percentage, 1)}%`,
                      backgroundColor: item.color,
                    }}
                    title={`${item.label}: ${item.count} files (${item.percentage}%)`}
                  />
                ))}
              </div>
            )}
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              {insights.categoryDistribution.slice(0, 7).map((item) => (
                <span
                  key={item.category}
                  className="inline-flex items-center gap-1.5 text-[10px] text-slate-400"
                >
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: item.color }}
                  />
                  <span>{item.label}</span>
                  <span className="font-mono text-slate-500">
                    {item.count} ({item.percentage}%)
                  </span>
                </span>
              ))}
            </div>
          </div>

          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="inline-flex shrink-0 items-center gap-1.5 self-start rounded-full border border-white/10 bg-white/[0.03] px-3 py-1.5 text-[11px] text-slate-300 transition-colors hover:border-prism-mint/40 hover:text-prism-mint sm:self-center"
          >
            {expanded ? "Hide hotspots" : "Modules & hotspots"}
            {expanded ? (
              <ChevronUp className="h-3.5 w-3.5" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" />
            )}
          </button>
        </div>

        {/* Expandable Hotspots: Largest Modules, Most Connected, Most Symbol-Dense */}
        {expanded && (
          <div className="grid gap-3 border-t border-white/[0.06] pt-3 md:grid-cols-3">
            <HotspotList
              title="Largest modules"
              emptyLabel="No directory modules indexed."
              items={insights.largestModules.slice(0, 5).map((m) => ({
                id: m.path,
                label: m.path === "(project root)" ? "Project root" : m.path,
                metric: `${m.fileCount} files · ${m.symbolCount} sym`,
                color: m.dominantColor,
                security: m.isSecuritySensitive,
                onClick: onFocusModule ? () => onFocusModule(m.path) : undefined,
              }))}
            />
            <HotspotList
              title="Most connected files"
              emptyLabel="No cross-file links detected."
              items={insights.mostConnectedFiles.slice(0, 5).map((f) => ({
                id: f.id,
                label: f.file_path || f.label,
                metric: `${f.incoming_count} in · ${f.outgoing_count} out`,
                color: "var(--accent-blue)",
                security: f.is_security_sensitive,
                onClick: onSelectFile ? () => onSelectFile(f.id) : undefined,
              }))}
            />
            <HotspotList
              title="Most symbol-dense files"
              emptyLabel="No parsed symbols in files."
              items={insights.mostSymbolDenseFiles.slice(0, 5).map((f) => ({
                id: f.id,
                label: f.file_path || f.label,
                metric: `${f.symbol_count} symbols`,
                color: "var(--accent-teal)",
                security: f.is_security_sensitive,
                onClick: onSelectFile ? () => onSelectFile(f.id) : undefined,
              }))}
            />
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function StatTile({
  icon,
  label,
  value,
  hint,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  hint: string;
}) {
  return (
    <div className="prism-surface-soft px-3 py-2.5">
      <div className="flex items-center gap-1.5 text-[10px] font-mono uppercase tracking-[0.12em] text-slate-400">
        {icon}
        <span className="truncate">{label}</span>
      </div>
      <div className="mt-1 text-lg font-semibold tabular-nums text-slate-100">{value}</div>
      <div className="truncate text-[10px] text-slate-500">{hint}</div>
    </div>
  );
}

function HotspotList({
  title,
  emptyLabel,
  items,
}: {
  title: string;
  emptyLabel: string;
  items: Array<{
    id: string;
    label: string;
    metric: string;
    color: string;
    security: boolean;
    onClick?: () => void;
  }>;
}) {
  return (
    <div className="rounded-lg border border-white/[0.06] bg-black/20 p-3">
      <p className="mb-2 flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-slate-400">
        <GitFork className="h-3 w-3 text-prism-mint" />
        {title}
      </p>
      {items.length === 0 ? (
        <p className="text-[11px] text-slate-500">{emptyLabel}</p>
      ) : (
        <ul className="space-y-1">
          {items.map((item) => (
            <li key={item.id}>
              <button
                type="button"
                onClick={item.onClick}
                disabled={!item.onClick}
                className="flex w-full items-center justify-between gap-2 rounded px-1.5 py-1 text-left transition-colors hover:bg-white/[0.04] disabled:cursor-default"
              >
                <span className="flex min-w-0 items-center gap-1.5">
                  <span
                    className="h-1.5 w-1.5 shrink-0 rounded-full"
                    style={{ backgroundColor: item.color }}
                  />
                  <span className="truncate font-mono text-[11px] text-slate-200" title={item.label}>
                    {item.label}
                  </span>
                  {item.security && (
                    <ShieldAlert className="h-3 w-3 shrink-0 text-rose-400" />
                  )}
                </span>
                <span className="shrink-0 font-mono text-[10px] text-slate-400">
                  {item.metric}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

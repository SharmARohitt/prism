"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Boxes,
  CheckCircle2,
  Eye,
  EyeOff,
  FileCode2,
  Folder,
  Info,
  Loader2,
  Package,
  ShieldQuestion,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import type {
  UnusedComponentsResponse,
  UnusedFinding,
  UsageComponentType,
  UsageConfidence,
} from "@/lib/graphTypes";
import { buildCommitSourceHref, canOpenSourcePath } from "@/lib/sourceLinks";
import { cn } from "@/lib/utils";

type TypeFilter = "all" | "file" | "module" | "function" | "method" | "class" | "dependency";
type ConfidenceFilter = "all" | "high" | "medium" | "low";

const TYPE_FILTERS: Array<{ value: TypeFilter; label: string }> = [
  { value: "all", label: "All" },
  { value: "file", label: "Files" },
  { value: "module", label: "Modules" },
  { value: "function", label: "Functions" },
  { value: "method", label: "Methods" },
  { value: "class", label: "Classes" },
  { value: "dependency", label: "Dependencies" },
];

const CONFIDENCE_FILTERS: Array<{ value: ConfidenceFilter; label: string }> = [
  { value: "all", label: "Any confidence" },
  { value: "high", label: "High" },
  { value: "medium", label: "Medium" },
  { value: "low", label: "Low" },
];

const CONFIDENCE_STYLES: Record<UsageConfidence, { color: string; background: string; label: string }> = {
  high: { color: "var(--status-critical)", background: "var(--brand-soft)", label: "High" },
  medium: { color: "var(--status-warning-ink)", background: "var(--status-warning-bg)", label: "Medium" },
  low: { color: "var(--status-info)", background: "var(--status-info-bg)", label: "Low" },
};

const TYPE_ICONS: Record<UsageComponentType, string> = {
  file: "📄",
  module: "📁",
  function: "ƒ",
  method: "m",
  class: "C",
  interface: "I",
  variable: "v",
  dependency: "📦",
};

/**
 * Unused & Potentially Orphaned Components.
 *
 * Deterministic, evidence-backed companion to the architecture map: which
 * files, modules, functions and classes have no detected incoming usage in
 * this exact snapshot. Never claims code is dead — every finding is a
 * review lead with stated confidence and limitations.
 */
export function UnusedComponents({
  repoId,
  branch,
  commitSha,
}: {
  repoId: string;
  branch?: string;
  commitSha?: string;
}) {
  const scopeKey = JSON.stringify([repoId, branch, commitSha]);
  const requestRef = useRef(0);
  const scopeRef = useRef(scopeKey);
  scopeRef.current = scopeKey;
  const [state, setState] = useState<{
    key: string;
    data: UnusedComponentsResponse;
  } | null>(null);
  const [status, setStatus] = useState<{ key: string; loading: boolean; error: string | null }>({
    key: scopeKey,
    loading: Boolean(branch),
    error: null,
  });
  const [typeFilter, setTypeFilter] = useState<TypeFilter>("all");
  const [confidenceFilter, setConfidenceFilter] = useState<ConfidenceFilter>("all");
  const [expanded, setExpanded] = useState<string | null>(null);

  const data = state?.key === scopeKey ? state.data : null;
  const loading = Boolean(branch) && (status.key !== scopeKey || status.loading);
  const error = status.key === scopeKey ? status.error : null;

  useEffect(() => {
    const requestId = ++requestRef.current;
    if (!branch) {
      setState(null);
      setStatus({ key: scopeKey, loading: false, error: null });
      return;
    }
    setState(null);
    setStatus({ key: scopeKey, loading: true, error: null });
    api
      .getUnusedComponents(repoId, { branch, commitSha })
      .then((response) => {
        if (requestId !== requestRef.current || scopeKey !== scopeRef.current) return;
        setState({ key: scopeKey, data: response });
        setStatus({ key: scopeKey, loading: false, error: null });
      })
      .catch((e) => {
        if (requestId !== requestRef.current || scopeKey !== scopeRef.current) return;
        setStatus({
          key: scopeKey,
          loading: false,
          error: e instanceof Error ? e.message : "Could not load unused-component analysis",
        });
      });
    return () => {
      requestRef.current += 1;
    };
  }, [repoId, branch, commitSha, scopeKey]);

  const findings = data?.findings ?? [];
  const filtered = useMemo(
    () =>
      findings
        .map((finding, index) => ({ finding, index }))
        .filter(
          ({ finding }) =>
            (typeFilter === "all" || finding.component_type === typeFilter) &&
            (confidenceFilter === "all" || finding.confidence === confidenceFilter),
        ),
    [findings, typeFilter, confidenceFilter],
  );

  const snapshotSha = commitSha || data?.snapshot?.commit_sha || null;

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center gap-2">
          <ShieldQuestion className="h-4 w-4 text-amber-300" />
          Unused & Potentially Orphaned Components
        </CardTitle>
        <p className="mt-1 text-xs text-prism-text-muted">
          Deterministic analysis of the same snapshot shown in the map. No component here is
          proven dead — every finding is a review lead with evidence and stated limits.
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading && (
          <p className="flex items-center gap-2 text-xs text-prism-text-muted">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            Analyzing usage and reachability for this snapshot…
          </p>
        )}

        {!branch && !loading && (
          <p className="text-xs leading-relaxed text-prism-text-muted">
            Choose an accessible branch to see which components may be unused in that snapshot.
          </p>
        )}

        {error && (
          <p className="flex items-start gap-2 text-xs text-prism-danger">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            {error}
          </p>
        )}

        {data && !loading && (
          <>
            {/* Summary strip */}
            <div className="flex flex-wrap gap-2">
              <SummaryChip icon={<FileCode2 className="h-3.5 w-3.5" />} label="Files scanned" value={data.summary.files_scanned} />
              <SummaryChip icon={<Boxes className="h-3.5 w-3.5" />} label="Symbols indexed" value={data.summary.symbols_indexed} />
              <SummaryChip icon={<Eye className="h-3.5 w-3.5" />} label="Reachable from entries" value={data.reachable_files ?? 0} />
              <SummaryChip icon={<EyeOff className="h-3.5 w-3.5" />} label="Unused files" value={data.summary.unused_files} tone="warn" />
              <SummaryChip icon={<Package className="h-3.5 w-3.5" />} label="Unused symbols" value={data.summary.unused_symbols} tone="warn" />
              <SummaryChip icon={<Folder className="h-3.5 w-3.5" />} label="Orphaned modules" value={data.summary.orphaned_modules} tone="warn" />
              <SummaryChip icon={<CheckCircle2 className="h-3.5 w-3.5" />} label="High confidence" value={data.summary.high_confidence} tone="strong" />
              {data.cached && (
                <Badge variant="outline" className="text-[9px] text-slate-500">
                  cached result
                </Badge>
              )}
            </div>

            {(data.status === "no_snapshot" || data.analysis_status === "incomplete") && (
              <p className="flex items-start gap-2 rounded-lg border border-amber-500/20 bg-amber-500/[0.04] px-3 py-2 text-xs text-amber-300">
                <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                {data.message ??
                  "Analysis is incomplete for this snapshot (stale analyzer or insufficient graph data), so findings carry reduced confidence."}
              </p>
            )}

            {/* Filters */}
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex flex-wrap gap-1">
                {TYPE_FILTERS.map((filter) => (
                  <button
                    key={filter.value}
                    onClick={() => setTypeFilter(filter.value)}
                    className={cn(
                      "rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors",
                      typeFilter === filter.value
                        ? "border-prism-mint/50 bg-prism-mint/10 text-prism-mint"
                        : "border-white/10 bg-black/15 text-slate-400 hover:text-slate-200",
                    )}
                  >
                    {filter.label}
                  </button>
                ))}
              </div>
              <select
                value={confidenceFilter}
                onChange={(e) => setConfidenceFilter(e.target.value as ConfidenceFilter)}
                className="h-7 rounded-md border border-white/10 bg-black/25 px-2 text-[11px] text-slate-300 outline-none focus:border-prism-mint/50"
              >
                {CONFIDENCE_FILTERS.map((f) => (
                  <option key={f.value} value={f.value}>
                    {f.label}
                  </option>
                ))}
              </select>
              <span className="ml-auto text-[10px] text-slate-600">
                {filtered.length} of {findings.length} finding{findings.length === 1 ? "" : "s"}
              </span>
            </div>

            {/* Empty states */}
            {findings.length === 0 && (
              <div className="rounded-xl border border-emerald-500/20 bg-emerald-500/[0.03] p-4">
                <p className="flex items-center gap-2 text-xs text-emerald-300">
                  <CheckCircle2 className="h-4 w-4" />
                  No potentially unused components detected in this snapshot.
                </p>
                <p className="mt-1.5 text-[11px] leading-relaxed text-slate-500">
                  Every indexed file and symbol is either reachable from a recognized entry
                  point, referenced by other code, or excluded from judgement (tests,
                  configuration, framework entry files).
                </p>
              </div>
            )}

            {findings.length > 0 && filtered.length === 0 && (
              <p className="rounded-lg border border-white/[0.07] bg-black/15 px-3 py-2 text-xs text-slate-500">
                No findings match the selected filters.
              </p>
            )}

            {/* Findings table */}
            {filtered.length > 0 && (
              <div className="overflow-hidden rounded-xl border border-white/[0.07]">
                <table className="w-full text-left text-[11px]">
                  <thead>
                    <tr className="border-b border-white/[0.07] bg-black/25 text-[10px] uppercase tracking-wide text-slate-500">
                      <th className="px-3 py-2 font-medium">Component</th>
                      <th className="px-2 py-2 font-medium">Type</th>
                      <th className="hidden px-2 py-2 font-medium md:table-cell">File</th>
                      <th className="px-2 py-2 font-medium">Confidence</th>
                      <th className="hidden px-2 py-2 font-medium sm:table-cell">Refs in</th>
                      <th className="hidden px-2 py-2 font-medium sm:table-cell">Reachable</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.slice(0, 100).map(({ finding, index }) => {
                      const findingKey = `${finding.component}:${finding.component_type}:${finding.file_path ?? ""}:${index}`;
                      return (
                        <FindingRow
                          key={findingKey}
                          finding={finding}
                          repoId={repoId}
                          snapshotSha={snapshotSha}
                          branch={branch}
                          expanded={expanded === findingKey}
                          onToggle={() =>
                            setExpanded(expanded === findingKey ? null : findingKey)
                          }
                        />
                      );
                    })}
                  </tbody>
                </table>
                {filtered.length > 100 && (
                  <p className="border-t border-white/[0.07] bg-black/15 px-3 py-1.5 text-[10px] text-slate-600">
                    Showing first 100 findings of {filtered.length}. Refine the filters to narrow the list.
                  </p>
                )}
              </div>
            )}

            {/* Global limitations */}
            {(data.limitations ?? []).length > 0 && findings.length > 0 && (
              <details className="rounded-lg border border-white/[0.07] bg-black/15 px-3 py-2">
                <summary className="cursor-pointer text-[11px] text-slate-400">
                  How this analysis works, and what it cannot prove
                </summary>
                <ul className="mt-2 space-y-1">
                  {data.limitations.map((limitation, i) => (
                    <li key={i} className="text-[10px] leading-relaxed text-slate-500">
                      • {limitation}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function SummaryChip({
  icon,
  label,
  value,
  tone = "neutral",
}: {
  icon: React.ReactNode;
  label: string;
  value: number;
  tone?: "neutral" | "warn" | "strong";
}) {
  const color =
    tone === "warn" ? "var(--status-warning)" : tone === "strong" ? "var(--status-critical)" : "var(--accent-teal)";
  return (
    <div className="flex items-center gap-2 rounded-lg border border-white/[0.07] bg-black/20 px-3 py-1.5">
      <span style={{ color }}>{icon}</span>
      <span className="text-lg font-semibold tabular-nums text-slate-200">{value}</span>
      <span className="text-[10px] text-slate-500">{label}</span>
    </div>
  );
}

function FindingRow({
  finding,
  repoId,
  snapshotSha,
  branch,
  expanded,
  onToggle,
}: {
  finding: UnusedFinding;
  repoId: string;
  snapshotSha: string | null;
  branch?: string;
  expanded: boolean;
  onToggle: () => void;
}) {
  const confidence = CONFIDENCE_STYLES[finding.confidence];
  const sourceHref =
    snapshotSha &&
    canOpenSourcePath(finding.file_path, finding.component_type === "file" ? "file" : finding.component_type)
      ? buildCommitSourceHref({
          repoId,
          commitSha: snapshotSha,
          filePath: finding.file_path!,
          branch,
          start: finding.start_line ?? undefined,
          end: finding.end_line ?? undefined,
          nodeType: "file",
        })
      : null;

  return (
    <>
      <tr
        className="cursor-pointer border-b border-white/[0.05] transition-colors last:border-0 hover:bg-white/[0.03]"
        onClick={onToggle}
      >
        <td className="max-w-[260px] px-3 py-2">
          <div className="flex items-center gap-2">
            <span className="text-[11px]">{TYPE_ICONS[finding.component_type] ?? "?"}</span>
            <span className="truncate font-medium text-slate-200">{finding.name}</span>
            {finding.category === "test_only_symbol" && (
              <Badge className="bg-sky-500/10 px-1 text-[8px] text-sky-300">tests only</Badge>
            )}
          </div>
        </td>
        <td className="px-2 py-2 capitalize text-slate-400">{finding.component_type}</td>
        <td className="hidden max-w-[220px] px-2 py-2 md:table-cell">
          <span className="truncate font-mono text-[10px] text-slate-500" title={finding.file_path ?? ""}>
            {finding.file_path ?? "—"}
          </span>
        </td>
        <td className="px-2 py-2">
          <span
            className="rounded px-1.5 py-0.5 text-[10px] font-medium"
            style={{ backgroundColor: confidence.background, color: confidence.color }}
          >
            {confidence.label}
          </span>
        </td>
        <td className="hidden px-2 py-2 text-center tabular-nums text-slate-400 sm:table-cell">
          {finding.incoming_references}
        </td>
        <td className="hidden px-2 py-2 sm:table-cell">
          {finding.reachable_from_entry ? (
            <span className="text-[10px] text-emerald-400">yes</span>
          ) : (
            <span className="text-[10px] text-amber-400">no</span>
          )}
        </td>
      </tr>
      {expanded && (
        <tr className="border-b border-white/[0.05] bg-black/25">
          <td colSpan={6} className="px-4 py-3">
            <p className="text-[11px] leading-relaxed text-slate-300">{finding.reason}</p>
            {sourceHref && (
              <Link
                href={sourceHref}
                className="mt-2 inline-flex items-center gap-1 text-[11px] text-prism-mint hover:text-prism-mint/80"
              >
                Open source at this snapshot
              </Link>
            )}
            {finding.start_line != null && (
              <span className="ml-3 text-[10px] text-slate-600">
                lines {finding.start_line}–{finding.end_line}
              </span>
            )}
            {finding.evidence.length > 0 && (
              <ul className="mt-2 space-y-0.5">
                {finding.evidence.map((item, i) => (
                  <li key={i} className="text-[10px] text-slate-500">
                    <span className="text-teal-600">●</span> {item}
                  </li>
                ))}
              </ul>
            )}
            {finding.limitations.length > 0 && (
              <p className="mt-2 text-[10px] leading-relaxed text-amber-300/70">
                Possible false positive: {finding.limitations.join(" ")}
              </p>
            )}
            <p className="mt-2 text-[9px] font-mono text-slate-600">
              {finding.analyzer} · snapshot {finding.commit_sha?.slice(0, 10) ?? "—"}
            </p>
          </td>
        </tr>
      )}
    </>
  );
}

"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  X,
  FileCode,
  Shield,
  GitCommit,
  ArrowDownLeft,
  ArrowUpRight,
  AlertTriangle,
  Info,
  ChevronRight,
  Loader2,
  Link2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { api } from "@/lib/api";
import type { ArchGraphNode, NodeDetails, NodeRelationship } from "@/lib/graphTypes";
import { NODE_TYPE_META, EDGE_TYPE_META, EVIDENCE_META } from "@/lib/graphTypes";
import { buildCommitSourceHref, canOpenSourcePath, normalizeSourceRange } from "@/lib/sourceLinks";
import { cn } from "@/lib/utils";

interface NodeDetailsPanelProps {
  repoId: string;
  nodeId: string | null;
  branch?: string;
  commitSha?: string;
  requestedCommitSha?: string;
  fileSymbols?: ArchGraphNode[];
  moduleFiles?: ArchGraphNode[];
  onExpandFile?: (filePath: string) => void;
  onFocusModule?: (modulePath: string) => void;
  onClose: () => void;
  onNavigate: (nodeId: string) => void;
}

type PanelTab = "simple" | "structure" | "technical" | "evidence";

export function NodeDetailsPanel({
  repoId,
  nodeId,
  branch,
  commitSha,
  requestedCommitSha,
  fileSymbols = [],
  moduleFiles = [],
  onExpandFile,
  onFocusModule,
  onClose,
  onNavigate,
}: NodeDetailsPanelProps) {
  const requestKey = JSON.stringify([repoId, nodeId, branch, commitSha]);
  const [detailsState, setDetailsState] = useState<{ key: string; details: NodeDetails } | null>(null);
  const [status, setStatus] = useState({ key: requestKey, loading: false, error: null as string | null });
  const [tab, setTab] = useState<PanelTab>("simple");
  const details = detailsState?.key === requestKey ? detailsState.details : null;
  const loading = nodeId ? (status.key === requestKey ? status.loading : true) : false;
  const error = status.key === requestKey ? status.error : null;

  useEffect(() => {
    if (!nodeId) {
      setDetailsState(null);
      setStatus({ key: requestKey, loading: false, error: null });
      return;
    }
    let cancelled = false;
    setDetailsState(null);
    setStatus({ key: requestKey, loading: true, error: null });
    api
      .getNodeDetails(repoId, nodeId, { branch, commitSha })
      .then((d) => {
        if (!cancelled) {
          setDetailsState({ key: requestKey, details: d });
          setStatus({ key: requestKey, loading: false, error: null });
        }
      })
      .catch((e) => {
        if (!cancelled) setStatus({ key: requestKey, loading: false, error: e instanceof Error ? e.message : "Failed to load node details" });
      });
    return () => {
      cancelled = true;
    };
  }, [repoId, nodeId, branch, commitSha, requestKey]);

  if (!nodeId) return null;

  const sourceSha = commitSha || details?.snapshot?.commit_sha;
  const typeMeta = details
    ? (NODE_TYPE_META[details.type] ?? NODE_TYPE_META["file"])
    : null;
  const showStructureTab = details?.type === "file" || details?.type === "module";

  return (
    <div
      className="absolute right-0 top-0 h-full w-80 sm:w-96 z-20 flex flex-col border-l overflow-hidden"
      style={{
        backgroundColor: "#FFFFFF",
        borderColor: "var(--border-soft)",
        boxShadow: "-4px 0 16px rgba(41,44,49,0.08)",
      }}
    >
      {/* Header */}
      <div
        className="flex items-center justify-between px-4 py-3 border-b shrink-0"
        style={{ borderColor: "#E2E8F0" }}
      >
        <div className="flex items-center gap-2 min-w-0">
          {typeMeta && (
            <span
              className="text-xs w-5 h-5 flex items-center justify-center rounded shrink-0"
              style={{
                backgroundColor: `${typeMeta.color}20`,
                color: typeMeta.color,
              }}
            >
              {typeMeta.icon}
            </span>
          )}
          <span className="text-sm font-semibold truncate text-slate-900">
            {loading ? "Loading…" : details?.label ?? "Component"}
          </span>
        </div>
        <button
          onClick={onClose}
          className="text-slate-500 hover:text-slate-300 transition-colors shrink-0 ml-2"
          aria-label="Close panel"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {loading && (
        <div className="flex items-center justify-center flex-1">
          <Loader2 className="h-5 w-5 animate-spin text-slate-500" />
        </div>
      )}

      {error && (
        <div className="p-4 text-sm text-red-400 flex items-start gap-2">
          <AlertTriangle className="h-4 w-4 mt-0.5 shrink-0" />
          {error}
        </div>
      )}

      {details && !loading && (
        <>
          {/* Tab row */}
          <div
            className="flex border-b shrink-0"
            style={{ borderColor: "#E2E8F0" }}
          >
            {(
              showStructureTab
                ? (["simple", "structure", "technical", "evidence"] as PanelTab[])
                : (["simple", "technical", "evidence"] as PanelTab[])
            ).map((t) => (
              <button
                key={t}
                onClick={() => setTab(t)}
                className={cn(
                  "flex-1 py-2 text-xs font-medium capitalize transition-colors",
                  tab === t
                    ? "text-prism-danger border-b-2 border-prism-mint"
                    : "text-slate-500 hover:text-slate-800",
                )}
              >
                {t === "simple"
                  ? "Explain"
                  : t === "structure"
                    ? details.type === "file"
                      ? `Parts (${fileSymbols.length})`
                      : `Files (${moduleFiles.length})`
                    : t === "technical"
                      ? "Technical"
                      : "Evidence"}
              </button>
            ))}
          </div>

          {/* Scrollable body */}
          <div className="flex-1 overflow-y-auto no-scrollbar">
            {tab === "simple" && (
              <SimpleTab
                details={details}
                fileSymbolsCount={fileSymbols.length}
                onExpandFile={onExpandFile}
                onFocusModule={onFocusModule}
                onOpenStructure={() => setTab("structure")}
                onNavigate={onNavigate}
              />
            )}
            {tab === "structure" && (
              <StructureTab
                details={details}
                fileSymbols={fileSymbols}
                moduleFiles={moduleFiles}
                onExpandFile={onExpandFile}
                onFocusModule={onFocusModule}
                onNavigate={onNavigate}
              />
            )}
            {tab === "technical" && (
              <TechnicalTab
                details={details}
                repoId={repoId}
                sourceSha={sourceSha}
                branch={branch ?? details.branch?.name}
                onNavigate={onNavigate}
              />
            )}
            {tab === "evidence" && <EvidenceTab details={details} requestedCommitSha={requestedCommitSha} />}
          </div>
        </>
      )}
    </div>
  );
}

/* ── Simple tab ─────────────────────────────────────────── */

function SimpleTab({
  details,
  fileSymbolsCount,
  onExpandFile,
  onFocusModule,
  onOpenStructure,
  onNavigate,
}: {
  details: NodeDetails;
  fileSymbolsCount: number;
  onExpandFile?: (filePath: string) => void;
  onFocusModule?: (modulePath: string) => void;
  onOpenStructure: () => void;
  onNavigate: (id: string) => void;
}) {
  const typeMeta = NODE_TYPE_META[details.type] ?? NODE_TYPE_META["file"];
  void onNavigate;

  return (
    <div className="p-4 space-y-4 text-sm">
      {/* What is this */}
      <Section icon={<Info className="h-3.5 w-3.5" />} title="What is this?">
        <p className="text-slate-700 leading-relaxed">{details.plain_english}</p>
        <div className="flex flex-wrap items-center gap-2 mt-2">
          <Badge
            style={{
              backgroundColor: `${typeMeta.color}20`,
              color: typeMeta.color,
              borderColor: `${typeMeta.color}40`,
            }}
            className="text-[10px] border"
          >
            {typeMeta.label}
          </Badge>
          {details.is_security_sensitive && (
            <Badge className="text-[10px] bg-red-500/10 text-red-400 border border-red-500/30">
              Security-sensitive
            </Badge>
          )}
        </div>
        {details.type === "file" && details.file_path && (
          <div className="mt-3 flex flex-wrap gap-2">
            {onExpandFile && (
              <button
                type="button"
                onClick={() => onExpandFile(details.file_path!)}
                className="rounded-md border border-teal-400/35 bg-teal-400/10 px-2.5 py-1 text-[11px] font-medium text-teal-300 transition-colors hover:bg-teal-400/20"
              >
                Inspect internals in graph ({fileSymbolsCount})
              </button>
            )}
            {fileSymbolsCount > 0 && (
              <button
                type="button"
                onClick={onOpenStructure}
                className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] text-slate-700 transition-colors hover:border-slate-300"
              >
                View classes &amp; functions
              </button>
            )}
          </div>
        )}
        {details.type === "module" && details.module && onFocusModule && (
          <div className="mt-3">
            <button
              type="button"
              onClick={() => onFocusModule(details.module!)}
              className="rounded-md border border-teal-400/35 bg-teal-400/10 px-2.5 py-1 text-[11px] font-medium text-teal-300 transition-colors hover:bg-teal-400/20"
            >
              Focus this module in graph
            </button>
          </div>
        )}
      </Section>

      {/* What uses it */}
      {details.incoming_count > 0 && (
        <Section
          icon={<ArrowDownLeft className="h-3.5 w-3.5 text-blue-400" />}
          title={`Used by (${details.incoming_count})`}
        >
          {details.what_uses_it.length > 0 ? (
            <ul className="space-y-1">
              {details.what_uses_it.map((item, i) => (
                <li key={i} className="text-slate-600 text-xs flex items-start gap-1">
                  <ChevronRight className="h-3 w-3 mt-0.5 shrink-0 text-slate-600" />
                  {item}
                </li>
              ))}
              {details.incoming_count > details.what_uses_it.length && (
                <li className="text-slate-600 text-xs">
                  +{details.incoming_count - details.what_uses_it.length} more
                </li>
              )}
            </ul>
          ) : (
            <p className="text-slate-600 text-xs">No direct callers detected.</p>
          )}
        </Section>
      )}

      {/* What it uses */}
      {details.outgoing_count > 0 && (
        <Section
          icon={<ArrowUpRight className="h-3.5 w-3.5 text-teal-400" />}
          title={`Depends on (${details.outgoing_count})`}
        >
          {details.what_it_uses.length > 0 ? (
            <ul className="space-y-1">
              {details.what_it_uses.map((item, i) => (
                <li key={i} className="text-slate-600 text-xs flex items-start gap-1">
                  <ChevronRight className="h-3 w-3 mt-0.5 shrink-0 text-slate-600" />
                  {item}
                </li>
              ))}
              {details.outgoing_count > details.what_it_uses.length && (
                <li className="text-slate-600 text-xs">
                  +{details.outgoing_count - details.what_it_uses.length} more
                </li>
              )}
            </ul>
          ) : (
            <p className="text-slate-600 text-xs">No outgoing dependencies detected.</p>
          )}
        </Section>
      )}

      {/* Potential impact */}
      <Section
        icon={<AlertTriangle className="h-3.5 w-3.5 text-amber-400" />}
        title="What could be affected?"
      >
        <p className="text-slate-600 leading-relaxed text-xs">{details.impact}</p>
      </Section>
    </div>
  );
}

/* ── Level 4 Structure tab (File internals / Module files) ─ */

function StructureTab({
  details,
  fileSymbols,
  moduleFiles,
  onExpandFile,
  onFocusModule,
  onNavigate,
}: {
  details: NodeDetails;
  fileSymbols: ArchGraphNode[];
  moduleFiles: ArchGraphNode[];
  onExpandFile?: (filePath: string) => void;
  onFocusModule?: (modulePath: string) => void;
  onNavigate: (id: string) => void;
}) {
  if (details.type === "module") {
    return (
      <div className="p-4 space-y-3 text-sm">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-semibold uppercase tracking-wide text-slate-400">
            Files in {details.label} ({moduleFiles.length})
          </span>
          {details.module && onFocusModule && (
            <button
              type="button"
              onClick={() => onFocusModule(details.module!)}
              className="text-[11px] text-teal-400 hover:text-teal-300"
            >
              Focus module
            </button>
          )}
        </div>
        {moduleFiles.length === 0 ? (
          <p className="text-xs text-slate-500">No indexed files found in this module.</p>
        ) : (
          <ul className="space-y-1">
            {moduleFiles.map((file) => {
              const deg = file.incoming_count + file.outgoing_count;
              return (
                <li key={file.id}>
                  <button
                    type="button"
                    onClick={() => onNavigate(file.id)}
                    className="flex w-full items-center justify-between gap-2 rounded-md border border-white/[0.06] bg-white/[0.02] px-2.5 py-1.5 text-left transition-colors hover:border-teal-400/30 hover:bg-white/[0.04]"
                  >
                    <span className="truncate font-mono text-[11px] text-slate-200">{file.label}</span>
                    <span className="shrink-0 font-mono text-[10px] text-slate-500">
                      {file.symbol_count}s · {deg}L
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    );
  }

  // Group methods under parent classes when qualified_name or line containment matches
  const classes = fileSymbols.filter((s) => s.type === "class" || s.type === "interface");
  const methods = fileSymbols.filter((s) => s.type === "method");
  const otherSymbols = fileSymbols.filter(
    (s) => s.type !== "class" && s.type !== "interface" && s.type !== "method",
  );

  const attachedMethodIds = new Set<string>();
  const methodsByClass = new Map<string, ArchGraphNode[]>();
  for (const cls of classes) {
    const owned = methods.filter((m) => {
      if (cls.qualified_name && m.qualified_name?.startsWith(`${cls.qualified_name}.`)) {
        return true;
      }
      if (
        cls.start_line != null &&
        cls.end_line != null &&
        m.start_line != null &&
        m.start_line >= cls.start_line &&
        m.start_line <= cls.end_line
      ) {
        return true;
      }
      return false;
    });
    owned.forEach((m) => attachedMethodIds.add(m.id));
    methodsByClass.set(cls.id, owned);
  }
  const unattachedMethods = methods.filter((m) => !attachedMethodIds.has(m.id));

  return (
    <div className="p-4 space-y-4 text-sm">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold uppercase tracking-wide text-slate-400">
          Internal structure ({fileSymbols.length})
        </span>
        {details.file_path && onExpandFile && (
          <button
            type="button"
            onClick={() => onExpandFile(details.file_path!)}
            className="text-[11px] text-teal-400 hover:text-teal-300"
          >
            Open in graph
          </button>
        )}
      </div>

      {fileSymbols.length === 0 ? (
        <p className="text-xs leading-relaxed text-slate-500">
          No indexed classes or functions are available for this file in the current symbol snapshot.
        </p>
      ) : (
        <div className="space-y-3">
          {classes.map((cls) => {
            const clsMethods = methodsByClass.get(cls.id) ?? [];
            const meta = NODE_TYPE_META[cls.type] ?? NODE_TYPE_META.class;
            return (
              <div
                key={cls.id}
                className="rounded-lg border border-white/[0.08] bg-black/25 p-2.5"
              >
                <SymbolRow symbol={cls} color={meta.color} icon={meta.icon} onNavigate={onNavigate} />
                {clsMethods.length > 0 && (
                  <ul className="mt-2 space-y-1 border-l border-white/[0.08] pl-2.5">
                    {clsMethods.map((m) => (
                      <li key={m.id}>
                        <SymbolRow
                          symbol={m}
                          color={NODE_TYPE_META.method.color}
                          icon={NODE_TYPE_META.method.icon}
                          onNavigate={onNavigate}
                        />
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            );
          })}

          {[...otherSymbols, ...unattachedMethods].length > 0 && (
            <div className="space-y-1.5">
              {classes.length > 0 && (
                <p className="text-[10px] font-mono uppercase tracking-wider text-slate-500">
                  Top-level functions &amp; symbols
                </p>
              )}
              <ul className="space-y-1">
                {[...otherSymbols, ...unattachedMethods].map((sym) => {
                  const meta = NODE_TYPE_META[sym.type] ?? NODE_TYPE_META.function;
                  return (
                    <li key={sym.id}>
                      <SymbolRow
                        symbol={sym}
                        color={meta.color}
                        icon={meta.icon}
                        onNavigate={onNavigate}
                      />
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function SymbolRow({
  symbol,
  color,
  icon,
  onNavigate,
}: {
  symbol: ArchGraphNode;
  color: string;
  icon: string;
  onNavigate: (id: string) => void;
}) {
  const deg = symbol.incoming_count + symbol.outgoing_count;
  const lineRange =
    symbol.start_line != null
      ? symbol.end_line != null && symbol.end_line > symbol.start_line
        ? `L${symbol.start_line}–${symbol.end_line}`
        : `L${symbol.start_line}`
      : null;

  return (
    <button
      type="button"
      onClick={() => onNavigate(symbol.id)}
      className="flex w-full flex-col gap-0.5 rounded px-2 py-1 text-left transition-colors hover:bg-white/[0.05]"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="flex min-w-0 items-center gap-1.5">
          <span
            className="flex h-4 w-4 shrink-0 items-center justify-center rounded text-[9px] font-bold"
            style={{ backgroundColor: `${color}22`, color }}
          >
            {icon}
          </span>
          <span className="truncate font-mono text-[11px] font-medium text-slate-200">
            {symbol.label}
          </span>
        </span>
        <span className="shrink-0 font-mono text-[10px] text-slate-500">
          {lineRange ?? ""}
          {lineRange && deg > 0 ? " · " : ""}
          {deg > 0 ? `${deg}L` : ""}
        </span>
      </div>
      {symbol.signature && (
        <span className="truncate pl-5 font-mono text-[9px] text-slate-500">
          {symbol.signature}
        </span>
      )}
    </button>
  );
}

/* ── Technical tab ──────────────────────────────────────── */

function TechnicalTab({
  details,
  repoId,
  sourceSha,
  branch,
  onNavigate,
}: {
  details: NodeDetails;
  repoId: string;
  sourceSha?: string;
  branch?: string;
  onNavigate: (id: string) => void;
}) {
  const range = details.start_line != null
    ? normalizeSourceRange(details.start_line, details.end_line)
    : null;
  const sourceHref = sourceSha && canOpenSourcePath(details.file_path, details.type)
    ? buildCommitSourceHref({
        repoId,
        commitSha: sourceSha,
        filePath: details.file_path,
        branch,
        start: range?.start,
        end: range?.end,
        nodeType: details.type,
      })
    : null;

  return (
    <div className="p-4 space-y-4 text-sm">
      {/* File location */}
      {details.file_path && (
        <Section icon={<FileCode className="h-3.5 w-3.5" />} title="Location">
          <code className="text-xs font-mono text-teal-400 break-all">{details.file_path}</code>
          {details.start_line != null && (
            <span className="text-xs text-slate-500 ml-2">
              :{details.start_line}–{details.end_line}
            </span>
          )}
          {sourceHref && (
            <Link
              href={sourceHref}
              className="mt-2 inline-flex items-center gap-1 text-[11px] text-prism-mint hover:text-prism-mint/80"
            >
              Open source at this snapshot
              <ArrowUpRight className="h-3 w-3" />
            </Link>
          )}
        </Section>
      )}

      {/* Signature */}
      {details.signature && (
        <Section icon={<span className="text-xs text-teal-400">ƒ</span>} title="Signature">
          <pre className="text-xs font-mono text-slate-300 bg-black/30 rounded p-2 overflow-x-auto whitespace-pre-wrap break-all">
            {details.signature}
          </pre>
        </Section>
      )}

      {/* Incoming relationships */}
      <Section
        icon={<ArrowDownLeft className="h-3.5 w-3.5 text-blue-400" />}
        title={`Incoming (${details.incoming.length})`}
      >
        <RelList rels={details.incoming} onNavigate={onNavigate} />
      </Section>

      {/* Outgoing relationships */}
      <Section
        icon={<ArrowUpRight className="h-3.5 w-3.5 text-teal-400" />}
        title={`Outgoing (${details.outgoing.length})`}
      >
        <RelList rels={details.outgoing} onNavigate={onNavigate} />
      </Section>

      {/* Security */}
      {details.is_security_sensitive && (
        <Section icon={<Shield className="h-3.5 w-3.5 text-red-400" />} title="Security Note">
          <p className="text-red-300 text-xs leading-relaxed">
            This component has a security-sensitive name. It may handle authentication,
            authorization, cryptography, input validation, or data access. Changes should
            be reviewed carefully.
          </p>
        </Section>
      )}

      {/* Commit activity */}
      <Section icon={<GitCommit className="h-3.5 w-3.5" />} title="Activity">
        <div className="space-y-1 text-xs text-slate-500">
          <div className="flex justify-between">
            <span>Changes recorded</span>
            <span className="text-slate-400">{details.change_count}</span>
          </div>
          <div className="flex justify-between">
            <span>Last modified</span>
            <span className="text-slate-400">{details.last_modified ?? "Unknown"}</span>
          </div>
          {details.change_count === 0 && (
            <p className="text-slate-600 text-[10px] pt-1">
              Zero recorded changes does not prove this is unused — dynamic dispatch,
              generated code, or external callers may not be tracked.
            </p>
          )}
        </div>
      </Section>
    </div>
  );
}

/* ── Evidence tab ───────────────────────────────────────── */

function EvidenceTab({ details, requestedCommitSha }: { details: NodeDetails; requestedCommitSha?: string }) {
  return (
    <div className="p-4 space-y-4 text-sm">
      <Section icon={<Link2 className="h-3.5 w-3.5" />} title="Source Evidence">
        {details.evidence.length > 0 ? (
          <ul className="space-y-2">
            {details.evidence.map((e, i) => (
              <li
                key={i}
                className="text-xs text-slate-400 flex items-start gap-2 border-l-2 pl-2"
                style={{ borderColor: "var(--border-soft)" }}
              >
                <span className="text-teal-600 mt-0.5 shrink-0">●</span>
                {e}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-slate-600 text-xs">No evidence references recorded.</p>
        )}
      </Section>

      <Section icon={<GitCommit className="h-3.5 w-3.5" />} title="Snapshot Context">
        <dl className="space-y-1.5 text-[11px]">
          {details.branch && <div className="flex justify-between gap-3"><dt className="text-slate-600">Branch</dt><dd className="truncate font-mono text-slate-400">{details.branch.name}</dd></div>}
          {details.snapshot && <div className="flex justify-between gap-3"><dt className="text-slate-600">Commit</dt><dd className="font-mono text-slate-400">{details.snapshot.commit_sha.slice(0, 10)}</dd></div>}
          {details.snapshot && <div className="flex justify-between gap-3"><dt className="text-slate-600">Analyzer</dt><dd className="truncate font-mono text-slate-400">{details.snapshot.analyzer_version}</dd></div>}
          {(requestedCommitSha || details.requested_commit_sha) && <div className="flex justify-between gap-3"><dt className="text-slate-600">Impact commit</dt><dd className="font-mono text-slate-400">{(requestedCommitSha || details.requested_commit_sha)?.slice(0, 10)}</dd></div>}
        </dl>
      </Section>

      <div
        className="rounded-md border p-3 text-xs text-slate-500 leading-relaxed"
        style={{ borderColor: "#E2E8F0", backgroundColor: "#F8FAFC" }}
      >
        <p className="font-medium text-slate-400 mb-1">Analysis Completeness</p>
        <p>
          This analysis is based on static code parsing. Dynamic relationships, runtime
          behaviour, reflection, and framework-based registration may not be captured.
          All claims link to source evidence above.
        </p>
      </div>
    </div>
  );
}

/* ── Shared sub-components ──────────────────────────────── */

function Section({
  icon,
  title,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <div className="flex items-center gap-1.5 mb-2">
        {icon}
        <span className="text-xs font-semibold text-slate-600 uppercase tracking-wide">
          {title}
        </span>
      </div>
      {children}
    </div>
  );
}

function RelList({
  rels,
  onNavigate,
}: {
  rels: NodeRelationship[];
  onNavigate: (id: string) => void;
}) {
  if (rels.length === 0) {
    return <p className="text-slate-600 text-xs">None detected.</p>;
  }

  return (
    <ul className="space-y-1.5">
      {rels.slice(0, 12).map((rel, i) => {
        const edgeMeta = EDGE_TYPE_META[rel.relation_type] ?? EDGE_TYPE_META["references"];
        const evMeta = EVIDENCE_META[rel.evidence_class];
        const nodeMeta = NODE_TYPE_META[rel.type as keyof typeof NODE_TYPE_META] ?? NODE_TYPE_META["file"];
        return (
          <li
            key={i}
            className="flex items-start gap-2 group cursor-pointer rounded px-1.5 py-1 hover:bg-white/5 transition-colors"
            onClick={() => rel.node_id && onNavigate(rel.node_id)}
          >
            <span
              className="text-[9px] mt-0.5 shrink-0 w-4 h-4 flex items-center justify-center rounded"
              style={{ backgroundColor: `${nodeMeta.color}20`, color: nodeMeta.color }}
            >
              {nodeMeta.icon}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1 flex-wrap">
                <span className="text-xs text-slate-300 truncate group-hover:text-white transition-colors">
                  {rel.label}
                </span>
                <span
                  className="text-[9px] px-1 rounded"
                  style={{ backgroundColor: `${edgeMeta.color}20`, color: edgeMeta.color }}
                >
                  {edgeMeta.label}
                </span>
              </div>
              <div className="flex items-center gap-1.5 mt-0.5">
                {rel.file_path && (
                  <span className="text-[10px] text-slate-600 font-mono truncate">
                    {rel.file_path.split("/").pop()}
                    {rel.line_number ? `:${rel.line_number}` : ""}
                  </span>
                )}
                <span className="text-[9px]" style={{ color: evMeta.color }}>
                  {evMeta.label}
                </span>
              </div>
            </div>
          </li>
        );
      })}
      {rels.length > 12 && (
        <li className="text-[10px] text-slate-600 pl-1">+{rels.length - 12} more</li>
      )}
    </ul>
  );
}

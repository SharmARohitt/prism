"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import {
  AlertTriangle,
  ArrowRight,
  Clock3,
  GitBranch,
  GitCommitHorizontal,
  Loader2,
  Network,
  Route,
  ShieldCheck,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/PageHeader";
import { useRepository } from "@/components/RepositoryContext";
import { ArchitectureGraph, type ExternalGraphCommand } from "@/components/graph/ArchitectureGraph";
import { RepoInsightsPanel } from "@/components/graph/RepoInsightsPanel";
import type { RepoInsightsSummary } from "@/components/graph/repoModel";
import { UnusedComponents } from "@/components/graph/UnusedComponents";
import { api } from "@/lib/api";
import { EVIDENCE_META, isCommitImpactGraph, type ArchGraphNode, type PathTraceResponse } from "@/lib/graphTypes";
import { buildCommitSourceHref, canOpenSourcePath } from "@/lib/sourceLinks";
import { shortSha } from "@/lib/utils";

export default function ArchitecturePage() {
  const params = useParams();
  const searchParams = useSearchParams();
  const router = useRouter();
  const repoId = params.id as string;
  const { repo, branches, selectedBranch, loading: repositoryLoading, error: repositoryError } = useRepository();
  const branch = selectedBranch ?? undefined;
  const commitSha = searchParams.get("commit") || undefined;
  const branchInfo = branches.find((item) => item.name === branch);

  const [insights, setInsights] = useState<RepoInsightsSummary | null>(null);
  const [insightsLoading, setInsightsLoading] = useState(true);
  const [graphCommand, setGraphCommand] = useState<ExternalGraphCommand | null>(null);

  const handleInsightsChange = useCallback(
    (next: RepoInsightsSummary | null, isLoading: boolean) => {
      setInsights(next);
      setInsightsLoading(isLoading);
    },
    [],
  );

  const triggerGraphCommand = useCallback((type: "module" | "file", target: string) => {
    setGraphCommand({ nonce: Date.now() + Math.random(), type, target });
  }, []);

  const openView = (sha?: string) => {
    const query = new URLSearchParams(searchParams.toString());
    if (sha) query.set("commit", sha);
    else query.delete("commit");
    if (branch) query.set("branch", branch);
    const value = query.toString();
    router.push(`/repos/${repoId}/architecture${value ? `?${value}` : ""}`);
  };

  return (
    <div className="mx-auto max-w-7xl space-y-5 px-4 py-6">
      <PageHeader
        eyebrow="Code architecture"
        title={commitSha ? "What this commit touched" : "Interactive repository universe"}
        description="Explore folders, files, classes, functions, and verified dependencies in one analyzed snapshot. Click any bubble to trace its links or drill into internal symbols."
        meta={
          <>
            <span className="prism-chip"><GitBranch className="h-3 w-3 text-prism-mint" />{branch || (repositoryLoading ? "Loading branch…" : "No accessible branch")}</span>
            {commitSha ? (
              <span className="prism-chip"><GitCommitHorizontal className="h-3 w-3 text-amber-300" />commit {shortSha(commitSha)}</span>
            ) : (
              <span className="prism-chip"><Clock3 className="h-3 w-3" />branch head</span>
            )}
            {branchInfo && <Badge variant={branchInfo.analysis_current ? "success" : "warning"}>{branchInfo.analysis_current ? "analysis current" : "analysis pending"}</Badge>}
          </>
        }
        actions={
          <>
            {commitSha ? (
              <Button variant="outline" size="sm" onClick={() => openView()}><Network className="mr-1.5 h-3.5 w-3.5" />View branch head</Button>
            ) : branchInfo?.head_commit_sha ? (
              <Button variant="outline" size="sm" onClick={() => openView(branchInfo.head_commit_sha ?? undefined)}><GitCommitHorizontal className="mr-1.5 h-3.5 w-3.5" />Latest commit impact</Button>
            ) : null}
            <Button asChild size="sm"><Link href={`/repos/${repoId}/timeline${branch ? `?branch=${encodeURIComponent(branch)}` : ""}`}>History<ArrowRight className="ml-1.5 h-3.5 w-3.5" /></Link></Button>
          </>
        }
      />

      {repositoryError && (
        <p className="rounded-lg border border-prism-danger/25 bg-prism-danger/[0.06] px-3 py-2 text-xs text-prism-danger">{repositoryError}</p>
      )}

      <RepoInsightsPanel
        insights={insights}
        loading={insightsLoading}
        onFocusModule={(modulePath) => triggerGraphCommand("module", modulePath)}
        onSelectFile={(fileId) => triggerGraphCommand("file", fileId)}
      />

      <Card className="overflow-hidden">
        <CardContent className="p-3 sm:p-4">
          <ArchitectureGraph
            repoId={repoId}
            repoName={repo?.full_name ?? ""}
            branch={branch}
            commitSha={commitSha}
            className="h-[720px] w-full"
            onInsightsChange={handleInsightsChange}
            externalCommand={graphCommand}
          />
        </CardContent>
      </Card>

      <UnusedComponents repoId={repoId} branch={branch} commitSha={commitSha} />

      <div className="grid gap-4 md:grid-cols-3">
        <GraphNote icon={<Network className="h-4 w-4 text-prism-mint" />} title="One snapshot, not a guess">
          Every card and link belongs to the repository snapshot shown in the map toolbar. Branch and commit views never mix analysis versions.
        </GraphNote>
        <GraphNote icon={<ShieldCheck className="h-4 w-4 text-sky-300" />} title="Evidence stays visible">
          Solid links are statically verified. Dashed or inferred links are possibilities, not confirmed runtime behavior.
        </GraphNote>
        <GraphNote icon={<Route className="h-4 w-4 text-amber-300" />} title="Follow the chain">
          Search for a part, inspect what uses it, then open the exact source at the snapshot commit. Path tracing is limited to recorded static relationships.
        </GraphNote>
      </div>

      <PathTracePanel repoId={repoId} branch={branch} commitSha={commitSha} />
    </div>
  );
}

function GraphNote({ icon, title, children }: { icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-white/[0.07] bg-black/15 p-4">
      <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">{icon}{title}</div>
      <p className="mt-2 text-[11px] leading-relaxed text-slate-500">{children}</p>
    </div>
  );
}

function PathTracePanel({ repoId, branch, commitSha }: { repoId: string; branch?: string; commitSha?: string }) {
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const scopeKey = JSON.stringify([repoId, branch, commitSha]);
  const [graphState, setGraphState] = useState<{
    key: string;
    nodes: ArchGraphNode[];
    snapshotSha: string | null;
    limitations: string[];
  } | null>(null);
  const [graphStatus, setGraphStatus] = useState({ key: scopeKey, loading: Boolean(branch), error: null as string | null });
  const [traceState, setTraceState] = useState<{ key: string; trace: PathTraceResponse } | null>(null);
  const [traceStatus, setTraceStatus] = useState({ key: "", tracing: false, error: null as string | null });
  const graphRequestRef = useRef(0);
  const traceRequestRef = useRef(0);
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;

  const nodes = graphState?.key === scopeKey ? graphState.nodes : [];
  const snapshotSha = graphState?.key === scopeKey ? graphState.snapshotSha : null;
  const limitations = graphState?.key === scopeKey ? graphState.limitations : [];
  const loading = Boolean(branch) && (graphStatus.key !== scopeKey || graphStatus.loading);
  const graphError = graphStatus.key === scopeKey ? graphStatus.error : null;
  const traceKey = JSON.stringify([scopeKey, snapshotSha, source, target]);
  const trace = traceState?.key === traceKey ? traceState.trace : null;
  const tracing = traceStatus.key === traceKey && traceStatus.tracing;
  const traceError = traceStatus.key === traceKey ? traceStatus.error : null;

  useEffect(() => {
    const requestId = ++graphRequestRef.current;
    traceRequestRef.current += 1;
    setTraceState(null);
    setTraceStatus({ key: "", tracing: false, error: null });
    setSource("");
    setTarget("");
    if (!branch) {
      setGraphState(null);
      setGraphStatus({ key: scopeKey, loading: false, error: null });
      return;
    }
    setGraphState(null);
    setGraphStatus({ key: scopeKey, loading: true, error: null });
    const request = commitSha
      ? api.getCommitImpact(repoId, commitSha, branch, 1000)
      : api.getArchitectureGraph(repoId, "file", 1000, { branch });
    request
      .then((graph) => {
        if (requestId !== graphRequestRef.current || scopeKey !== scopeKeyRef.current) return;
        const nextSnapshotSha = isCommitImpactGraph(graph)
          ? graph.impact_snapshot_sha
          : graph.snapshot?.commit_sha ?? null;
        setGraphState({
          key: scopeKey,
          nodes: graph.nodes
            .filter((node) => node.type === "file" && canOpenSourcePath(node.file_path))
            .sort((a, b) => (a.file_path || a.label).localeCompare(b.file_path || b.label)),
          snapshotSha: nextSnapshotSha,
          limitations: graph.coverage?.limitations ?? [],
        });
        setGraphStatus({ key: scopeKey, loading: false, error: null });
      })
      .catch((e) => {
        if (requestId === graphRequestRef.current && scopeKey === scopeKeyRef.current) {
          setGraphStatus({ key: scopeKey, loading: false, error: e instanceof Error ? e.message : "Could not load graph nodes" });
        }
      });
    return () => {
      graphRequestRef.current += 1;
      traceRequestRef.current += 1;
    };
  }, [repoId, branch, commitSha, scopeKey]);

  const runTrace = useCallback(async () => {
    if (!branch || !snapshotSha || !source || !target || source === target) return;
    const requestId = ++traceRequestRef.current;
    const key = traceKey;
    setTraceStatus({ key, tracing: true, error: null });
    setTraceState(null);
    try {
      const next = await api.tracePath(repoId, source, target, 5, { branch, commitSha: snapshotSha });
      if (requestId !== traceRequestRef.current || scopeKey !== scopeKeyRef.current) return;
      setTraceState({ key, trace: next });
      setTraceStatus({ key, tracing: false, error: null });
    } catch (e) {
      if (requestId === traceRequestRef.current && scopeKey === scopeKeyRef.current) {
        setTraceStatus({ key, tracing: false, error: e instanceof Error ? e.message : "Could not trace a path" });
      }
    }
  }, [repoId, branch, snapshotSha, source, target, scopeKey, traceKey]);

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center gap-2"><Route className="h-4 w-4 text-prism-mint" />Trace a dependency path</CardTitle>
        <p className="mt-1 text-xs text-prism-text-muted">Choose two files to see whether the analyzed snapshot records a chain between them.</p>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="grid gap-3 sm:grid-cols-[1fr_auto_1fr_auto] sm:items-end">
          <PathSelect label="From" value={source} onChange={setSource} nodes={nodes} disabled={loading || !snapshotSha} />
          <ArrowRight className="hidden h-4 w-4 text-slate-600 sm:mb-3" />
          <PathSelect label="To" value={target} onChange={setTarget} nodes={nodes} disabled={loading || !snapshotSha} />
          <Button onClick={() => void runTrace()} disabled={loading || tracing || !snapshotSha || !source || !target || source === target}>
            {tracing ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Route className="mr-1.5 h-3.5 w-3.5" />}
            Trace
          </Button>
        </div>

        {loading && <p className="flex items-center gap-2 text-xs text-prism-text-muted"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading files in this snapshot…</p>}
        {!branch && <p className="text-xs leading-relaxed text-prism-text-muted">Choose an accessible branch to trace dependencies. Sync the repository or restore branch access if none are available.</p>}
        {graphError && <p className="flex items-start gap-2 text-xs text-prism-danger"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{graphError}. Sync or finish branch analysis, then try again.</p>}
        {!loading && !graphError && branch && nodes.length === 0 && (
          <div className="space-y-2">
            <p className="text-xs text-prism-text-muted">{snapshotSha ? "No analyzed files are available for path tracing." : "No analyzed snapshot is available for this branch yet. Sync or finish analysis, then try again."}</p>
            {limitations.map((limitation) => <p key={limitation} className="text-[11px] leading-relaxed text-amber-300/80">{limitation}</p>)}
          </div>
        )}
        {traceError && <p className="flex items-start gap-2 text-xs text-prism-danger"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{traceError}</p>}

        {trace && (
          <div className="space-y-3 border-t border-white/[0.07] pt-4">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge variant={trace.found ? "success" : "secondary"}>{trace.found ? `${trace.steps.length - 1} link${trace.steps.length === 2 ? "" : "s"} found` : "No recorded path"}</Badge>
              {trace.snapshot && <span className="font-mono text-[10px] text-slate-600">snapshot {shortSha(trace.snapshot.commit_sha)}</span>}
            </div>
            {trace.message && <p className="text-xs text-prism-text-muted">{trace.message}</p>}
            {trace.truncated && (
              <p className="flex items-start gap-2 text-xs text-amber-300"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />The snapshot exceeded a safe path-tracing limit, so this result covers only a bounded set of files, parts, or links.</p>
            )}
            {trace.found && (
              <ol className="space-y-2">
                {trace.steps.map((step, index) => {
                  const evidence = step.evidence_class ? EVIDENCE_META[step.evidence_class] : null;
                  const href = snapshotSha
                    ? buildCommitSourceHref({ repoId, commitSha: snapshotSha, filePath: step.file_path, branch, nodeType: step.type })
                    : null;
                  return (
                    <li key={`${step.node_id}-${index}`} className="rounded-lg border border-white/[0.07] bg-black/15 px-3 py-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[10px] tabular-nums text-slate-600">{index + 1}</span>
                        {href ? <Link href={href} className="font-mono text-[11px] text-sky-300 hover:text-sky-200">{step.file_path || step.label}</Link> : <span className="font-mono text-[11px] text-slate-300">{step.file_path || step.label}</span>}
                        {step.relation_type && <Badge variant="outline" className="text-[9px]">{step.relation_type.replace(/_/g, " ")}</Badge>}
                        {evidence && <span className="text-[9px]" style={{ color: evidence.color }}>{evidence.label}</span>}
                      </div>
                      {step.plain_english && <p className="mt-1 text-[10px] leading-relaxed text-slate-500">{step.plain_english}</p>}
                    </li>
                  );
                })}
              </ol>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function PathSelect({ label, value, onChange, nodes, disabled }: { label: string; value: string; onChange: (value: string) => void; nodes: ArchGraphNode[]; disabled: boolean }) {
  return (
    <label className="text-xs text-prism-text-muted">
      {label}
      <select
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
        className="mt-1.5 h-10 w-full rounded-lg border border-white/10 bg-black/25 px-3 text-xs text-slate-200 outline-none focus:border-prism-mint/50 disabled:opacity-50"
      >
        <option value="">Choose a file</option>
        {nodes.map((node) => <option key={node.id} value={node.id}>{node.file_path || node.label}</option>)}
      </select>
    </label>
  );
}

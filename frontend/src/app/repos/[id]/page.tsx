"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  AlertTriangle,
  ArrowRight,
  Boxes,
  CheckCircle2,
  Clock3,
  Database,
  FileCode2,
  GitBranch,
  GitCommit,
  HardDrive,
  Network,
  RefreshCw,
  Settings2,
  ShieldCheck,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ActivityDigest, PlainEnglishProgress } from "@/components/ActivityDigest";
import { ArchitectureGraph } from "@/components/graph/ArchitectureGraph";
import { PageHeader } from "@/components/PageHeader";
import { useRepository } from "@/components/RepositoryContext";
import { api, type RepositoryOverview } from "@/lib/api";
import { formatBytes, formatDate, formatDateTime, shortSha } from "@/lib/utils";

export default function RepositoryDashboard() {
  const params = useParams();
  const router = useRouter();
  const repoId = params.id as string;
  const { selectedBranch, branches, refresh, selectBranch, loading: repositoryLoading, error: repositoryError } = useRepository();
  const overviewKey = JSON.stringify([repoId, selectedBranch]);
  const [overviewState, setOverviewState] = useState<{ key: string; overview: RepositoryOverview } | null>(null);
  const [loadingState, setLoadingState] = useState({ key: overviewKey, loading: true });
  const [errorState, setErrorState] = useState<{ key: string; error: string | null }>({ key: overviewKey, error: null });
  const [syncState, setSyncState] = useState({ key: overviewKey, syncing: false, message: null as string | null });
  const overviewRequestRef = useRef(0);
  const activeBranchRef = useRef(selectedBranch);
  const overviewKeyRef = useRef(overviewKey);
  activeBranchRef.current = selectedBranch;
  overviewKeyRef.current = overviewKey;
  const overview = overviewState?.key === overviewKey ? overviewState.overview : null;
  const loading = loadingState.key === overviewKey ? loadingState.loading : Boolean(selectedBranch);
  const error = errorState.key === overviewKey ? errorState.error : null;
  const syncing = syncState.key === overviewKey && syncState.syncing;
  const syncMessage = syncState.key === overviewKey ? syncState.message : null;

  const fetchOverview = useCallback(async () => {
    if (!selectedBranch || activeBranchRef.current !== selectedBranch || overviewKey !== overviewKeyRef.current) {
      if (activeBranchRef.current === selectedBranch && overviewKey === overviewKeyRef.current) {
        overviewRequestRef.current += 1;
        setOverviewState(null);
        setErrorState({ key: overviewKey, error: null });
        setLoadingState({ key: overviewKey, loading: false });
      }
      return;
    }
    const requestId = ++overviewRequestRef.current;
    try {
      const next = await api.getOverview(repoId, selectedBranch);
      if (requestId !== overviewRequestRef.current || activeBranchRef.current !== selectedBranch || overviewKey !== overviewKeyRef.current) return;
      setOverviewState({ key: overviewKey, overview: next });
      setErrorState({ key: overviewKey, error: null });
    } catch (e) {
      if (requestId === overviewRequestRef.current && activeBranchRef.current === selectedBranch && overviewKey === overviewKeyRef.current) {
        setErrorState({ key: overviewKey, error: e instanceof Error ? e.message : "Failed to load repository" });
      }
    } finally {
      if (requestId === overviewRequestRef.current && activeBranchRef.current === selectedBranch && overviewKey === overviewKeyRef.current) {
        setLoadingState({ key: overviewKey, loading: false });
      }
    }
  }, [repoId, selectedBranch, overviewKey]);

  useEffect(() => {
    setLoadingState({ key: overviewKey, loading: true });
    setOverviewState(null);
    setErrorState({ key: overviewKey, error: null });
    void fetchOverview();
    if (!selectedBranch) return;
    const interval = window.setInterval(() => void fetchOverview(), 60_000);
    return () => {
      window.clearInterval(interval);
      overviewRequestRef.current += 1;
    };
  }, [fetchOverview, selectedBranch, overviewKey]);

  const handleSync = async () => {
    const branchAtStart = selectedBranch;
    const keyAtStart = overviewKey;
    setSyncState({ key: keyAtStart, syncing: true, message: null });
    try {
      await api.syncRepo(repoId);
      if (activeBranchRef.current !== branchAtStart || overviewKeyRef.current !== keyAtStart) return;
      setSyncState({ key: keyAtStart, syncing: true, message: "Sync requested. New commits will appear as branch analysis completes." });
      await Promise.all([fetchOverview(), refresh()]);
    } catch (e) {
      if (activeBranchRef.current === branchAtStart && overviewKeyRef.current === keyAtStart) {
        setSyncState({ key: keyAtStart, syncing: false, message: e instanceof Error ? e.message : "Sync failed" });
      }
    } finally {
      if (activeBranchRef.current === branchAtStart && overviewKeyRef.current === keyAtStart) {
        setSyncState((current) => ({ ...current, syncing: false }));
      }
    }
  };

  if (loading && !overview) {
    return (
      <div className="mx-auto max-w-7xl space-y-4 px-4 py-8">
        <div className="prism-surface h-40 animate-pulse" />
        <div className="grid gap-4 sm:grid-cols-3">{[0, 1, 2].map((item) => <div key={item} className="prism-surface h-28 animate-pulse" />)}</div>
      </div>
    );
  }

  if (repositoryError && !overview) {
    return (
      <div className="mx-auto max-w-7xl px-4 py-8">
        <p className="text-sm text-prism-danger">{repositoryError}</p>
        <Button variant="outline" className="mt-4" onClick={() => router.push("/")}>Back to repositories</Button>
      </div>
    );
  }

  if (!repositoryLoading && !selectedBranch) {
    // Only show "no branches" error if we have zero branches at all
    // Otherwise, dashboard will load in degraded mode
    const hasBranches = branches && branches.length > 0;
    
    if (!hasBranches) {
      return (
        <div className="mx-auto max-w-7xl space-y-3 px-4 py-8">
          <GitBranch className="h-5 w-5 text-prism-mint" />
          <p className="text-sm text-slate-300">No accessible branch is available to summarize.</p>
          <p className="text-xs text-prism-text-muted">Sync the repository or restore branch access, then refresh this page.</p>
          <Button variant="outline" className="mt-2" onClick={() => router.push(`/repos/${repoId}/branches`)}>Open branches</Button>
        </div>
      );
    }
    
    // If we have branches but none selected, auto-select the first one (don't show error)
    const firstBranch = branches[0];
    if (firstBranch && !selectedBranch) {
      void selectBranch(firstBranch.name);
      return null; // Will re-render with selected branch
    }
  }

  if (error || !overview) {
    return (
      <div className="mx-auto max-w-7xl px-4 py-8">
        <p className="text-sm text-prism-danger">{error || "Repository not found"}</p>
        <Button variant="outline" className="mt-4" onClick={() => router.push("/")}>Back to repositories</Button>
      </div>
    );
  }

  const repo = overview.repository;
  const latest = overview.recent_commits[0];
  const branch = branches.find((item) => item.name === overview.selected_branch);
  const branchQuery = `?branch=${encodeURIComponent(overview.selected_branch)}`;
  const latestHref = latest ? `/repos/${repoId}/commits/${latest.full_sha}${branchQuery}` : `/repos/${repoId}/timeline${branchQuery}`;
  const affected = Array.from(new Set(latest?.explanation_detail?.affected_components ?? latest?.explanation_detail?.breakdown?.flatMap((point) => point.files) ?? [])).slice(0, 5);

  return (
    <div className="mx-auto max-w-7xl space-y-5 px-4 py-6">
      <PageHeader
        eyebrow="Repository intelligence"
        title={repo.full_name}
        description="Start with the latest change, then follow its evidence into the branch history and code architecture."
        meta={
          <>
            <span className="prism-chip"><GitBranch className="h-3 w-3 text-prism-mint" />{overview.selected_branch}</span>
            <span className="prism-chip">snapshot {shortSha(overview.commit_sha)}</span>
            <Badge variant={overview.analysis_current ? "success" : "warning"}>{overview.analysis_current ? "analysis current" : "analysis pending"}</Badge>
            {syncMessage && <span className="prism-chip text-prism-mint"><CheckCircle2 className="h-3 w-3" />{syncMessage}</span>}
          </>
        }
        actions={
          <>
            <Button variant="outline" size="sm" onClick={() => void handleSync()} disabled={syncing}><RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />{syncing ? "Syncing…" : "Sync"}</Button>
            <Button variant="outline" size="sm" onClick={() => router.push(`/repos/${repoId}/settings${branchQuery}`)}><Settings2 className="mr-1.5 h-3.5 w-3.5" />Settings</Button>
            <Button size="sm" onClick={() => router.push(`/repos/${repoId}/timeline${branchQuery}`)}><Clock3 className="mr-1.5 h-3.5 w-3.5" />History</Button>
          </>
        }
      />

      <section className="prism-hero overflow-hidden border-prism-mint/25 px-5 py-5 sm:px-6">
        <div className="flex flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="prism-eyebrow">Latest commit</span>
              {latest?.category && <Badge variant="outline" className="text-[9px]">{latest.category}</Badge>}
              {branch?.review_state && <Badge variant="secondary" className="text-[9px]">review: {branch.review_state.replace(/_/g, " ")}</Badge>}
            </div>
            <h2 className="mt-3 max-w-4xl text-[19px] font-medium leading-relaxed text-slate-50 sm:text-[22px]">
              {latest?.explanation || latest?.message || (
                branch?.commit_count
                  ? `${branch.commit_count.toLocaleString()} commits detected; branch history is still being recorded.`
                  : "No commits have been recorded for this branch yet."
              )}
            </h2>
            {latest && (
              <>
                <p className="mt-2 truncate font-mono text-[11px] text-slate-500" title={latest.message}>{latest.message}</p>
                <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500">
                  <span>{latest.author}</span><span>{formatDateTime(latest.committed_at)}</span><span className="font-mono">{latest.sha}</span>
                </div>
                {affected.length > 0 && (
                  <div className="mt-4">
                    <p className="prism-eyebrow mb-1.5">Important affected components</p>
                    <div className="flex flex-wrap gap-1.5">{affected.map((component) => <span key={component} className="max-w-full truncate rounded-md border border-sky-400/20 bg-sky-400/[0.05] px-2 py-1 font-mono text-[10px] text-sky-200">{component}</span>)}</div>
                  </div>
                )}
              </>
            )}
          </div>
          <div className="flex shrink-0 flex-col gap-2 sm:flex-row lg:flex-col">
            <Button asChild size="sm"><Link href={latestHref}>Open full evidence<ArrowRight className="ml-1.5 h-3.5 w-3.5" /></Link></Button>
            {latest && <Button asChild variant="outline" size="sm"><Link href={`/repos/${repoId}/architecture?commit=${encodeURIComponent(latest.full_sha)}&branch=${encodeURIComponent(overview.selected_branch)}`}><Network className="mr-1.5 h-3.5 w-3.5" />Impact map</Link></Button>}
          </div>
        </div>
      </section>

      <ActivityDigest
        key={overview.selected_branch}
        repoId={repoId}
        branch={overview.selected_branch}
        detectedCommitCount={branch?.commit_count}
      />
      <PlainEnglishProgress repoId={repoId} onSettled={fetchOverview} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard icon={<FileCode2 className="h-3.5 w-3.5" />} label="Files" value={overview.total_files} />
        <StatCard icon={<Boxes className="h-3.5 w-3.5" />} label="Code parts" value={overview.total_symbols} />
        <StatCard icon={<Network className="h-3.5 w-3.5" />} label="Evidence links" value={overview.total_relationships} />
        <StatCard icon={<GitCommit className="h-3.5 w-3.5" />} label="Recent commits" value={overview.recent_commits.length} />
      </div>

      <Card className="prism-reveal overflow-hidden border-sky-400/20 bg-gradient-to-br from-sky-400/[0.055] via-white/[0.018] to-prism-mint/[0.035]">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="flex items-center gap-2"><HardDrive className="h-4 w-4 text-prism-mint" />Repository storage</CardTitle>
              <p className="mt-1 max-w-2xl text-xs leading-relaxed text-prism-text-muted">Cached local measurements. Source size is the selected branch snapshot; mirror size includes the full Git history stored on this machine.</p>
            </div>
            <Badge variant={overview.storage.status === "ready" ? "success" : overview.storage.status === "stale" ? "warning" : "secondary"} className="text-[9px]">
              {overview.storage.status === "ready" ? "ready" : overview.storage.status === "stale" ? "snapshot changed" : "measuring"}
            </Badge>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="prism-surface group relative overflow-hidden p-4 transition-colors hover:border-sky-400/30">
              <div className="flex items-center justify-between gap-3">
                <span className="prism-eyebrow flex items-center gap-1.5"><FileCode2 className="h-3 w-3 text-sky-300" />{overview.storage.status === "stale" ? "Last analyzed source" : "Source snapshot"}</span>
                <span className="font-mono text-[9px] text-slate-600">{shortSha(overview.storage.snapshot_sha)}</span>
              </div>
              <p className="mt-3 text-[28px] font-semibold leading-none tabular-nums text-slate-50">{overview.storage.source_bytes === null ? "Measuring…" : formatBytes(overview.storage.source_bytes)}</p>
              <p className="mt-2 text-[11px] text-slate-500">{overview.storage.source_file_count === null ? "Git files at the analyzed commit" : `${overview.storage.source_file_count.toLocaleString()} Git files at the analyzed commit`}</p>
            </div>
            <div className="prism-surface group relative overflow-hidden p-4 transition-colors hover:border-prism-mint/30">
              <div className="flex items-center justify-between gap-3">
                <span className="prism-eyebrow flex items-center gap-1.5"><Database className="h-3 w-3 text-prism-mint" />Local Git mirror</span>
                <span className="font-mono text-[9px] text-slate-600">persistent</span>
              </div>
              <p className="mt-3 text-[28px] font-semibold leading-none tabular-nums text-slate-50">{overview.storage.mirror_bytes === null ? "Measuring…" : formatBytes(overview.storage.mirror_bytes)}</p>
              <p className="mt-2 text-[11px] text-slate-500">History and Git objects stored by CommitSense</p>
            </div>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-3 text-[10px] text-slate-500" aria-live="polite">
            <span className="flex items-center gap-1.5">
              {overview.storage.status === "ready" ? <CheckCircle2 className="h-3 w-3 text-emerald-300" /> : overview.storage.status === "stale" ? <AlertTriangle className="h-3 w-3 text-amber-300" /> : <Clock3 className="h-3 w-3 text-sky-300" />}
              {overview.storage.status === "ready" ? "Ready for this snapshot. Opening the dashboard reuses these cached sizes." : overview.storage.status === "stale" ? "The branch head moved. Fresh source size appears after snapshot analysis completes." : "Sizes are measured in the background; opening the dashboard does not rescan disk."}
            </span>
            <span>Local CommitSense storage, not a provider size estimate.</span>
          </div>
        </CardContent>
      </Card>

      <Card className="overflow-hidden">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle className="flex items-center gap-2"><Network className="h-4 w-4 text-prism-mint" />Architecture at this branch head</CardTitle><p className="mt-1 text-xs text-prism-text-muted">A snapshot-specific map. Open the full view to search parts, inspect evidence, and follow source links.</p></div>
            <Button asChild variant="outline" size="sm"><Link href={`/repos/${repoId}/architecture?branch=${encodeURIComponent(overview.selected_branch)}`}>Open architecture<ArrowRight className="ml-1.5 h-3.5 w-3.5" /></Link></Button>
          </div>
        </CardHeader>
        <CardContent>
          {overview.commit_sha ? (
            <ArchitectureGraph repoId={repoId} repoName={repo.full_name} branch={overview.selected_branch} className="h-[520px] w-full" />
          ) : (
            <div className="flex h-52 flex-col items-center justify-center gap-2 px-6 text-center">
              <Network className="h-5 w-5 text-prism-mint" />
              <p className="text-sm text-slate-300">No analyzed snapshot is available for this branch yet.</p>
              <p className="max-w-lg text-xs text-prism-text-muted">
                {overview.index_version?.errors[0] || "Sync or finish branch analysis to draw architecture. Stored commit history remains available."}
              </p>
            </div>
          )}
        </CardContent>
      </Card>

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1.35fr)_minmax(280px,0.65fr)]">
        <Card>
          <CardHeader className="pb-3"><div className="flex items-center justify-between gap-2"><CardTitle className="flex items-center gap-2"><GitCommit className="h-4 w-4 text-prism-mint" />Recent branch history</CardTitle><Link href={`/repos/${repoId}/timeline${branchQuery}`} className="text-[11px] text-prism-mint">View all<ArrowRight className="ml-1 inline h-3 w-3" /></Link></div></CardHeader>
          <CardContent className="space-y-1">
            {overview.recent_commits.slice(0, 6).map((commit) => (
              <div key={commit.full_sha} className="prism-row px-3 py-2.5">
                <Link href={`/repos/${repoId}/commits/${commit.full_sha}?branch=${encodeURIComponent(overview.selected_branch)}`} className="block rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-prism-mint">
                <p className="text-[10px] font-medium text-slate-500">Committed by {commit.author || "Unknown author"}</p>
                <p className="mt-1 line-clamp-2 text-[13px] font-medium leading-relaxed text-slate-200">{commit.message}</p>
                </Link>
                <p className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-slate-600">
                  <span><span className="font-semibold uppercase tracking-wide">Short SHA</span> <span className="font-mono">{commit.sha}</span></span>
                  {commit.external_commit_url && <a href={commit.external_commit_url} target="_blank" rel="noopener noreferrer" className="text-sky-300 hover:text-sky-200">View Original Commit ↗</a>}
                  <span>{formatDate(commit.committed_at)}</span>
                </p>
              </div>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3"><CardTitle>Snapshot notes</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            <div className="flex items-center justify-between text-xs"><span className="text-slate-500">Analyzer</span><span className="font-mono text-[10px] text-slate-400">{overview.index_version?.analyzer_version ?? overview.index_status}</span></div>
            <div className="flex items-center justify-between text-xs"><span className="text-slate-500">Branch head</span><span className="font-mono text-[10px] text-slate-400">{shortSha(overview.branch_head_commit_sha)}</span></div>
            {overview.frequently_changed.length > 0 && (
              <div className="border-t border-white/[0.06] pt-3"><p className="prism-eyebrow mb-2">Frequently touched in recent stored history</p><div className="space-y-2">{overview.frequently_changed.slice(0, 5).map((file) => <div key={file.file_path} className="flex items-center gap-2"><span className="min-w-0 flex-1 truncate font-mono text-[10px] text-slate-400">{file.file_path}</span><span className="text-[10px] text-slate-600">{file.change_count}×</span><Badge variant={file.status === "active" ? "success" : "secondary"} className="text-[8px]">{file.status === "active" ? "linked" : "limited evidence"}</Badge></div>)}</div></div>
            )}
            {(overview.index_version?.errors.length || overview.index_version?.warnings.length || 0) > 0 && (
              <details className="border-t border-white/[0.06] pt-3"><summary className="cursor-pointer text-xs text-amber-300">Analysis warnings</summary><div className="mt-2 space-y-1 text-[10px] text-slate-500">{overview.index_version?.errors.map((item) => <p key={item}>{item}</p>)}{overview.index_version?.warnings.map((item) => <p key={item}>{item}</p>)}</div></details>
            )}
          </CardContent>
        </Card>
      </div>

      {!overview.analysis_current && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-400/20 bg-amber-400/[0.045] px-3 py-2.5 text-xs text-amber-200/80"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />This branch head has not finished current analysis. History may update as the snapshot job completes.</div>
      )}
    </div>
  );
}

function StatCard({ icon, label, value }: { icon: React.ReactNode; label: string; value: number }) {
  return (
    <div className="prism-surface px-4 py-4">
      <div className="flex items-center gap-2"><span className="text-prism-mint">{icon}</span><span className="prism-eyebrow">{label}</span></div>
      <p className="mt-3 text-2xl font-semibold tabular-nums text-slate-100">{value.toLocaleString()}</p>
    </div>
  );
}

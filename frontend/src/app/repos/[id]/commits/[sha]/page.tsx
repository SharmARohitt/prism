"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Check,
  Clock3,
  Copy,
  ExternalLink,
  FileCode2,
  GitBranch,
  GitCommitHorizontal,
  History,
  Loader2,
  Network,
  RefreshCw,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { CommitExplanation } from "@/components/CommitExplanation";
import { PageHeader } from "@/components/PageHeader";
import { useRepository } from "@/components/RepositoryContext";
import {
  api,
  type CommitDetail,
  type CommitExplanationDetail,
  type CommitSource,
  type ExplanationVersion,
} from "@/lib/api";
import { cn, formatDateTime, shortSha } from "@/lib/utils";
import {
  buildCommitSourceHref,
  canOpenSourcePath,
  firstChangedLineRange,
  normalizeSourceRange,
} from "@/lib/sourceLinks";

export default function CommitDetailPage() {
  const params = useParams();
  const searchParams = useSearchParams();
  const router = useRouter();
  const repoId = params.id as string;
  const sha = params.sha as string;
  const { repo, selectedBranch } = useRepository();
  const branch = selectedBranch ?? undefined;
  const requestedFile = searchParams.get("file");
  const requestedStart = searchParams.get("start");
  const requestedEnd = searchParams.get("end");
  const requestKey = JSON.stringify([repoId, sha, branch]);

  const [commitState, setCommitState] = useState<{ key: string; commit: CommitDetail } | null>(null);
  const [versionsState, setVersionsState] = useState<{ key: string; items: ExplanationVersion[] } | null>(null);
  const [historyStatus, setHistoryStatus] = useState({ key: requestKey, loading: true, error: null as string | null });
  const [viewedVersionState, setViewedVersionState] = useState<{ key: string; version: ExplanationVersion } | null>(null);
  const [loadingState, setLoadingState] = useState({ key: requestKey, loading: true });
  const [errorState, setErrorState] = useState<{ key: string; error: string | null }>({ key: requestKey, error: null });
  const [actionState, setActionState] = useState({ key: requestKey, regenerating: false, error: null as string | null, copied: false });
  const [sourceState, setSourceState] = useState<{ key: string; source: CommitSource } | null>(null);
  const [sourceStatus, setSourceStatus] = useState({ key: "", loading: false, error: null as string | null });
  const commitRequestRef = useRef(0);
  const historyRequestRef = useRef(0);
  const sourceRequestRef = useRef(0);
  const actionRequestRef = useRef(0);
  const autoRefreshKeyRef = useRef("");
  const requestKeyRef = useRef(requestKey);
  requestKeyRef.current = requestKey;

  const commit = commitState?.key === requestKey ? commitState.commit : null;
  const versions = versionsState?.key === requestKey ? versionsState.items : [];
  const historyLoading = historyStatus.key === requestKey && historyStatus.loading;
  const historyError = historyStatus.key === requestKey ? historyStatus.error : null;
  const viewedVersion = viewedVersionState?.key === requestKey ? viewedVersionState.version : null;
  const loading = loadingState.key === requestKey ? loadingState.loading : true;
  const error = errorState.key === requestKey ? errorState.error : null;
  const regenerating = actionState.key === requestKey && actionState.regenerating;
  const actionError = actionState.key === requestKey ? actionState.error : null;
  const copied = actionState.key === requestKey && actionState.copied;

  const loadHistory = useCallback(async () => {
    const requestId = ++historyRequestRef.current;
    setHistoryStatus({ key: requestKey, loading: true, error: null });
    try {
      const history = await api.getExplanationHistory(repoId, sha, branch);
      if (requestId === historyRequestRef.current && requestKey === requestKeyRef.current) {
        setVersionsState({ key: requestKey, items: history.items });
        setHistoryStatus({ key: requestKey, loading: false, error: null });
      }
    } catch (e) {
      if (requestId === historyRequestRef.current && requestKey === requestKeyRef.current) {
        setHistoryStatus({
          key: requestKey,
          loading: false,
          error: e instanceof Error ? e.message : "Could not load explanation history.",
        });
      }
    }
  }, [repoId, sha, branch, requestKey]);

  const load = useCallback(async () => {
    const requestId = ++commitRequestRef.current;
    setLoadingState({ key: requestKey, loading: true });
    setErrorState({ key: requestKey, error: null });
    setViewedVersionState(null);
    void loadHistory();

    try {
      const detail = await api.getCommitDetail(repoId, sha, branch);
      if (requestId !== commitRequestRef.current || requestKey !== requestKeyRef.current) return;
      setCommitState({ key: requestKey, commit: detail });
    } catch (e) {
      if (requestId === commitRequestRef.current && requestKey === requestKeyRef.current) {
        setCommitState(null);
        setErrorState({ key: requestKey, error: e instanceof Error ? e.message : "Failed to load commit" });
      }
    } finally {
      if (requestId === commitRequestRef.current && requestKey === requestKeyRef.current) {
        setLoadingState({ key: requestKey, loading: false });
      }
    }
  }, [repoId, sha, branch, requestKey, loadHistory]);

  useEffect(() => {
    void load();
    return () => {
      commitRequestRef.current += 1;
      historyRequestRef.current += 1;
    };
  }, [load]);

  useEffect(() => {
    if (
      loading
      || !commit?.explanation_needs_refresh
      || autoRefreshKeyRef.current === requestKey
    ) {
      return;
    }

    autoRefreshKeyRef.current = requestKey;
    const requestId = ++actionRequestRef.current;
    setActionState({ key: requestKey, regenerating: true, error: null, copied: false });
    void api.explainCommit(repoId, sha, false, branch)
      .then((generated) => {
        if (requestId !== actionRequestRef.current || requestKey !== requestKeyRef.current) return;
        setViewedVersionState(null);
        setCommitState((current) => current?.key === requestKey
          ? {
              key: requestKey,
              commit: {
                ...current.commit,
                explanation: generated.explanation,
                explanation_model: generated.model,
                explanation_analyzer_version: generated.analyzer_version,
                explanation_fallback_reason: generated.fallback_reason,
                explanation_detail: generated.detail,
                explanation_generation: generated.generation,
                explanation_needs_refresh: false,
              },
            }
          : current);
        void loadHistory();
      })
      .catch((e) => {
        if (requestId === actionRequestRef.current && requestKey === requestKeyRef.current) {
          setActionState((current) => ({
            ...current,
            error: e instanceof Error ? e.message : "Could not refresh the outdated explanation.",
          }));
        }
      })
      .finally(() => {
        if (requestId === actionRequestRef.current && requestKey === requestKeyRef.current) {
          setActionState((current) => ({ ...current, regenerating: false }));
        }
      });
  }, [loading, commit?.explanation_needs_refresh, repoId, sha, branch, requestKey, loadHistory]);

  const sourceSelection = useMemo(() => {
    if (!commit) return null;
    const defaultChange = commit.changes.find((change) => canOpenSourcePath(change.path) && change.status !== "deleted")
      ?? commit.changes.find((change) => canOpenSourcePath(change.path));
    const filePath = canOpenSourcePath(requestedFile) ? requestedFile : defaultChange?.path;
    if (!filePath) return null;
    const change = commit.changes.find((item) => item.path === filePath);
    const hunkRange = change ? firstChangedLineRange(change) : null;
    const hasRequestedRange = requestedStart != null || requestedEnd != null;
    const range = hasRequestedRange ? normalizeSourceRange(requestedStart, requestedEnd, hunkRange) : hunkRange;
    return { filePath, range, deleted: change?.status === "deleted" };
  }, [commit, requestedFile, requestedStart, requestedEnd]);

  const sourceKey = JSON.stringify([requestKey, sourceSelection?.filePath, sourceSelection?.range]);
  const source = sourceState?.key === sourceKey ? sourceState.source : null;
  const sourceLoading = sourceStatus.key === sourceKey && sourceStatus.loading;
  const sourceError = sourceStatus.key === sourceKey ? sourceStatus.error : null;
  const sourceKeyRef = useRef(sourceKey);
  sourceKeyRef.current = sourceKey;

  useEffect(() => {
    const requestId = ++sourceRequestRef.current;
    if (!sourceSelection || sourceSelection.deleted || !canOpenSourcePath(sourceSelection.filePath)) {
      setSourceState(null);
      setSourceStatus({
        key: sourceKey,
        loading: false,
        error: sourceSelection?.deleted ? "This file was deleted in the commit. The exact patch is shown below." : null,
      });
      return;
    }
    setSourceState(null);
    setSourceStatus({ key: sourceKey, loading: true, error: null });
    api
      .getCommitSource(
        repoId,
        sha,
        sourceSelection.filePath,
        sourceSelection.range?.start ?? 1,
        sourceSelection.range?.end ?? 400,
      )
      .then((next) => {
        if (requestId === sourceRequestRef.current && sourceKey === sourceKeyRef.current) {
          setSourceState({ key: sourceKey, source: next });
          setSourceStatus({ key: sourceKey, loading: false, error: null });
        }
      })
      .catch((e) => {
        if (requestId === sourceRequestRef.current && sourceKey === sourceKeyRef.current) {
          setSourceState(null);
          setSourceStatus({ key: sourceKey, loading: false, error: e instanceof Error ? e.message : "Source is unavailable" });
        }
      });
    return () => {
      sourceRequestRef.current += 1;
    };
  }, [repoId, sha, sourceKey, sourceSelection?.deleted, sourceSelection?.filePath, sourceSelection?.range?.end, sourceSelection?.range?.start]);

  const openChange = (change: CommitDetail["changes"][number]) => {
    const href = buildCommitSourceHref({
      repoId,
      commitSha: sha,
      filePath: change.path,
      branch,
      ...(firstChangedLineRange(change) ?? {}),
    });
    if (href) router.replace(href, { scroll: false });
  };

  const regenerate = async () => {
    const requestId = ++actionRequestRef.current;
    setActionState({ key: requestKey, regenerating: true, error: null, copied: false });
    try {
      const generated = await api.explainCommit(repoId, sha, true, branch);
      if (requestId !== actionRequestRef.current || requestKey !== requestKeyRef.current) return;
      setViewedVersionState(null);
      setCommitState((current) => current?.key === requestKey
        ? {
            key: requestKey,
            commit: {
              ...current.commit,
              explanation: generated.explanation,
              explanation_model: generated.model,
              explanation_analyzer_version: generated.analyzer_version,
              explanation_fallback_reason: generated.fallback_reason,
              explanation_detail: generated.detail,
              explanation_generation: generated.generation,
              explanation_needs_refresh: false,
            },
          }
        : current);
      void loadHistory();
    } catch (e) {
      if (requestId === actionRequestRef.current && requestKey === requestKeyRef.current) {
        setActionState((current) => ({ ...current, error: e instanceof Error ? e.message : "Could not generate a new explanation" }));
      }
    } finally {
      if (requestId === actionRequestRef.current && requestKey === requestKeyRef.current) {
        setActionState((current) => ({ ...current, regenerating: false }));
      }
    }
  };

  const copySha = async () => {
    try {
      await navigator.clipboard.writeText(sha);
      if (requestKey !== requestKeyRef.current) return;
      setActionState((current) => ({ ...current, copied: true, error: null }));
      window.setTimeout(() => {
        if (requestKey === requestKeyRef.current) setActionState((current) => ({ ...current, copied: false }));
      }, 1500);
    } catch {
      if (requestKey === requestKeyRef.current) {
        setActionState((current) => ({ ...current, error: "Clipboard access was refused. The full commit ID is shown below." }));
      }
    }
  };

  const explanation = useMemo(() => {
    if (!commit) return null;
    if (viewedVersion) return completeDetail(viewedVersion.detail, viewedVersion.summary);
    return commit.explanation_detail ?? null;
  }, [commit, viewedVersion]);

  if (loading && !commit) {
    return (
      <div className="mx-auto max-w-7xl px-4 py-8">
        <div className="flex items-center gap-2 text-sm text-prism-text-muted"><Loader2 className="h-4 w-4 animate-spin" />Loading commit evidence…</div>
      </div>
    );
  }

  if (error || !commit) {
    return (
      <div className="mx-auto max-w-7xl space-y-4 px-4 py-8">
        <Button variant="outline" size="sm" onClick={() => router.push(`/repos/${repoId}/timeline${branch ? `?branch=${encodeURIComponent(branch)}` : ""}`)}><ArrowLeft className="mr-1.5 h-3.5 w-3.5" />Back to timeline</Button>
        <p className="text-sm text-prism-danger">{error || "Commit not found"}</p>
      </div>
    );
  }

  const summary = viewedVersion?.summary ?? explanation?.summary ?? commit.explanation;
  const model = viewedVersion?.model ?? commit.explanation_model;
  const fallbackReason = viewedVersion?.fallback_reason ?? commit.explanation_fallback_reason;
  const fallbackNotice = fallbackReason
    ? explanationFallbackMessage(fallbackReason)
    : null;
  const originalGeneration = versions.length ? Math.min(...versions.map((version) => version.generation)) : null;
  const currentGeneration = commit.explanation_generation
    ?? versions.find((version) => version.is_current && version.branch_context === (branch ?? null))?.generation;
  const reviewQuestions = toStringList(commit.security_review?.questions);
  const reviewControls = toStringList(commit.security_review?.controls);
  const reviewLimitations = toStringList(commit.security_review?.limitations);
  const selectedChange = commit.changes.find((change) => change.path === sourceSelection?.filePath);
  const timelineHref = `/repos/${repoId}/timeline${branch ? `?branch=${encodeURIComponent(branch)}` : ""}`;
  const architectureParams = new URLSearchParams({ commit: sha });
  if (branch) architectureParams.set("branch", branch);
  const architectureHref = `/repos/${repoId}/architecture?${architectureParams.toString()}`;

  return (
    <div className="mx-auto max-w-7xl space-y-3 px-4 py-6">
      <nav aria-label="Commit navigation" className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <Button variant="ghost" size="sm" className="-ml-2 shrink-0 text-prism-text-muted" onClick={() => router.push(timelineHref)}>
          <ArrowLeft className="mr-1.5 h-3.5 w-3.5" />Back to Timeline
        </Button>
        <div className="flex min-w-0 basis-full flex-1 items-center gap-2 overflow-hidden text-xs text-prism-text-muted sm:basis-auto">
          <span aria-hidden="true" className="shrink-0 text-slate-600">/</span>
          <span className="max-w-[28vw] truncate font-medium text-slate-300 sm:max-w-[220px]" title={repo?.full_name ?? "Repository"}>
            {repo?.full_name ?? "Repository"}
          </span>
        </div>
      </nav>

      <PageHeader
        eyebrow="Original commit message"
        title={<span className="break-words text-[16px] font-semibold leading-snug sm:text-[18px]">{commit.message.split(/\r?\n/, 1)[0] || commit.message_headline || "Commit message unavailable"}</span>}
        description={`Committed by ${commit.author_name?.trim() || "Unknown author"}`}
        meta={
          <>
            {branch && <span className="prism-chip"><GitBranch className="h-3 w-3 text-prism-mint" />{branch}</span>}
            <span className="prism-chip"><Clock3 className="h-3 w-3" />{formatDateTime(commit.committed_at)}</span>
            <Badge variant="outline">{commit.category}</Badge>
            {commit.security_relevant && <Badge variant="warning"><ShieldCheck className="h-3 w-3" />security-relevant</Badge>}
            {commit.branch_context && !commit.branch_context.analysis_current && <Badge variant="warning">branch analysis pending</Badge>}
          </>
        }
        actions={
          <>
            <span
              className="inline-flex items-center gap-1.5 rounded border border-white/[0.07] bg-black/20 px-2 py-1.5"
              title={`Full SHA: ${commit.sha}`}
            >
              <span className="text-[9px] font-semibold uppercase tracking-wide text-slate-600">Short SHA</span>
              <code className="font-mono text-[10px] text-slate-400">{shortSha(commit.sha)}</code>
            </span>
            <Button size="sm" onClick={() => void regenerate()} disabled={regenerating}>
              {regenerating ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Sparkles className="mr-1.5 h-3.5 w-3.5" />}{regenerating ? "Analyzing…" : "Explain Again"}
            </Button>
          </>
        }
      />

      {actionError && <p className="rounded-lg border border-prism-danger/25 bg-prism-danger/[0.06] px-3 py-2 text-xs text-prism-danger">{actionError}</p>}
      {fallbackNotice && <p className="rounded-lg border border-amber-400/20 bg-amber-400/[0.045] px-3 py-2 text-xs text-amber-200">{fallbackNotice}</p>}

      <Card className="border-prism-mint/25">
        <CardContent className="pt-5">
          <div>
            <div className="flex items-center justify-between gap-3">
              <h2 className="text-[20px] font-semibold tracking-tight text-slate-50 sm:text-[22px]">
                Engineering Intelligence
              </h2>
              {viewedVersion && (
                <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => setViewedVersionState(null)}>
                  Viewing generation {viewedVersion.generation} · return to current
                </Button>
              )}
            </div>
            <p className="mt-2 min-w-0 whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-base leading-relaxed text-slate-100 sm:text-lg">
              {summary || "Open the recorded source and exact patch below to inspect this change."}
            </p>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-white/[0.06] pt-3 text-[10px] text-slate-500">
            <span className="rounded border border-white/[0.07] bg-black/20 px-2 py-1">
              {commit.files_changed_count} files
            </span>
            <span className="rounded border border-white/[0.07] bg-black/20 px-2 py-1">
              +{commit.stats_additions} / -{commit.stats_deletions}
            </span>
            <div className="flex min-w-0 flex-wrap items-center gap-1.5 rounded border border-white/[0.07] bg-black/20 px-2 py-1">
              <span className="shrink-0 font-semibold uppercase tracking-wide text-slate-600">Full SHA</span>
              <code className="break-all font-mono text-slate-400">{commit.sha}</code>
              <button
                type="button"
                onClick={() => void copySha()}
                className="inline-flex shrink-0 items-center gap-1 text-slate-500 hover:text-prism-mint"
                aria-label="Copy full commit SHA"
              >
                {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                {copied ? "Copied" : "Copy"}
              </button>
            </div>
            {commit.external_commit_url && (
              <a
                href={commit.external_commit_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-sky-300 hover:text-sky-200"
              >
                View Original Commit <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>
          {explanation && (
            <div className="mt-4 border-t border-white/[0.06] pt-4">
              <CommitExplanation detail={explanation} model={model} className="min-w-0 break-words" />
            </div>
          )}
        </CardContent>
      </Card>

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_310px]">
        <div className="min-w-0 space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="flex items-center gap-2"><FileCode2 className="h-4 w-4 text-prism-mint" />Source & diff</CardTitle>
                <Link href={architectureHref}>
                  <Button variant="outline" size="sm"><Network className="mr-1.5 h-3.5 w-3.5" />Open impact map</Button>
                </Link>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              {commit.changes.length === 0 ? (
                <p className="text-sm text-prism-text-muted">No exact file changes have been stored for this commit.</p>
              ) : (
                <div className="grid gap-4 xl:grid-cols-[240px_minmax(0,1fr)]">
                  <div className="max-h-[520px] space-y-1 overflow-y-auto rounded-lg border border-white/[0.07] p-1.5">
                    {commit.changes.map((change) => (
                      <button
                        key={change.path}
                        onClick={() => openChange(change)}
                        className={cn(
                          "w-full rounded-md px-2 py-2 text-left transition-colors",
                          sourceSelection?.filePath === change.path ? "bg-prism-mint/10 text-prism-mint" : "text-slate-400 hover:bg-white/5",
                        )}
                      >
                        <span className="block truncate font-mono text-[11px]">{change.path}</span>
                        <span className="mt-0.5 block text-[9px] uppercase tracking-wide text-slate-600">{change.status} · +{change.additions} / -{change.deletions}</span>
                      </button>
                    ))}
                  </div>
                  <div className="min-w-0 space-y-3">
                    {sourceLoading && <div className="flex items-center gap-2 text-xs text-prism-text-muted"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading source at this commit…</div>}
                    {sourceError && <p className="flex items-start gap-2 text-xs text-amber-300"><AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{sourceError}</p>}
                    {source && (
                      <div>
                        <div className="mb-2 flex items-center justify-between gap-2 text-[10px] text-slate-600">
                          <span className="truncate font-mono">{source.path}</span>
                          <span>lines {source.start}–{source.end} of {source.total_lines}</span>
                        </div>
                        <pre className="max-h-[360px] overflow-auto rounded-lg border border-white/[0.07] bg-black/35 p-3 font-mono text-[11px] leading-relaxed text-slate-300">
                          {source.lines.map((line, index) => (
                            <div key={index} className="flex"><span className="mr-3 w-8 shrink-0 select-none text-right text-slate-700">{source.start + index}</span><span className="whitespace-pre">{line || " "}</span></div>
                          ))}
                        </pre>
                      </div>
                    )}
                    {selectedChange?.patch && (
                      <details>
                        <summary className="cursor-pointer text-xs text-slate-500 hover:text-slate-300">Show exact patch</summary>
                        <pre className="mt-2 max-h-[360px] overflow-auto whitespace-pre rounded-lg border border-white/[0.07] bg-black/35 p-3 font-mono text-[10px] leading-relaxed text-slate-400">
                          {selectedChange.patch}
                        </pre>
                        {selectedChange.patch_truncated && (
                          <p className="mt-1 text-[10px] text-amber-300">This patch is truncated. Open the source view for the stored file range.</p>
                        )}
                      </details>
                    )}
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3"><CardTitle className="flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-amber-300" />Security-review context</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              {commit.security_review ? (
                <>
                  <div className="flex flex-wrap items-center gap-2"><Badge variant="warning">{commit.security_review.status}</Badge>{commit.security_review.summary && <span className="text-xs text-slate-400">{commit.security_review.summary}</span>}</div>
                  <StringList title="Questions for review" items={reviewQuestions} />
                  <StringList title="Controls in context" items={reviewControls} />
                  <StringList title="Limitations" items={reviewLimitations} />
                </>
              ) : (
                <p className="text-sm leading-relaxed text-prism-text-muted">No persisted security-review record is attached to this commit. CommitSense provides static review context, not a vulnerability guarantee or an approval decision.</p>
              )}
            </CardContent>
          </Card>
        </div>

        <aside className="min-w-0 space-y-5">
          <Card>
            <CardHeader className="pb-3"><CardTitle className="flex items-center gap-2"><History className="h-4 w-4 text-prism-mint" />Explanation history</CardTitle></CardHeader>
            <CardContent className="space-y-2">
              {historyLoading && versions.length === 0 && (
                <p className="flex items-center gap-2 text-xs text-prism-text-muted">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />Loading explanation history…
                </p>
              )}
              {historyError && (
                <div role="alert" className="space-y-2 text-xs text-prism-danger">
                  <p>Could not load explanation history: {historyError}</p>
                  <Button variant="outline" size="sm" onClick={() => void loadHistory()}>Retry</Button>
                </div>
              )}
              {!historyLoading && !historyError && versions.length === 0 && (
                <p className="text-xs leading-relaxed text-prism-text-muted">No version history is available yet. New generations are appended; older results are retained.</p>
              )}
              {versions.length > 0 && (
                <div className="space-y-2">
                  {versions.map((version) => (
                    <button
                      key={version.id}
                      onClick={() => setViewedVersionState({ key: requestKey, version })}
                      className={cn(
                        "w-full rounded-lg border p-2.5 text-left transition-colors",
                        (viewedVersion?.generation ?? commit.explanation_generation) === version.generation
                          ? "border-prism-mint/30 bg-prism-mint/[0.07]"
                          : "border-white/[0.07] bg-black/15 hover:bg-white/[0.035]",
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-200">Generation {version.generation}</span>
                        {version.generation === currentGeneration && <Badge variant="success" className="text-[9px]">current</Badge>}
                        {version.generation === originalGeneration && <Badge variant="outline" className="text-[9px]">original</Badge>}
                      </div>
                      <p className="mt-1 whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-[11px] leading-relaxed text-slate-500">
                        {version.summary}
                      </p>
                      <p className="mt-1.5 text-[9px] text-slate-600">{formatDateTime(version.created_at)} · {version.model || version.analyzer_version}</p>
                      {version.branch_context && <p className="mt-0.5 font-mono text-[9px] text-slate-700">context: {version.branch_context}</p>}
                    </button>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3"><CardTitle>Commit relationships</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <div>
                <p className="prism-eyebrow mb-1.5">Branches containing this commit</p>
                <div className="flex flex-wrap gap-1">{commit.branches.map((name) => <Badge key={name} variant="outline" className="font-mono text-[9px]">{name}</Badge>)}</div>
              </div>
              <div>
                <p className="prism-eyebrow mb-1.5">Parent commits</p>
                {commit.parent_shas.length ? commit.parent_shas.map((parent) => (
                  <Link key={parent} href={`/repos/${repoId}/commits/${parent}${branch ? `?branch=${encodeURIComponent(branch)}` : ""}`} className="flex items-center gap-1.5 py-1 font-mono text-[11px] text-sky-300 hover:text-sky-200">
                    <GitCommitHorizontal className="h-3 w-3" />{shortSha(parent)}<ArrowRight className="ml-auto h-3 w-3" />
                  </Link>
                )) : <p className="text-xs text-slate-600">Root commit; no stored parent.</p>}
              </div>
              {commit.linked_pr && (
                <Link href={`/repos/${repoId}/reviews/${commit.linked_pr.id}`} className="flex items-center gap-2 rounded-lg border border-sky-400/20 bg-sky-400/[0.05] p-2.5 text-xs text-sky-200">
                  PR #{commit.linked_pr.pr_number}<ArrowRight className="ml-auto h-3 w-3" />
                </Link>
              )}
            </CardContent>
          </Card>

          <div className="flex items-start gap-2 rounded-lg border border-white/[0.07] bg-black/15 p-3 text-[11px] leading-relaxed text-slate-600">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />Static analysis can miss runtime behavior, reflection, generated code, and external callers. Evidence and uncertainty are shown separately.
          </div>
        </aside>
      </div>
    </div>
  );
}

function completeDetail(detail: Partial<CommitExplanationDetail>, summary: string): CommitExplanationDetail {
  return {
    summary,
    breakdown: detail.breakdown ?? [],
    impact: detail.impact ?? "",
    review_note: detail.review_note ?? "",
    terms: detail.terms ?? [],
    evidence: detail.evidence ?? "",
    used_llm: detail.used_llm ?? false,
    ...detail,
  };
}

function toStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item) => {
    if (typeof item === "string") return [item];
    if (item && typeof item === "object") {
      const record = item as Record<string, unknown>;
      for (const key of ["question", "description", "title", "name", "control", "limitation"]) {
        if (typeof record[key] === "string") return [record[key] as string];
      }
    }
    return [];
  });
}

function explanationFallbackMessage(reason?: string | null): string {
  if (reason === "all_providers_unavailable") {
    return "The configured AI model was unavailable, so this explanation uses the recorded commit evidence.";
  }
  if (reason === "llm_globally_disabled") {
    return "AI explanations are disabled, so this explanation uses the recorded commit evidence.";
  }
  if (reason?.startsWith("model_output_rejected") || reason === "model_output_unusable") {
    return "The model response did not pass the evidence checks, so this version uses the recorded commit evidence.";
  }
  if (reason === "model_request_failed") {
    return "The model request failed, so this explanation uses the recorded commit evidence.";
  }
  return "No accepted model explanation is stored yet; this version uses the recorded commit evidence.";
}

function StringList({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <div>
      <p className="prism-eyebrow mb-1.5">{title}</p>
      <ul className="space-y-1.5">{items.map((item) => <li key={item} className="flex items-start gap-2 text-xs leading-relaxed text-slate-400"><span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-slate-600" />{item}</li>)}</ul>
    </div>
  );
}

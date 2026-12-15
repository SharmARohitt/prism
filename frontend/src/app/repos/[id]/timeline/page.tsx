"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowRight,
  Calendar,
  Check,
  ChevronDown,
  ChevronUp,
  Clock3,
  FileText,
  GitBranch,
  GitCommit,
  GitMerge,
  GitPullRequest,
  Loader2,
  Minus,
  Plus,
  Search,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ActivityDigest, PlainEnglishProgress } from "@/components/ActivityDigest";
import { CommitExplanation } from "@/components/CommitExplanation";
import { CommitIdentity } from "@/components/CommitIdentity";
import { PageHeader } from "@/components/PageHeader";
import { useRepository } from "@/components/RepositoryContext";
import { api, type CommitItem, type PullRequest } from "@/lib/api";
import { mergedPrsForCommitPage, timelineEmptyMessage } from "@/lib/timeline";
import { cn, formatDate, formatDateTime, reviewStateColor, reviewStateLabel } from "@/lib/utils";

type TimelineEntry =
  | { kind: "commit"; commit: CommitItem; timestamp: string | null }
  | { kind: "pr"; pr: PullRequest; timestamp: string | null };

export default function TimelinePage() {
  const {
    repoId,
    selectedBranch,
    branches,
    loading: repositoryLoading,
    error: repositoryError,
  } = useRepository();
  const [days, setDays] = useState<number | null>(14);
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const filterKey = JSON.stringify([selectedBranch, query, days]);
  const [pageState, setPageState] = useState({ key: filterKey, page: 1 });
  const page = pageState.key === filterKey ? pageState.page : 1;
  const setPage = useCallback(
    (next: number | ((current: number) => number)) => {
      setPageState((current) => {
        const currentPage = current.key === filterKey ? current.page : 1;
        return {
          key: filterKey,
          page: typeof next === "function" ? next(currentPage) : next,
        };
      });
    },
    [filterKey],
  );

  const [history, setHistory] = useState<{
    key: string;
    items: CommitItem[];
    total: number;
    pages: number;
  } | null>(null);
  const [historyStatus, setHistoryStatus] = useState({
    key: filterKey,
    loading: Boolean(selectedBranch),
    error: null as string | null,
  });
  const [prState, setPrState] = useState<{
    repoId: string;
    items: PullRequest[];
    configured: boolean;
    loading: boolean;
    error: string | null;
  }>({ repoId, items: [], configured: false, loading: true, error: null });
  const commitRequestRef = useRef(0);
  const prRequestRef = useRef(0);
  const filterKeyRef = useRef(filterKey);
  const repoIdRef = useRef(repoId);
  filterKeyRef.current = filterKey;
  repoIdRef.current = repoId;

  const commits = history?.key === filterKey ? history.items : [];
  const total = history?.key === filterKey ? history.total : 0;
  const pages = history?.key === filterKey ? Math.max(history.pages, 1) : 1;
  const loading = Boolean(selectedBranch) && (historyStatus.key !== filterKey || historyStatus.loading);
  const error = historyStatus.key === filterKey ? historyStatus.error : null;
  const prs = prState.repoId === repoId ? prState.items : [];
  const providerConfigured = prState.repoId === repoId && prState.configured;
  const prLoading = prState.repoId === repoId && prState.loading;
  const prError = prState.repoId === repoId ? prState.error : null;

  const loadCommits = useCallback(async () => {
    if (filterKey !== filterKeyRef.current) return;
    const requestId = ++commitRequestRef.current;
    if (!selectedBranch) {
      setHistory(null);
      setHistoryStatus({ key: filterKey, loading: false, error: null });
      return;
    }
    setHistory(null);
    setHistoryStatus({ key: filterKey, loading: true, error: null });
    try {
      const result = await api.getCommits(repoId, {
        branch: selectedBranch,
        search: query || undefined,
        days: days ?? undefined,
        page,
        pageSize: 25,
      });
      if (requestId !== commitRequestRef.current || filterKey !== filterKeyRef.current) return;
      setHistory({ key: filterKey, items: result.items, total: result.total, pages: result.pages });
      setHistoryStatus({ key: filterKey, loading: false, error: null });
    } catch (e) {
      if (requestId !== commitRequestRef.current || filterKey !== filterKeyRef.current) return;
      setHistoryStatus({
        key: filterKey,
        loading: false,
        error: e instanceof Error ? e.message : "Failed to load commit history",
      });
    }
  }, [repoId, selectedBranch, query, days, page, filterKey]);

  const loadPullRequests = useCallback(async () => {
    if (repoId !== repoIdRef.current) return;
    const requestId = ++prRequestRef.current;
    setPrState((current) => ({ ...current, repoId, loading: true, error: null }));
    try {
      const result = await api.getPullRequests(repoId);
      if (requestId !== prRequestRef.current || repoId !== repoIdRef.current) return;
      setPrState({
        repoId,
        items: result.pull_requests,
        configured: result.provider_configured,
        loading: false,
        error: null,
      });
    } catch (e) {
      if (requestId !== prRequestRef.current || repoId !== repoIdRef.current) return;
      setPrState((current) => ({
        ...current,
        repoId,
        loading: false,
        error: e instanceof Error ? e.message : "Pull requests are unavailable",
      }));
    }
  }, [repoId]);

  useEffect(() => {
    void loadCommits();
  }, [loadCommits]);

  useEffect(() => {
    void loadPullRequests();
  }, [loadPullRequests]);

  useEffect(() => () => {
    commitRequestRef.current += 1;
    prRequestRef.current += 1;
  }, []);

  const visiblePrs = mergedPrsForCommitPage(prs, commits, selectedBranch);
  const timeline: TimelineEntry[] = [
    ...commits.map((commit) => ({ kind: "commit" as const, commit, timestamp: commit.committed_at })),
    ...visiblePrs
      .filter((pr) => pr.merged_at)
      .map((pr) => ({ kind: "pr" as const, pr, timestamp: pr.merged_at })),
  ].sort((a, b) => {
    const ta = a.timestamp ? new Date(a.timestamp).getTime() : 0;
    const tb = b.timestamp ? new Date(b.timestamp).getTime() : 0;
    return tb - ta;
  });

  return (
    <div className="mx-auto max-w-5xl space-y-5 px-4 py-6">
      <PageHeader
        eyebrow="Persistent change history"
        title="Every change, in order"
        description="The time range only filters this view. Older commits and every stored explanation remain available."
        meta={
          <>
            <span className="prism-chip"><GitBranch className="h-3 w-3 text-prism-mint" />{selectedBranch || (repositoryLoading ? "Loading branch…" : "No accessible branch")}</span>
            <span className="prism-chip"><GitCommit className="h-3 w-3" />{total.toLocaleString()} commits</span>
            <span className="prism-chip"><GitPullRequest className="h-3 w-3 text-sky-300" />{visiblePrs.length} pull requests</span>
          </>
        }
      />

      <ActivityDigest key={selectedBranch ?? "none"} repoId={repoId} branch={selectedBranch ?? undefined} />
      <PlainEnglishProgress repoId={repoId} onSettled={loadCommits} />

      <Card>
        <CardHeader className="space-y-3 pb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2"><Clock3 className="h-4 w-4 text-prism-mint" />Activity feed</CardTitle>
            <span className="prism-eyebrow">newest first · page {page} of {pages}</span>
          </div>
          <form
            className="flex flex-col gap-2 sm:flex-row"
            onSubmit={(event) => {
              event.preventDefault();
              setQuery(search.trim());
            }}
          >
            <div className="relative min-w-0 flex-1">
              <Search className="absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-600" />
              <input
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search commit message, author, or SHA…"
                aria-label="Search commit history"
                className="h-9 w-full rounded-lg border border-white/[0.08] bg-black/20 pl-9 pr-3 text-xs text-slate-200 outline-none placeholder:text-slate-600 focus:border-prism-mint/40"
              />
            </div>
            <select
              value={days ?? ""}
              onChange={(event) => setDays(event.target.value ? Number(event.target.value) : null)}
              aria-label="Commit time range"
              className="h-9 rounded-lg border border-white/[0.08] bg-black/20 px-3 text-xs text-slate-300 outline-none focus:border-prism-mint/40"
            >
              <option value="14">Last 14 days</option>
              <option value="30">Last 30 days</option>
              <option value="90">Last 90 days</option>
              <option value="">Any time</option>
            </select>
            <Button type="submit" size="sm" variant="outline">Search</Button>
          </form>
        </CardHeader>
        <CardContent>
          {error ? (
            <p className="py-5 text-sm text-prism-danger">{error}</p>
          ) : repositoryLoading || loading ? (
            <div className="flex items-center gap-2 py-8 text-sm text-prism-text-muted"><Loader2 className="h-4 w-4 animate-spin" />Loading branch history…</div>
          ) : timeline.length === 0 ? (
            <p className="py-6 text-sm leading-relaxed text-prism-text-muted">
              {timelineEmptyMessage({
                repositoryLoading,
                repositoryError,
                branches,
                selectedBranch,
                query,
                days,
              })}
            </p>
          ) : (
            <div className="prism-rail relative space-y-3 pl-6">
              {timeline.map((entry) =>
                entry.kind === "commit" ? (
                  <CommitCard
                    key={entry.commit.sha}
                    commit={entry.commit}
                    repoId={repoId}
                    branch={selectedBranch || ""}
                    onChanged={loadCommits}
                  />
                ) : (
                  <PRCard
                    key={entry.pr.id}
                    pr={entry.pr}
                    repoId={repoId}
                    providerConfigured={providerConfigured}
                    onChanged={loadPullRequests}
                  />
                ),
              )}
            </div>
          )}

          {pages > 1 && (
            <div className="mt-5 flex items-center justify-between border-t border-white/[0.06] pt-4">
              <Button variant="outline" size="sm" disabled={page <= 1 || loading} onClick={() => setPage((current) => current - 1)}>Previous</Button>
              <span className="text-xs text-prism-text-muted">Page {page} of {pages}</span>
              <Button variant="outline" size="sm" disabled={page >= pages || loading} onClick={() => setPage((current) => current + 1)}>Next</Button>
            </div>
          )}
          {prLoading && <p className="mt-3 text-[11px] text-prism-text-muted">Refreshing stored pull-request merge records…</p>}
          {prError && <p className="mt-3 flex items-center gap-1.5 text-[11px] text-amber-300"><AlertCircle className="h-3 w-3" />{prError}. Commit history is still available.</p>}
          {!prLoading && !prError && !providerConfigured && (
            <p className="mt-3 text-[11px] leading-relaxed text-prism-text-muted">
              Pull-request cards use locally stored merge records. Provider credentials are not configured, so merge metadata may be incomplete. PR cards appear only when their merge commit is on this filtered page.
            </p>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function CommitCard({
  commit,
  repoId,
  branch,
  onChanged,
}: {
  commit: CommitItem;
  repoId: string;
  branch: string;
  onChanged: () => Promise<void>;
}) {
  const [expanded, setExpanded] = useState(false);
  const [regenerating, setRegenerating] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const detailHref = `/repos/${repoId}/commits/${commit.sha}?branch=${encodeURIComponent(branch)}`;

  const regenerate = async () => {
    setRegenerating(true);
    setActionError(null);
    try {
      await api.explainCommit(repoId, commit.sha, true, branch);
      await onChanged();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Could not generate a new explanation");
    } finally {
      setRegenerating(false);
    }
  };

  return (
    <div className="relative">
      <span className={cn("absolute -left-[25px] top-4 h-3 w-3 rounded-full border-2", commit.security_relevant ? "border-amber-400 bg-amber-400/30" : commit.is_merge ? "border-purple-400 bg-prism-bg" : "border-prism-mint bg-prism-bg")} />
      <article className={cn("overflow-hidden rounded-xl border bg-white/[0.02]", commit.security_relevant ? "border-amber-400/25" : "border-white/[0.08]")}>
        <div className="p-3.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="outline" className="text-[9px]">{commit.category}</Badge>
            {commit.is_merge && <Badge variant="secondary" className="text-[9px]"><GitMerge className="mr-1 h-2.5 w-2.5" />merge</Badge>}
            {commit.linked_pr && <Badge variant="secondary" className="text-[9px]">PR #{commit.linked_pr.pr_number}</Badge>}
            {commit.security_relevant && <Badge variant="warning" className="text-[9px]"><ShieldCheck className="mr-1 h-2.5 w-2.5" />review context</Badge>}
          </div>
          <div className="mt-2">
            <CommitIdentity
              message={commit.message || commit.message_headline}
              authorName={commit.author_name}
              sha={commit.sha}
              externalUrl={commit.external_commit_url}
              compact
              showSha
            />
          </div>
          {commit.explanation && (
            <Link href={detailHref} className="mt-3 block rounded-lg border border-prism-mint/10 bg-prism-mint/[0.025] px-3 py-2">
              <span className="prism-eyebrow">Engineering Intelligence</span>
              <span className="mt-1 block text-[12px] leading-relaxed text-slate-300">{commit.explanation}</span>
            </Link>
          )}
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-slate-500">
            <span className="flex items-center gap-1"><Calendar className="h-2.5 w-2.5" />{formatDateTime(commit.committed_at)}</span>
            <span className="flex items-center gap-1"><Plus className="h-2.5 w-2.5 text-prism-success" />{commit.stats_additions}<Minus className="ml-1 h-2.5 w-2.5 text-prism-danger" />{commit.stats_deletions}</span>
            <span>{commit.files_changed_count} files</span>
          </div>
          <div className="mt-3 flex items-center justify-between gap-2 border-t border-white/[0.05] pt-2.5">
            <button onClick={() => setExpanded((value) => !value)} className="flex items-center gap-1 text-[11px] text-slate-500 hover:text-slate-300" aria-expanded={expanded}>
              {expanded ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}{expanded ? "Hide detail" : "Technical detail"}
            </button>
            <Link href={detailHref} className="flex items-center gap-1 text-[11px] text-prism-mint hover:text-teal-200">Full evidence<ArrowRight className="h-3 w-3" /></Link>
          </div>
        </div>
        {expanded && (
          <div className="space-y-3 border-t border-white/[0.07] bg-black/10 p-3.5">
            {commit.explanation_detail ? (
              <CommitExplanation detail={commit.explanation_detail} model={commit.explanation_model} />
            ) : (
              <p className="text-xs text-prism-text-muted">No detailed explanation is stored yet.</p>
            )}
            {commit.is_merge && <MergeParents parents={commit.parent_shas} repoId={repoId} branch={branch} />}
            {actionError && <p className="text-xs text-prism-danger">{actionError}</p>}
            <Button size="sm" variant="outline" onClick={() => void regenerate()} disabled={regenerating}>
              {regenerating ? <Loader2 className="mr-1.5 h-3 w-3 animate-spin" /> : <Sparkles className="mr-1.5 h-3 w-3" />}Explain Again
            </Button>
          </div>
        )}
      </article>
    </div>
  );
}

function MergeParents({ parents, repoId, branch }: { parents: string[]; repoId: string; branch: string }) {
  if (!parents.length) return null;
  return (
    <div className="rounded-lg border border-purple-400/20 bg-purple-400/[0.05] p-3">
      <p className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wide text-purple-300"><GitMerge className="h-3 w-3" />Merge parents</p>
      <div className="space-y-1">{parents.map((parent) => <Link key={parent} href={`/repos/${repoId}/commits/${parent}?branch=${encodeURIComponent(branch)}`} className="block font-mono text-[10px] text-slate-400 hover:text-purple-200">{parent.substring(0, 12)}</Link>)}</div>
    </div>
  );
}

function PRCard({
  pr,
  repoId,
  providerConfigured,
  onChanged,
}: {
  pr: PullRequest;
  repoId: string;
  providerConfigured: boolean;
  onChanged: () => Promise<void>;
}) {
  const [approving, setApproving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const approve = async () => {
    setApproving(true);
    setMessage(null);
    try {
      const result = await api.approvePR(repoId, pr.id);
      setMessage(result.message);
      if (result.success) await onChanged();
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "Approval failed");
    } finally {
      setApproving(false);
    }
  };
  const canApprove = providerConfigured && pr.state !== "merged" && pr.review_state && !["blocked_by_finding", "analysis_incomplete"].includes(pr.review_state) && pr.github_review_state !== "APPROVED";

  return (
    <div className="relative">
      <span className="absolute -left-[25px] top-4 h-3 w-3 rounded-full border-2 border-sky-400 bg-prism-bg" />
      <article className="rounded-xl border border-sky-400/20 bg-sky-400/[0.035] p-3.5">
        <div className="flex flex-wrap items-center gap-1.5"><Badge variant="secondary" className="text-[9px]"><GitPullRequest className="mr-1 h-2.5 w-2.5" />PR #{pr.pr_number}</Badge><Badge variant="outline" className="text-[9px]">{pr.state}</Badge>{pr.review_state && <Badge variant="outline" className="text-[9px]" style={{ color: reviewStateColor(pr.review_state) }}>{reviewStateLabel(pr.review_state)}</Badge>}</div>
        <Link href={`/repos/${repoId}/reviews/${pr.id}`} className="mt-2 block text-sm font-medium text-slate-100 hover:text-sky-200">{pr.title}</Link>
        <p className="mt-1 text-[10px] text-slate-500">{pr.base_branch} ← {pr.head_branch} · merged {formatDate(pr.merged_at)}</p>
        <div className="mt-2 flex items-center gap-2">
          <Link href={`/repos/${repoId}/reviews/${pr.id}`} className="text-[11px] text-sky-300">Open review<ArrowRight className="ml-1 inline h-3 w-3" /></Link>
          {canApprove && <Button size="sm" className="ml-auto h-7 text-[10px]" onClick={() => void approve()} disabled={approving}>{approving ? <Loader2 className="mr-1 h-3 w-3 animate-spin" /> : <Check className="mr-1 h-3 w-3" />}Approve pull request</Button>}
        </div>
        {message && <p className="mt-2 text-[10px] text-slate-400">{message}</p>}
      </article>
    </div>
  );
}

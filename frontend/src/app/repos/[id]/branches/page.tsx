"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  Clock3,
  GitBranch,
  GitCommitHorizontal,
  GitCompareArrows,
  Loader2,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/PageHeader";
import { useRepository } from "@/components/RepositoryContext";
import { api, type BranchComparison, type BranchInfo } from "@/lib/api";
import { accessibleBranches, orderedBranches } from "@/lib/branchSelection";
import { cn, formatDate, formatDateTime, shortSha } from "@/lib/utils";

const ROLE_LABELS: Record<string, string> = {
  default: "default branch",
  selected: "current branch",
  security_review: "security review",
  production: "production",
  pr_source: "PR source",
  pr_target: "PR target",
};

export default function BranchesPage() {
  const {
    repoId,
    repo,
    branches,
    selectedBranch,
    loading,
    selecting,
    error,
    refresh,
    selectBranch,
  } = useRepository();
  const [base, setBase] = useState("");
  const [head, setHead] = useState("");
  const [comparisonState, setComparisonState] = useState<{ key: string; comparison: BranchComparison } | null>(null);
  const [compareStatus, setCompareStatus] = useState({ key: "", comparing: false, error: null as string | null });
  const [reviewBranch, setReviewBranch] = useState("");
  const [productionBranch, setProductionBranch] = useState("");
  const [savingRole, setSavingRole] = useState<string | null>(null);
  const [roleError, setRoleError] = useState<string | null>(null);
  const compareRequestRef = useRef(0);
  const roleRequestRef = useRef(0);
  const usableBranches = useMemo(
    () => orderedBranches(accessibleBranches(branches), selectedBranch),
    [branches, selectedBranch],
  );
  const visibleBranches = useMemo(
    () => orderedBranches(branches, selectedBranch),
    [branches, selectedBranch],
  );
  const comparisonKey = JSON.stringify([repoId, base, head]);
  const comparison = comparisonState?.key === comparisonKey ? comparisonState.comparison : null;
  const comparing = compareStatus.key === comparisonKey && compareStatus.comparing;
  const compareError = compareStatus.key === comparisonKey ? compareStatus.error : null;

  useEffect(() => {
    const names = new Set(usableBranches.map((branch) => branch.name));
    const fallback = names.has(repo?.default_branch ?? "") ? repo?.default_branch : usableBranches[0]?.name;
    setBase((current) => current && names.has(current) ? current : fallback ?? "");
    setHead((current) => current && names.has(current)
      ? current
      : selectedBranch && names.has(selectedBranch)
        ? selectedBranch
        : fallback ?? "");
    setReviewBranch((current) => current && names.has(current) ? current : repo?.security_review_branch && names.has(repo.security_review_branch) ? repo.security_review_branch : "");
    setProductionBranch((current) => current && names.has(current) ? current : repo?.production_branch && names.has(repo.production_branch) ? repo.production_branch : "");
  }, [usableBranches, repo?.default_branch, repo?.security_review_branch, repo?.production_branch, selectedBranch]);

  useEffect(() => () => {
    compareRequestRef.current += 1;
    roleRequestRef.current += 1;
  }, []);

  const compare = useCallback(async () => {
    if (!base || !head) return;
    const requestId = ++compareRequestRef.current;
    const key = comparisonKey;
    setCompareStatus({ key, comparing: true, error: null });
    setComparisonState(null);
    try {
      const next = await api.compareBranches(repoId, base, head);
      if (requestId !== compareRequestRef.current) return;
      setComparisonState({ key, comparison: next });
      setCompareStatus({ key, comparing: false, error: null });
    } catch (e) {
      if (requestId === compareRequestRef.current) {
        setCompareStatus({ key, comparing: false, error: e instanceof Error ? e.message : "Unable to compare branches" });
      }
    }
  }, [base, head, repoId, comparisonKey]);

  const saveRole = async (purpose: "security_review" | "production", branch: string) => {
    if (savingRole) return;
    const requestId = ++roleRequestRef.current;
    setSavingRole(purpose);
    setRoleError(null);
    try {
      await api.selectBranch(repoId, branch, purpose);
      if (requestId !== roleRequestRef.current) return;
      await refresh();
    } catch (e) {
      if (requestId === roleRequestRef.current) {
        setRoleError(e instanceof Error ? e.message : "Could not save the branch role");
      }
    } finally {
      if (requestId === roleRequestRef.current) setSavingRole(null);
    }
  };

  if (loading && !repo) {
    return <PageLoading label="Loading branches…" />;
  }

  if (error || !repo) {
    return (
      <div className="mx-auto max-w-7xl px-4 py-8">
        <p className="text-sm text-prism-danger">{error || "Repository not found"}</p>
      </div>
    );
  }

  const selected = branches.find((branch) => branch.name === selectedBranch);

  return (
    <div className="mx-auto max-w-7xl space-y-6 px-4 py-6">
      <PageHeader
        eyebrow="Repository branches"
        title="Every line of work, kept separate"
        description="Choose the branch you want to understand. History, architecture, and review context all follow this selection."
        meta={
          <>
            <span className="prism-chip">
              <GitBranch className="h-3 w-3 text-prism-mint" />
              {selectedBranch || "No accessible branch"}
            </span>
            <span className="prism-chip">{usableBranches.length} accessible branches</span>
            {repo.default_branch && (
              <span className="prism-chip">default: {repo.default_branch}</span>
            )}
            {selected && (
              <Badge variant={selected.analysis_current ? "success" : "warning"}>
                {selected.analysis_current ? "analysis current" : "analysis pending"}
              </Badge>
            )}
          </>
        }
        actions={
          <Button variant="outline" size="sm" onClick={() => void refresh()}>
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            Refresh
          </Button>
        }
      />

      {roleError && <p className="rounded-lg border border-prism-danger/25 bg-prism-danger/[0.06] px-3 py-2 text-xs text-prism-danger">{roleError}</p>}

      <div className="grid gap-4 lg:grid-cols-2">
        <RoleCard
          title="Security review branch"
          description="The branch used when preparing security-review context."
          value={reviewBranch}
          saved={repo?.security_review_branch ?? ""}
          branches={usableBranches}
          saving={savingRole === "security_review"}
          disabled={savingRole !== null}
          onChange={setReviewBranch}
          onSave={() => void saveRole("security_review", reviewBranch)}
          icon={<ShieldCheck className="h-4 w-4 text-prism-mint" />}
        />
        <RoleCard
          title="Production branch"
          description="Only set this when the deployed branch is known. CommitSense never guesses from a branch name."
          value={productionBranch}
          saved={repo?.production_branch ?? ""}
          branches={usableBranches}
          saving={savingRole === "production"}
          disabled={savingRole !== null}
          onChange={setProductionBranch}
          onSave={() => void saveRole("production", productionBranch)}
          icon={<GitBranch className="h-4 w-4 text-sky-300" />}
        />
      </div>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2">
              <GitBranch className="h-4 w-4 text-prism-mint" />
              Branch explorer
            </CardTitle>
            <span className="prism-eyebrow">latest known state</span>
          </div>
        </CardHeader>
        <CardContent className="space-y-2">
          {branches.length === 0 ? (
            <p className="py-5 text-sm text-prism-text-muted">
              No accessible branches have been discovered yet. Sync the repository to fetch its remote refs.
            </p>
          ) : (
            visibleBranches.map((branch) => (
              <BranchRow
                key={branch.id}
                branch={branch}
                selected={branch.name === selectedBranch}
                selecting={selecting}
                onSelect={() => void selectBranch(branch.name).catch(() => undefined)}
              />
            ))
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="flex items-center gap-2">
              <GitCompareArrows className="h-4 w-4 text-prism-mint" />
              Compare branches
            </CardTitle>
            <span className="prism-eyebrow">Git merge-base semantics</span>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-[1fr_auto_1fr_auto] sm:items-end">
            <label className="text-xs text-prism-text-muted">
              Base branch
              <select
                value={base}
                onChange={(event) => setBase(event.target.value)}
                className="mt-1.5 h-10 w-full rounded-lg border border-white/10 bg-black/25 px-3 text-sm text-slate-200 outline-none focus:border-prism-mint/50"
              >
                {usableBranches.map((branch) => <option key={branch.id} value={branch.name}>{branch.name}</option>)}
              </select>
            </label>
            <ArrowRight className="hidden h-4 w-4 text-slate-600 sm:mb-3" />
            <label className="text-xs text-prism-text-muted">
              Head branch
              <select
                value={head}
                onChange={(event) => setHead(event.target.value)}
                className="mt-1.5 h-10 w-full rounded-lg border border-white/10 bg-black/25 px-3 text-sm text-slate-200 outline-none focus:border-prism-mint/50"
              >
                {usableBranches.map((branch) => <option key={branch.id} value={branch.name}>{branch.name}</option>)}
              </select>
            </label>
            <Button onClick={() => void compare()} disabled={comparing || !base || !head}>
              {comparing ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <GitCompareArrows className="mr-1.5 h-3.5 w-3.5" />}
              Compare
            </Button>
          </div>

          {compareError && <p className="text-sm text-prism-danger">{compareError}</p>}

          {comparison && (
            <div className="space-y-4 border-t border-white/[0.07] pt-4">
              <div className="flex flex-wrap items-center gap-2 text-xs text-prism-text-muted">
                <span className="prism-chip">merge base {shortSha(comparison.merge_base_sha)}</span>
                <span className="prism-chip text-sky-300">{comparison.head_only_count} only on {comparison.head_branch}</span>
                <span className="prism-chip">{comparison.base_only_count} only on {comparison.base_branch}</span>
                <span>{comparison.files_changed_count} changed files</span>
              </div>
              <p className="text-xs leading-relaxed text-prism-text-muted">{comparison.semantics}</p>

              {(comparison.head_only_shas.length > 0 || comparison.base_only_shas.length > 0) && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <CommitList
                    title={`Only on ${comparison.head_branch}`}
                    shas={comparison.head_only_shas}
                    repoId={repoId}
                    branch={comparison.head_branch}
                  />
                  <CommitList
                    title={`Only on ${comparison.base_branch}`}
                    shas={comparison.base_only_shas}
                    repoId={repoId}
                    branch={comparison.base_branch}
                  />
                </div>
              )}
              {comparison.commits_truncated && (
                <p className="flex items-center gap-1.5 text-xs text-amber-300">
                  <AlertTriangle className="h-3.5 w-3.5" />
                  The commit list is bounded. Counts above still reflect the full comparison.
                </p>
              )}

              {comparison.files_changed.length > 0 && (
                <div className="max-h-80 overflow-y-auto rounded-lg border border-white/[0.07]">
                  {comparison.files_changed.map((file) => (
                    <div key={`${file.side}-${file.path}`} className="flex items-center gap-3 border-b border-white/[0.05] px-3 py-2 last:border-0">
                      <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-slate-300">{file.path}</span>
                      <span className="text-[10px] uppercase tracking-wide text-slate-600">{file.status}</span>
                      <span className="w-20 text-right font-mono text-[10px] text-prism-success">+{file.additions}</span>
                      <span className="w-20 text-right font-mono text-[10px] text-prism-danger">-{file.deletions}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function RoleCard({
  title,
  description,
  value,
  saved,
  branches,
  saving,
  disabled,
  onChange,
  onSave,
  icon,
}: {
  title: string;
  description: string;
  value: string;
  saved: string;
  branches: BranchInfo[];
  saving: boolean;
  disabled: boolean;
  onChange: (value: string) => void;
  onSave: () => void;
  icon: React.ReactNode;
}) {
  const unchanged = value === saved;
  return (
    <Card>
      <CardContent className="flex flex-col gap-3 pt-5 sm:flex-row sm:items-end">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-200">{icon}{title}</div>
          <p className="mt-1 text-xs leading-relaxed text-prism-text-muted">{description}</p>
          <select
            value={value}
            onChange={(event) => onChange(event.target.value)}
            disabled={disabled}
            aria-label={title}
            className="mt-3 h-9 w-full rounded-lg border border-white/10 bg-black/25 px-3 text-xs text-slate-200 outline-none focus:border-prism-mint/50"
          >
            <option value="">Not set</option>
            {branches.map((branch) => <option key={branch.id} value={branch.name}>{branch.name}</option>)}
          </select>
        </div>
        <Button size="sm" variant="outline" onClick={onSave} disabled={unchanged || saving || disabled}>
          {saving ? <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" /> : <Check className="mr-1.5 h-3.5 w-3.5" />}
          {value ? "Save" : saved ? "Clear" : "Save"}
        </Button>
      </CardContent>
    </Card>
  );
}

function BranchRow({
  branch,
  selected,
  selecting,
  onSelect,
}: {
  branch: BranchInfo;
  selected: boolean;
  selecting: boolean;
  onSelect: () => void;
}) {
  return (
    <div className={cn("prism-row flex flex-col gap-3 px-3 py-3 lg:flex-row lg:items-center", selected && "border-prism-mint/25 bg-prism-mint/[0.045]")}>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="break-all font-mono text-sm font-medium text-slate-100">{branch.name}</span>
          {branch.roles.map((role) => (
            <Badge key={role} variant={role === "selected" ? "success" : "outline"} className="text-[9px]">
              {ROLE_LABELS[role] ?? role}
            </Badge>
          ))}
        </div>
        <p className="mt-1 truncate text-xs text-prism-text-muted" title={branch.latest_commit?.message ?? undefined}>
          {branch.latest_commit?.message || "No stored head commit"}
        </p>
      </div>
      <div className="grid flex-[1.4] grid-cols-2 gap-2 text-[11px] text-prism-text-muted sm:grid-cols-4">
        <span><span className="block text-[9px] uppercase tracking-wide text-slate-600">Latest</span>{formatDate(branch.latest_commit?.committed_at ?? null)}</span>
        <span><span className="block text-[9px] uppercase tracking-wide text-slate-600">Commits</span>{branch.commit_count.toLocaleString()}</span>
        <span><span className="block text-[9px] uppercase tracking-wide text-slate-600">Sync</span>{branch.sync_status.replace(/_/g, " ")}</span>
        <span><span className="block text-[9px] uppercase tracking-wide text-slate-600">Review</span>{branch.review_state.replace(/_/g, " ")}</span>
      </div>
      <div className="flex shrink-0 items-center justify-between gap-3 lg:justify-end">
        <div className="text-right">
          <div className="flex items-center justify-end gap-1 text-[10px] text-slate-400">
            {branch.analysis_current ? <Check className="h-3 w-3 text-prism-success" /> : <Clock3 className="h-3 w-3 text-amber-300" />}
            {branch.analysis_current ? "current" : branch.analysis_status ?? "not analyzed"}
          </div>
          <p className="mt-0.5 text-[9px] text-slate-600">{formatDateTime(branch.last_successful_analysis_at ?? null)}</p>
        </div>
        <Button size="sm" variant={selected ? "secondary" : "outline"} disabled={selected || selecting || !branch.is_accessible} onClick={onSelect}>
          {selected ? "Selected" : "Use branch"}
        </Button>
      </div>
    </div>
  );
}

function CommitList({ title, shas, repoId, branch }: { title: string; shas: string[]; repoId: string; branch: string }) {
  return (
    <div className="rounded-lg border border-white/[0.07] bg-black/15 p-3">
      <p className="mb-2 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
        <GitCommitHorizontal className="h-3 w-3" />{title}
      </p>
      <div className="space-y-1">
        {shas.slice(0, 12).map((sha) => (
          <Link key={sha} href={`/repos/${repoId}/commits/${sha}?branch=${encodeURIComponent(branch)}`} className="block rounded px-1.5 py-1 font-mono text-[11px] text-sky-300 hover:bg-white/5">
            {shortSha(sha)}
          </Link>
        ))}
        {shas.length > 12 && <p className="px-1.5 text-[10px] text-slate-600">+{shas.length - 12} more in history</p>}
      </div>
    </div>
  );
}

function PageLoading({ label }: { label: string }) {
  return (
    <div className="mx-auto max-w-7xl px-4 py-8">
      <div className="flex items-center gap-2 text-sm text-prism-text-muted"><Loader2 className="h-4 w-4 animate-spin" />{label}</div>
    </div>
  );
}

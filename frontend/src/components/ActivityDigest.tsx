"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  BookOpenText,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Users,
} from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { api, type ActivityDigest as Digest, type ExplainStatus } from "@/lib/api";
import { cn, formatDate } from "@/lib/utils";

/**
 * The non-technical read on a repository, in the same order a watchman would
 * ask: what happened, what changed in the product, why, what ran behind the
 * scenes, and what deserves a second look. Empty sections are left out rather
 * than padded with filler.
 */
function DigestHeading({ children }: { children: React.ReactNode }) {
  return (
    <h3 className="flex items-center gap-2 text-[10px] font-semibold uppercase tracking-[0.16em] text-prism-text-muted">
      <span
        className="h-1 w-1 rounded-full bg-prism-mint"
        style={{ boxShadow: "0 0 7px rgba(94,234,212,0.85)" }}
      />
      {children}
    </h3>
  );
}

export function ActivityDigest({
  repoId,
  branch,
  detectedCommitCount,
  className,
}: {
  repoId: string;
  branch?: string;
  detectedCommitCount?: number;
  className?: string;
}) {
  const scopeKey = JSON.stringify([repoId, branch]);
  const [digestState, setDigestState] = useState<{ key: string; digest: Digest } | null>(null);
  const [status, setStatus] = useState({ key: scopeKey, loading: true, failed: false });
  const requestRef = useRef(0);
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;
  const digest = digestState?.key === scopeKey ? digestState.digest : null;
  const loading = status.key === scopeKey ? status.loading : true;
  const failed = status.key === scopeKey && status.failed;

  const load = useCallback(
    async (refresh = false) => {
      const requestId = ++requestRef.current;
      if (!branch) {
        setDigestState(null);
        setStatus({ key: scopeKey, loading: false, failed: false });
        return;
      }
      setStatus({ key: scopeKey, loading: true, failed: false });
      try {
        const next = await api.getActivityDigest(repoId, refresh, branch);
        if (requestId !== requestRef.current || scopeKey !== scopeKeyRef.current) return;
        setDigestState({ key: scopeKey, digest: next });
        setStatus({ key: scopeKey, loading: false, failed: false });
      } catch {
        if (requestId === requestRef.current && scopeKey === scopeKeyRef.current) {
          setStatus({ key: scopeKey, loading: false, failed: true });
        }
      }
    },
    [repoId, branch, scopeKey],
  );

  useEffect(() => {
    void load();
    return () => {
      requestRef.current += 1;
    };
  }, [load]);

  if (!branch) {
    return (
      <Card className={className}>
        <CardContent className="py-4 text-sm leading-relaxed text-prism-text-muted">
          Choose an accessible branch to build a plain-English activity summary. Sync the repository or restore branch access if none are available.
        </CardContent>
      </Card>
    );
  }

  if (loading && !digest) {
    return (
      <Card className={className}>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <span className="grid h-6 w-6 place-items-center rounded-md border border-prism-mint/20 bg-prism-mint/[0.07] text-prism-mint">
              <BookOpenText className="h-3.5 w-3.5" />
            </span>
            In plain English
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="space-y-2">
            <div className="prism-skeleton h-4 w-full" />
            <div className="prism-skeleton h-4 w-4/5" />
            <div className="prism-skeleton h-4 w-2/3" />
          </div>
        </CardContent>
      </Card>
    );
  }

  if (failed || !digest) {
    return (
      <Card className={className}>
        <CardContent className="flex items-center justify-between gap-3 py-4 text-sm text-prism-text-muted">
          <span>
            The plain-English summary is unavailable. The commit list below still works.
          </span>
          <Button size="sm" variant="outline" onClick={() => load(true)}>
            <RefreshCw className="mr-1.5 h-3 w-3" />
            Try again
          </Button>
        </CardContent>
      </Card>
    );
  }

  const recordedPeriod = digest.since && digest.until
    ? formatDate(digest.since) === formatDate(digest.until)
      ? formatDate(digest.until)
      : `${formatDate(digest.since)} – ${formatDate(digest.until)}`
    : null;

  return (
    <Card className={cn("overflow-hidden border-prism-mint/25", className)}>
      <CardHeader className="pb-2">
        <div className="flex items-start justify-between gap-3">
          <div>
            <CardTitle className="flex items-center gap-2 text-sm">
              <span className="grid h-6 w-6 place-items-center rounded-md border border-prism-mint/20 bg-prism-mint/[0.07] text-prism-mint">
                <BookOpenText className="h-3.5 w-3.5" />
              </span>
              In plain English
            </CardTitle>
            <p className="mt-1 text-xs text-prism-text-muted">
              {digest.commit_count === 0
                ? detectedCommitCount
                  ? `${detectedCommitCount.toLocaleString()} commits detected; history details are not recorded yet`
                  : "No commits recorded yet"
                : `Latest ${digest.commit_count} recorded change${
                    digest.commit_count === 1 ? "" : "s"
                  } · ${digest.author_count} author${digest.author_count === 1 ? "" : "s"}`}
              {recordedPeriod ? ` · ${recordedPeriod}` : ""}
            </p>
          </div>
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs shrink-0"
            onClick={() => load(true)}
            disabled={loading}
            title="Rebuild this summary from the current commit list"
          >
            <RefreshCw className={cn("mr-1.5 h-3 w-3", loading && "animate-spin")} />
            Refresh
          </Button>
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        <section className="space-y-1">
          <DigestHeading>What happened</DigestHeading>
          <p className="text-sm leading-relaxed text-slate-100">
            {digest.what_happened}
          </p>
        </section>

        {digest.what_changed.length > 0 && (
          <section className="space-y-1">
            <DigestHeading>What changed</DigestHeading>
            <ul className="space-y-1">
              {digest.what_changed.map((line, i) => (
                <li
                  key={i}
                  className="flex items-start gap-2 text-sm leading-relaxed text-slate-200"
                >
                  <span className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-prism-mint" />
                  <span>{line}</span>
                </li>
              ))}
            </ul>
          </section>
        )}

        {digest.why_it_matters && (
          <section className="space-y-1">
            <DigestHeading>Why it matters</DigestHeading>
            <p className="text-sm leading-relaxed text-slate-200">
              {digest.why_it_matters}
            </p>
          </section>
        )}

        {digest.behind_the_scenes && (
          <section className="space-y-1">
            <DigestHeading>Behind the scenes</DigestHeading>
            <p className="text-xs leading-relaxed text-prism-text-muted">
              {digest.behind_the_scenes}
            </p>
          </section>
        )}

        {digest.worth_checking.length > 0 && (
          <section className="rounded-lg border border-amber-400/25 bg-amber-400/[0.06] p-3">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-300">
              <ShieldAlert className="h-3.5 w-3.5" />
              Worth checking
            </div>
            <ul className="mt-1.5 space-y-1.5">
              {digest.worth_checking.map((item) => (
                <li key={item.sha} className="flex items-start gap-2 text-xs">
                  <span className="font-mono text-[10px] text-prism-text-muted mt-0.5 shrink-0">
                    {item.sha.slice(0, 7)}
                  </span>
                  <span className="text-slate-200">
                    {item.text}
                    <span className="text-prism-text-muted"> — {item.reason}</span>
                  </span>
                </li>
              ))}
            </ul>
          </section>
        )}

        <div className="flex flex-wrap items-center gap-3 border-t border-white/[0.06] pt-3 text-[11px] text-prism-text-muted">
          {digest.authors.length > 0 && (
            <span className="flex items-center gap-1">
              <Users className="h-3 w-3" />
              {digest.authors.slice(0, 4).join(", ")}
              {digest.authors.length > 4 ? ` +${digest.authors.length - 4}` : ""}
            </span>
          )}
          <span>
            {digest.files_touched} files touched · +{digest.additions} / -{digest.deletions}
          </span>
          {!digest.used_llm && (
            <span className="flex items-center gap-1" title="Written from commit data; the local model was not reachable">
              <Sparkles className="h-3 w-3" />
              from recorded data
            </span>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

/**
 * Banner for the background pass that turns commits into plain English.
 * Shows progress while it runs, offers a way to start it when it has not run.
 */
export function PlainEnglishProgress({
  repoId,
  onSettled,
}: {
  repoId: string;
  onSettled?: () => void;
}) {
  const [statusState, setStatusState] = useState<{ repoId: string; status: ExplainStatus } | null>(null);
  const [starting, setStarting] = useState(false);
  const previous = useRef<{ repoId: string; status: ExplainStatus } | null>(null);
  const onSettledRef = useRef(onSettled);
  const requestRef = useRef(0);
  const inFlightRef = useRef(0);
  onSettledRef.current = onSettled;
  const status = statusState?.repoId === repoId ? statusState.status : null;

  const refresh = useCallback(async () => {
    if (inFlightRef.current) return;
    const requestId = ++requestRef.current;
    inFlightRef.current = requestId;
    try {
      const next = await api.getExplainStatus(repoId);
      if (requestId !== requestRef.current) return;
      const before = previous.current?.repoId === repoId ? previous.current.status : null;
      // Tell the page to reload its commits once the queue drains, so freshly
      // described lines appear without a manual refresh.
      if (before && next.pending === 0 && (before.pending > 0 || before.running)) {
        onSettledRef.current?.();
      }
      previous.current = { repoId, status: next };
      setStatusState({ repoId, status: next });
    } catch {
      // Leave whatever we already have on screen.
    } finally {
      if (requestId === requestRef.current) inFlightRef.current = 0;
    }
  }, [repoId]);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    previous.current = null;
    const schedule = () => {
      if (!stopped) timer = setTimeout(() => void refresh().finally(schedule), 4000);
    };
    void refresh().finally(schedule);
    return () => {
      stopped = true;
      requestRef.current += 1;
      inFlightRef.current = 0;
      if (timer) clearTimeout(timer);
    };
  }, [refresh]);

  if (!status || (status.pending === 0 && !status.running)) return null;

  const done = status.explained;
  const total = Math.max(status.total, 1);
  const pct = Math.round((done / total) * 100);

  return (
    <div className="rounded-lg border border-prism-mint/20 bg-prism-mint/[0.035] px-3.5 py-2.5">
      <div className="flex items-center justify-between gap-3">
        <p className="flex items-center gap-2 text-xs text-prism-text-muted">
          {status.running ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin text-prism-mint" />
              Translating commits into plain English — {done} of {total} done.
            </>
          ) : (
            <>
              <Sparkles className="h-3.5 w-3.5 text-prism-mint" />
              {status.pending} change{status.pending === 1 ? "" : "s"} still waiting for a
              plain-English description.
            </>
          )}
        </p>
        {!status.running && (
          <Button
            size="sm"
            variant="outline"
            className="h-7 text-xs shrink-0"
            disabled={starting}
            onClick={async () => {
              setStarting(true);
              try {
                await api.explainPendingCommits(repoId);
                await refresh();
              } finally {
                setStarting(false);
              }
            }}
          >
            {starting ? "Starting…" : "Describe them"}
          </Button>
        )}
      </div>
      <Progress value={pct} className="mt-2 h-1" />
    </div>
  );
}

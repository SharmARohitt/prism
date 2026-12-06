"use client";

import { useEffect, useState, useCallback, useRef } from "react";
import { useParams, useRouter } from "next/navigation";
import {
  CheckCircle2,
  AlertCircle,
  Loader2,
  XCircle,
  ArrowRight,
  GitBranch,
  Braces,
  Boxes,
  Layers,
  Sparkles,
} from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/PageHeader";
import { api, type IngestionStatus, type Repository } from "@/lib/api";

export default function OnboardingPage() {
  const params = useParams();
  const router = useRouter();
  const repoId = params.id as string;
  const [repo, setRepo] = useState<Repository | null>(null);
  const [status, setStatus] = useState<IngestionStatus | null>(null);
  const [polling, setPolling] = useState(true);
  const [retrying, setRetrying] = useState(false);
  const inFlightRef = useRef(false);

  const fetchStatus = useCallback(async () => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    try {
      const s = await api.getIngestionStatus(repoId);
      setStatus(s);
      if (
        s.selected_branch_ready ||
        s.indexing_status === "complete" ||
        s.indexing_status === "partial" ||
        s.indexing_status === "failed" ||
        s.status === "failed" ||
        s.status === "cancelled"
      ) {
        setPolling(false);
      }
    } catch {
      // Transient backend poll error — keep polling until terminal state
    } finally {
      inFlightRef.current = false;
    }
  }, [repoId]);

  useEffect(() => {
    api.getRepo(repoId).then(setRepo).catch(() => {});
    fetchStatus();
  }, [repoId, fetchStatus]);

  useEffect(() => {
    if (!polling) return;
    const interval = setInterval(fetchStatus, 2000);
    return () => clearInterval(interval);
  }, [polling, fetchStatus]);

  const isBranchReady = status?.selected_branch_ready === true;
  const isComplete = isBranchReady && status?.indexing_status === "complete";
  const isFailed =
    status?.indexing_status === "failed" ||
    status?.status === "failed" ||
    status?.status === "cancelled";
  const isPartial = isBranchReady && status?.indexing_status === "partial";
  const isRunning = status?.status === "running";
  const pct = Math.round(status?.progress || 0);
  const stageIndex: Record<string, number> = {
    cloning: 0,
    fetching: 0,
    discovering: 1,
    history: 1,
    indexing: 2,
    finishing: 4,
    completed: 5,
  };
  const currentStageIndex = status?.current_step
    ? stageIndex[status.current_step] ?? null
    : null;

  const stageByKey = new Map(
    (status?.stages ?? []).map((stage) => [stage.key ?? stage.name, stage]),
  );
  const steps = [
    {
      key: "git_mirror",
      label: "Creating the persistent Git mirror",
      hint: "A private copy of the repository history",
      icon: GitBranch,
      done: isComplete || status?.commit_sha != null || (currentStageIndex ?? -1) > 0,
    },
    {
      key: "structure_analysis",
      label: "Analyzing repository structure",
      hint: "Detecting languages, folders and entry points",
      icon: Layers,
      done:
        isComplete ||
        (currentStageIndex ?? -1) > 1 ||
        (status?.languages_detected != null &&
          Object.keys(status.languages_detected).length > 0),
    },
    {
      key: "file_symbol_indexing",
      label: "Indexing files and symbols",
      hint: "Naming every file and the pieces inside it",
      icon: Boxes,
      done: isComplete || (currentStageIndex ?? -1) > 2 || (status?.files_indexed ?? 0) > 0,
    },
    {
      key: "relationship_extraction",
      label: "Extracting call relationships",
      hint: "Working out which parts talk to which",
      icon: Braces,
      done:
        isComplete ||
        (currentStageIndex ?? -1) > 3 ||
        (status?.relationships_indexed ?? 0) > 0 ||
        (status?.symbols_indexed ?? 0) > 0,
    },
    {
      key: "repository_overview",
      label: "Building the repository overview",
      hint: "Writing the plain-English picture of the project",
      icon: Sparkles,
      done: isComplete || Boolean(status?.repository_overview?.summary),
    },
  ].map((step) => {
    const persisted = stageByKey.get(step.key);
    return { ...step, persisted };
  });
  const firstIncomplete = steps.findIndex(
    (step) => !(step.persisted ? ["completed", "complete", "partially_completed", "partially_complete"].includes(step.persisted.status) : step.done),
  );
  const activeStepIndex = currentStageIndex ?? firstIncomplete;

  const retry = async () => {
    setRetrying(true);
    try {
      await api.retryIngestion(repoId);
      setPolling(true);
      await fetchStatus();
    } finally {
      setRetrying(false);
    }
  };

  return (
    <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
      <PageHeader
        eyebrow="Repository onboarding"
        title={repo?.full_name || "Loading repository…"}
        description={
          isComplete
            ? "Your selected branch is ready. Other discovered branches continue syncing in the background."
            : isPartial
              ? status?.indexing_summary || "Some parts of the repository were indexed, but coverage is incomplete."
              : isFailed
                ? "Something interrupted ingestion. The details below show what needs attention."
                : status?.status === "queued"
                  ? status?.worker_ready === false
                    ? "Background worker is unavailable or paused — retry once the worker service is healthy."
                    : status?.indexing_summary || "Queued for a worker to pick this up. This page updates automatically."
                  : status?.indexing_summary || "PRISM is reading the repository and building its map. This page updates automatically."
        }
        meta={
          <>
            <Badge variant={isComplete ? "success" : isFailed ? "error" : isPartial ? "warning" : "info"}>
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  isComplete ? "bg-emerald-400" : isFailed ? "bg-red-400" : isPartial ? "bg-amber-400" : "bg-sky-400"
                }`}
              />
              {status?.indexing_status || status?.status || "starting"}
            </Badge>
            {status?.worker_status && !isComplete && !isFailed && (
              <span className="prism-chip">worker {status.worker_status}</span>
            )}
            {status?.commit_sha && (
              <span className="prism-chip">commit {status.commit_sha.substring(0, 12)}</span>
            )}
          </>
        }
        actions={
          <>
            {(isComplete || isPartial) && (
              <Button onClick={() => router.push(`/repos/${repoId}`)}>
                View dashboard
                <ArrowRight className="ml-1.5 h-4 w-4" />
              </Button>
            )}
            {isFailed && (
              <Button variant="outline" disabled={retrying} onClick={retry}>
                {retrying ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : null}
                {retrying ? "Retrying…" : "Retry ingestion"}
              </Button>
            )}
          </>
        }
      />

      {/* Progress */}
      <Card className="prism-reveal" style={{ "--reveal-delay": "60ms" } as React.CSSProperties}>
        <CardContent className="p-5 sm:p-6">
          <div className="flex flex-col items-center gap-6 sm:flex-row sm:items-center sm:gap-8">
            <div className="relative shrink-0">
              {!isComplete && !isPartial && !isFailed && (
                <span className="prism-pulse-ring absolute inset-0 rounded-full" aria-hidden />
              )}
              <div
                className="relative h-28 w-28 rounded-full p-[3px] transition-all duration-700"
                style={{
                  background: isFailed
                    ? `conic-gradient(from -90deg, #f87171 0deg ${pct * 3.6}deg, rgba(255,255,255,0.07) ${
                        pct * 3.6
                      }deg 360deg)`
                    : `conic-gradient(from -90deg, #5eead4 0deg, #38bdf8 ${
                        pct * 3.6
                      }deg, rgba(255,255,255,0.07) ${pct * 3.6}deg 360deg)`,
                }}
              >
                <div className="grid h-full w-full place-items-center rounded-full bg-[#080c10] text-center">
                  <div>
                    <p className="text-2xl font-semibold tabular-nums leading-none text-slate-50">
                      {pct}%
                    </p>
                    <p className="prism-eyebrow mt-1.5 text-[8px]">
                      {isFailed
                        ? "interrupted"
                        : isComplete
                          ? "complete"
                          : isPartial
                            ? "partial"
                          : status?.status === "queued"
                            ? "queued"
                            : "working"}
                    </p>
                  </div>
                </div>
              </div>
            </div>

            <div className="min-w-0 flex-1 text-center sm:text-left">
              <p className="text-[15px] font-semibold text-slate-100">
                {isComplete
                  ? "Ingestion complete"
                  : isPartial
                    ? "Indexing partial"
                    : isFailed
                      ? "Ingestion needs attention"
                      : status?.status === "queued"
                        ? "Waiting to start"
                        : "Reading the repository…"}
              </p>
              <p className="mt-1 text-[13px] leading-relaxed text-prism-text-muted">
                {isComplete
                  ? "You can open the dashboard, timeline, or architecture map now."
                  : isPartial
                    ? status?.indexing_summary || "Some parts indexed, but coverage incomplete. See details below."
                    : isFailed
                      ? status?.indexing_summary || "Ingestion encountered issues."
                      : "You can leave this page — ingestion keeps running in the background."}
              </p>
              <Progress value={pct} className="mt-3" />
              {(status?.error_message || status?.errors?.length) && (
                <div className="mt-3 space-y-2">
                  {status?.error_message && (
                    <p className="flex items-start gap-1.5 text-xs text-prism-danger">
                      <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      {status.error_message}
                    </p>
                  )}
                  {status?.errors?.slice(0, 3).map((err, i) => (
                    <p key={i} className="flex items-start gap-1.5 text-xs text-prism-danger">
                      <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      {err}
                    </p>
                  ))}
                </div>
              )}
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Steps */}
      <Card className="prism-reveal" style={{ "--reveal-delay": "90ms" } as React.CSSProperties}>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-3">
            <CardTitle>What PRISM is doing</CardTitle>
            <span className="prism-eyebrow">
              {steps.filter((s) => s.done).length} of {steps.length} done
            </span>
          </div>
        </CardHeader>
        <CardContent>
          <div className="relative space-y-1.5">
            <span
              aria-hidden
              className="absolute left-[15px] top-4 bottom-4 w-px"
              style={{
                background:
                  "linear-gradient(180deg, rgba(94,234,212,0.4), rgba(56,189,248,0.18), rgba(126,164,177,0.06))",
              }}
            />
            {steps.map((step, i) => {
              const persisted = step.persisted;
              const pStatus = persisted?.status;
              const isDone = pStatus
                ? ["completed", "complete", "partially_completed", "partially_complete"].includes(pStatus)
                : step.done;
              const isStagePartial = pStatus
                ? ["partially_completed", "partially_complete"].includes(pStatus)
                : false;
              const isStageFailed = pStatus ? pStatus === "failed" : isFailed;
              const isCurrent = pStatus
                ? pStatus === "running"
                : isRunning && !isDone && i === activeStepIndex;
              const isQueued = pStatus
                ? pStatus === "queued"
                : status?.status === "queued" && !isDone && i === firstIncomplete;
              const countText =
                persisted && persisted.processed != null && persisted.total != null
                  ? ` (${persisted.processed}/${persisted.total})`
                  : "";
              const durationText =
                persisted && persisted.duration_ms != null
                  ? ` · ${(persisted.duration_ms / 1000).toFixed(1)}s`
                  : "";
              const hintText = `${persisted?.operation || step.hint}${countText}${durationText}`;
              const Icon = step.icon;
              return (
                <div key={step.key} className="relative flex items-center gap-3.5 py-1.5">
                  <span
                    className={
                      isDone
                        ? "relative z-10 grid h-8 w-8 shrink-0 place-items-center rounded-full border border-emerald-400/30 bg-emerald-400/[0.12] text-emerald-300"
                        : isCurrent && !isStageFailed
                          ? "relative z-10 grid h-8 w-8 shrink-0 place-items-center rounded-full border border-prism-mint/30 bg-prism-mint/[0.12] text-prism-mint"
                          : isStageFailed
                            ? "relative z-10 grid h-8 w-8 shrink-0 place-items-center rounded-full border border-red-400/30 bg-red-400/[0.1] text-red-300"
                            : "relative z-10 grid h-8 w-8 shrink-0 place-items-center rounded-full border border-white/[0.09] bg-[#0a0e12] text-slate-500"
                    }
                  >
                    {isDone ? (
                      <CheckCircle2 className="h-4 w-4" />
                    ) : isStageFailed ? (
                      <XCircle className="h-4 w-4" />
                    ) : isCurrent ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Icon className="h-4 w-4" />
                    )}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p
                      className={`text-[13px] font-medium ${
                        isDone ? "text-slate-200" : isCurrent ? "text-white" : isQueued ? "text-slate-300" : "text-slate-400"
                      }`}
                    >
                      {step.label}
                    </p>
                    <p className="mt-0.5 text-[11px] text-prism-text-muted">
                      {persisted?.error || hintText}
                    </p>
                  </div>
                  <span
                    className={`shrink-0 text-[10px] uppercase tracking-[0.14em] ${
                      isStagePartial
                        ? "text-amber-300/80"
                        : isDone
                          ? "text-emerald-300/80"
                          : isCurrent && !isStageFailed
                            ? "text-prism-mint/80"
                            : isQueued
                              ? "text-sky-300/80"
                              : isStageFailed
                                ? "text-red-300/80"
                                : "text-slate-600"
                    }`}
                    style={{ fontFamily: "var(--font-mono)" }}
                  >
                    {isStagePartial
                      ? "partial"
                      : isDone
                        ? "done"
                        : isStageFailed
                          ? "interrupted"
                          : isQueued
                            ? "queued"
                            : isCurrent
                              ? "working"
                              : "waiting"}
                  </span>
                </div>
              );
            })}
          </div>
          {isBranchReady && (status?.symbols_indexed ?? 0) === 0 && (
            <p className="mt-3 border-t border-white/[0.06] pt-3 text-xs text-prism-text-muted">
              No supported source files were found for symbol extraction. Every file is still
              indexed.
            </p>
          )}
        </CardContent>
      </Card>

      {/* Languages detected */}
      {status?.languages_detected && Object.keys(status.languages_detected).length > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle>Detected languages</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="flex flex-wrap gap-2">
              {Object.entries(status.languages_detected).map(([lang, count]) => (
                <span key={lang} className="prism-chip">
                  <span className="h-1.5 w-1.5 rounded-full bg-prism-mint/80" />
                  {lang}
                  <span className="text-prism-text-muted">· {count} files</span>
                </span>
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {/* Stats */}
      {((status?.files_indexed ?? 0) > 0 || (status?.symbols_indexed ?? 0) > 0) && (
        <div className="grid grid-cols-2 gap-3 sm:gap-4">
          <StatBox label="Files indexed" value={status?.files_indexed || 0} />
          <StatBox label="Symbols extracted" value={status?.symbols_indexed || 0} />
        </div>
      )}

      {/* Errors */}
      {status?.errors && status.errors.length > 0 && (
        <Card className="border-prism-danger/25">
          <CardHeader className="pb-3">
            <CardTitle className="text-prism-danger">Errors</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1.5">
            {status.errors.map((err, i) => (
              <div key={i} className="flex items-start gap-2 text-sm">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-prism-danger" />
                <span className="text-prism-text-muted">{err}</span>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {/* Warnings */}
      {status?.warnings && status.warnings.length > 0 && (
        <Card className="border-amber-400/20">
          <CardHeader className="pb-3">
            <CardTitle className="text-amber-300">Warnings</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1.5">
            {status.warnings.map((warn, i) => (
              <div key={i} className="flex items-start gap-2 text-sm">
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-prism-warning" />
                <span className="text-prism-text-muted">{warn}</span>
              </div>
            ))}
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function StatBox({ label, value }: { label: string; value: number }) {
  return (
    <div className="prism-surface prism-card-hover px-4 py-3.5">
      <p className="prism-eyebrow">{label}</p>
      <p className="mt-2 text-2xl font-semibold tabular-nums text-slate-50">
        {value.toLocaleString()}
      </p>
    </div>
  );
}

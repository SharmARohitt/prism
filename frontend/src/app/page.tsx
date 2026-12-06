"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Activity,
  ArrowDownRight,
  ArrowRight,
  Eye,
  FileCode2,
  FileSearch,
  GitBranch,
  Github,
  Lock,
  Search,
  ShieldCheck,
  Star,
  Loader2,
  CheckCircle2,
  AlertCircle,
  RefreshCw,
  ChevronDown,
  Layers,
  Code2,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, type HealthResponse, type Repository } from "@/lib/api";
import { PrismIcon } from "@/components/icons";
import PrismShowcase from "@/components/PrismShowcase";
import styles from "./page.module.css";
import { cn } from "@/lib/utils";

// ── Branch info returned by /api/repositories/inspect ─────────
type BranchInfo = {
  name: string;
  sha: string;
  is_default: boolean;
  protected: boolean;
};

type InspectResult = {
  url: string;
  provider: string;
  full_name: string;
  name: string;
  description: string | null;
  default_branch: string;
  branches: BranchInfo[];
  stars: number | null;
  language: string | null;
  is_public: boolean;
  already_connected: boolean;
  connected_repo_id: string | null;
  fetch_error: string | null;
};

// ── Provider icon ──────────────────────────────────────────────
function ProviderBadge({ provider }: { provider: string }) {
  if (provider === "github") {
    return (
      <span className="flex items-center gap-1 text-[10px] font-mono text-slate-500 uppercase tracking-widest">
        <Github className="h-3 w-3" />
        GitHub
      </span>
    );
  }
  return (
    <span className="flex items-center gap-1 text-[10px] font-mono text-slate-500 uppercase tracking-widest">
      <GitBranch className="h-3 w-3" />
      {provider}
    </span>
  );
}

// ── Branch list item ───────────────────────────────────────────
function BranchRow({
  branch,
  selected,
  onSelect,
}: {
  branch: BranchInfo;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      className={cn(
        "group relative w-full flex items-center gap-3 rounded-md px-3 py-2.5 text-left transition-all duration-150 cursor-pointer border",
        selected
          ? "border-teal-500/60 bg-teal-500/8 shadow-[0_0_0_1px_rgba(94,234,212,0.2)]"
          : "border-transparent hover:border-slate-700 bg-transparent hover:bg-white/[0.03]",
      )}
      aria-pressed={selected}
    >
      {/* Selection dot */}
      <span
        className={cn(
          "shrink-0 w-3.5 h-3.5 rounded-full border-2 flex items-center justify-center transition-all",
          selected
            ? "border-teal-400 bg-teal-400"
            : "border-slate-600 group-hover:border-slate-400",
        )}
      >
        {selected && (
          <span className="w-1.5 h-1.5 rounded-full bg-[#07090c]" />
        )}
      </span>

      {/* Branch name */}
      <span className="flex-1 min-w-0">
        <span
          className={cn(
            "text-sm font-medium truncate block leading-snug",
            selected ? "text-teal-300" : "text-slate-300 group-hover:text-slate-100",
          )}
        >
          {branch.name}
        </span>
        {branch.sha && (
          <span className="text-[10px] font-mono text-slate-600">{branch.sha}</span>
        )}
      </span>

      {/* Badges */}
      <div className="flex items-center gap-1.5 shrink-0">
        {branch.is_default && (
          <span className="text-[9px] font-semibold uppercase tracking-widest px-1.5 py-0.5 rounded bg-teal-500/15 text-teal-400 border border-teal-500/25">
            default
          </span>
        )}
        {branch.protected && (
          <span className="text-[9px] font-semibold uppercase tracking-widest px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 border border-amber-500/20">
            protected
          </span>
        )}
      </div>
    </button>
  );
}

// ── Repo preview card ──────────────────────────────────────────
function RepoPreviewCard({ info }: { info: InspectResult }) {
  return (
    <div
      className="rounded-lg border px-4 py-3 mb-4 flex items-start gap-3"
      style={{ borderColor: "rgba(94,234,212,0.18)", backgroundColor: "rgba(10,20,28,0.9)" }}
    >
      <div
        className="shrink-0 w-9 h-9 rounded-md flex items-center justify-center mt-0.5"
        style={{ backgroundColor: "rgba(94,234,212,0.1)", border: "1px solid rgba(94,234,212,0.2)" }}
      >
        <Github className="h-4 w-4" style={{ color: "#5eead4" }} />
      </div>
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-sm font-semibold text-slate-100 truncate">{info.full_name}</span>
          <ProviderBadge provider={info.provider} />
          {info.stars !== null && (
            <span className="flex items-center gap-0.5 text-[10px] text-slate-500">
              <Star className="h-2.5 w-2.5" />
              {info.stars.toLocaleString()}
            </span>
          )}
          {info.language && (
            <span className="flex items-center gap-0.5 text-[10px] text-slate-500">
              <Code2 className="h-2.5 w-2.5" />
              {info.language}
            </span>
          )}
        </div>
        {info.description && (
          <p className="text-xs text-slate-500 mt-0.5 leading-relaxed line-clamp-2">
            {info.description}
          </p>
        )}
        {info.already_connected && (
          <span className="inline-flex items-center gap-1 text-[10px] text-teal-400 mt-1">
            <CheckCircle2 className="h-3 w-3" />
            Already connected — will re-sync
          </span>
        )}
      </div>
    </div>
  );
}

// ── Main landing page ──────────────────────────────────────────
export default function LandingPage() {
  const router = useRouter();
  const inputRef = useRef<HTMLInputElement>(null);

  const [url, setUrl] = useState("");
  const [inspecting, setInspecting] = useState(false);
  const [inspectResult, setInspectResult] = useState<InspectResult | null>(null);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [selectedBranch, setSelectedBranch] = useState<string>("");
  const [connecting, setConnecting] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);
  const [repos, setRepos] = useState<Repository[]>([]);
  const [removingRepoIds, setRemovingRepoIds] = useState<Set<string>>(new Set());
  const [clearingAll, setClearingAll] = useState(false);
  const [repoActionError, setRepoActionError] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastInspectedUrl = useRef<string>("");

  useEffect(() => {
    api.listRepos().then(r => setRepos(r.repositories)).catch(() => {});
    api.health().then(setHealth).catch(() => {});
  }, []);

  // ── URL analysis (debounced, fires on change) ──────────────
  const analyseUrl = useCallback(async (rawUrl: string) => {
    const trimmed = rawUrl.trim();
    if (!trimmed || trimmed === lastInspectedUrl.current) return;

    // Basic structure check before hitting the API
    if (!trimmed.includes(".") || trimmed.length < 10) {
      setInspectResult(null);
      return;
    }

    // Look like a repo URL?
    const looksLikeGithub = /github\.com\/[\w.-]+\/[\w.-]+/i.test(trimmed);
    const looksLikeGit = /^https?:\/\/|^git@/i.test(trimmed);
    if (!looksLikeGithub && !looksLikeGit) {
      setInspectResult(null);
      return;
    }

    lastInspectedUrl.current = trimmed;
    setInspecting(true);
    setInspectResult(null);
    setInspectError(null);
    setSelectedBranch("");
    setConnectError(null);

    try {
      const result = await api.inspectRepo(trimmed);
      setInspectResult(result);
      // Auto-select the default branch
      setSelectedBranch(result.default_branch);
    } catch (e) {
      setInspectError(e instanceof Error ? e.message : "Could not analyse repository URL");
    } finally {
      setInspecting(false);
    }
  }, []);

  const handleUrlChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const val = e.target.value;
    setUrl(val);
    // Reset if user clears the field
    if (!val.trim()) {
      setInspectResult(null);
      setInspectError(null);
      setSelectedBranch("");
      lastInspectedUrl.current = "";
      return;
    }
    // Debounce — analyse after 600ms of no typing
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => analyseUrl(val), 600);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      if (debounceRef.current) clearTimeout(debounceRef.current);
      analyseUrl(url);
    }
  };

  const handleManualAnalyse = () => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    lastInspectedUrl.current = ""; // force re-fetch
    analyseUrl(url);
  };

  // ── Connect with selected branch ───────────────────────────
  const handleConnect = async () => {
    const trimmed = url.trim();
    if (!trimmed) return;
    const branch = selectedBranch || inspectResult?.default_branch || "main";
    setConnecting(true);
    setConnectError(null);
    try {
      const repo = await api.connectRepo(trimmed, inspectResult?.provider, branch);
      router.push(`/repos/${repo.id}/onboarding`);
    } catch (e) {
      setConnectError(e instanceof Error ? e.message : "Failed to connect repository");
    } finally {
      setConnecting(false);
    }
  };

  const handleClearAll = async () => {
    if (clearingAll) return;
    setClearingAll(true);
    setRepoActionError(null);
    try {
      await api.deleteAllRepos();
      setRepos([]);
    } catch (e) {
      setRepoActionError(
        e instanceof Error ? e.message : "Could not clear connected repositories",
      );
    } finally {
      setClearingAll(false);
    }
  };

  const handleRemoveRepo = async (
    event: React.MouseEvent<HTMLButtonElement>,
    repoId: string,
  ) => {
    event.stopPropagation();
    if (removingRepoIds.has(repoId) || clearingAll) return;
    setRemovingRepoIds(current => new Set(current).add(repoId));
    setRepoActionError(null);
    try {
      await api.deleteRepo(repoId);
      setRepos(current => current.filter(repo => repo.id !== repoId));
    } catch (e) {
      setRepoActionError(
        e instanceof Error ? e.message : "Could not remove the repository",
      );
    } finally {
      setRemovingRepoIds(current => {
        const next = new Set(current);
        next.delete(repoId);
        return next;
      });
    }
  };

  const hasInspect = !!inspectResult;
  const canConnect = !!url.trim() && !connecting;

  return (
    <div className={styles.page}>
      <div className={styles.content}>
        {/* ── Hero ───────────────────────────────────────────── */}
        <section className={styles.hero} aria-labelledby="home-heading">
          <div className={styles.heroCopy}>
            <div className={styles.identity}>
              <PrismIcon className={styles.brandIcon} aria-hidden="true" />
              <span>PRISM</span>
              <span className={styles.identityDivider} />
              <span className={styles.identityDescriptor}>REPOSITORY INTELLIGENCE</span>
            </div>
            <p className={styles.kicker}>
              <span className={styles.kickerMark} />
              SEE BEYOND THE DIFF
            </p>
            <h1 id="home-heading" className={styles.headline}>
              Understand
              <br />
              the <span>change.</span>
            </h1>
            <p className={styles.intro}>Explain the risk. Prove the review.</p>
            <p className={styles.description}>
              Persistent Repository Intelligence &amp; Security Mapping. Connect a
              repository for evidence-backed, plain-English security explanations
              for every code change.
            </p>
            <a className={styles.scrollCue} href="#connect">
              <span>GET STARTED</span>
              <ArrowDownRight aria-hidden="true" />
            </a>
          </div>

          <div className={styles.visual} aria-hidden="true">
            <PrismShowcase />
          </div>
        </section>

        {/* ── Connect section ─────────────────────────────────── */}
        <section
          className={styles.connectSection}
          id="connect"
          aria-labelledby="connect-heading"
        >
          <div className={styles.connectHeading}>
            <span className={styles.sectionIndex}>01 / CONNECT</span>
            <h2 id="connect-heading">Start with a repository.</h2>
            <p className="text-xs mt-2 leading-relaxed" style={{ color: "#7a9098", maxWidth: 220 }}>
              Paste any GitHub URL. Branches are detected automatically — pick the one you want to analyse.
            </p>
          </div>

          {/* ── The form panel ─────────────────────────────── */}
          <div className={styles.connectForm}>
            {/* URL input row */}
            <label className={styles.inputLabel} htmlFor="repository-url">
              Repository URL
            </label>
            <div className={styles.inputRow}>
              <div className="relative flex-1">
                <Input
                  ref={inputRef}
                  id="repository-url"
                  type="text"
                  placeholder="https://github.com/owner/repo"
                  value={url}
                  onChange={handleUrlChange}
                  onKeyDown={handleKeyDown}
                  className={styles.repositoryInput}
                  aria-describedby="connect-assurances"
                  autoComplete="off"
                  spellCheck={false}
                />
                {/* Inline status icon */}
                <span className="absolute right-3 top-1/2 -translate-y-1/2 pointer-events-none">
                  {inspecting && (
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-500" />
                  )}
                  {!inspecting && hasInspect && !inspectError && (
                    <CheckCircle2 className="h-3.5 w-3.5 text-teal-500" />
                  )}
                  {!inspecting && inspectError && (
                    <AlertCircle className="h-3.5 w-3.5 text-amber-400" />
                  )}
                </span>
              </div>

              {/* Analyse / re-analyse button */}
              {!hasInspect && !inspecting && url.trim() && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={handleManualAnalyse}
                  className={styles.connectButton}
                  style={{ height: 48, background: "transparent" }}
                >
                  <Search className="h-4 w-4 mr-2" />
                  Analyse
                </Button>
              )}

              {/* Re-analyse if already inspected */}
              {hasInspect && (
                <Button
                  type="button"
                  variant="outline"
                  onClick={handleManualAnalyse}
                  disabled={inspecting}
                  title="Re-fetch branches"
                  className="shrink-0 h-12 px-3 border-slate-700 bg-transparent text-slate-500 hover:text-slate-300"
                >
                  <RefreshCw className={cn("h-3.5 w-3.5", inspecting && "animate-spin")} />
                </Button>
              )}
            </div>

            {/* Inspect error */}
            {inspectError && (
              <p
                className="mt-2 text-xs flex items-center gap-1.5"
                style={{ color: "#fb923c" }}
              >
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                {inspectError}
              </p>
            )}

            {/* Inspect result — repo card + branch list */}
            {hasInspect && (
              <div className="mt-4 animate-fade-in">
                {/* Repo metadata card */}
                <RepoPreviewCard info={inspectResult} />

                {/* Branch selector */}
                <div
                  className="rounded-lg border overflow-hidden"
                  style={{
                    borderColor: "rgba(50,70,88,0.6)",
                    backgroundColor: "rgba(8,14,20,0.95)",
                  }}
                >
                  {/* Header */}
                  <div
                    className="flex items-center justify-between px-3 py-2 border-b"
                    style={{ borderColor: "rgba(50,70,88,0.5)" }}
                  >
                    <div className="flex items-center gap-2">
                      <Layers className="h-3.5 w-3.5" style={{ color: "#5eead4" }} />
                      <span className="text-xs font-semibold text-slate-300">
                        Select branch to analyse
                      </span>
                    </div>
                    <span className="text-[10px] font-mono text-slate-600">
                      {inspectResult.branches.length} branch{inspectResult.branches.length !== 1 ? "es" : ""}
                    </span>
                  </div>

                  {/* Branch list — scrollable */}
                  <div
                    className="overflow-y-auto no-scrollbar p-1.5 space-y-0.5"
                    style={{ maxHeight: 220 }}
                  >
                    {inspectResult.branches.map(branch => (
                      <BranchRow
                        key={branch.name}
                        branch={branch}
                        selected={selectedBranch === branch.name}
                        onSelect={() => setSelectedBranch(branch.name)}
                      />
                    ))}
                  </div>
                </div>

                {/* Connect button */}
                <div className="mt-3">
                  <Button
                    onClick={handleConnect}
                    disabled={!canConnect || !selectedBranch}
                    size="lg"
                    className={styles.connectButton}
                    style={{ width: "100%", height: 48 }}
                  >
                    {connecting ? (
                      <>
                        <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                        Connecting…
                      </>
                    ) : (
                      <>
                        Connect &amp; analyse
                        <span className="ml-2 text-xs opacity-70 font-mono">
                          {selectedBranch}
                        </span>
                        <ArrowRight className="ml-auto h-4 w-4" />
                      </>
                    )}
                  </Button>

                  {connectError && (
                    <p className="mt-2 text-xs flex items-center gap-1.5" style={{ color: "#f87171" }}>
                      <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                      {connectError}
                    </p>
                  )}
                </div>
              </div>
            )}

            {/* Assurances (always visible) */}
            {!hasInspect && (
              <div className={styles.assurances} id="connect-assurances">
                <span>
                  <Lock aria-hidden="true" />
                  Source code stays on your infrastructure
                </span>
                <span>
                  <ShieldCheck aria-hidden="true" />
                  Evidence-backed analysis, never AI-only claims
                </span>
              </div>
            )}
          </div>
        </section>

        {/* ── Live status ─────────────────────────────────────── */}
        <section className={styles.statusSection} aria-label="System status">
          <div className={styles.statusHeading}>
            <span className={styles.sectionIndex}>LIVE STATUS</span>
            <span className={styles.statusPulse} />
          </div>
          <div className={styles.statusGrid}>
            <StatusItem
              icon={<Activity aria-hidden="true" />}
              label="LLM MODEL"
              value={health?.llm_available ? health.llm_model : "Not connected"}
              status={health?.llm_available ? "online" : "offline"}
            />
            <StatusItem
              icon={<ShieldCheck aria-hidden="true" />}
              label="BACKEND"
              value={health ? `v${health.version}` : "Checking..."}
              status={health ? "online" : "offline"}
            />
            <StatusItem
              icon={<GitBranch aria-hidden="true" />}
              label="DATABASE"
              value={health?.database || "Unknown"}
              status={health ? "online" : "offline"}
            />
          </div>
        </section>

        {/* ── Recent repos ─────────────────────────────────────── */}
        {repos.length > 0 && (
          <section className={styles.recentSection} aria-labelledby="recent-heading">
            <div className={styles.sectionTitleRow}>
              <div>
                <span className={styles.sectionIndex}>02 / YOUR WORKSPACE</span>
                <h2 id="recent-heading">Recently connected</h2>
              </div>
              <div className={styles.repoHeaderActions}>
                <span className={styles.repoCount}>
                  {String(repos.length).padStart(2, "0")} REPOSITORIES
                </span>
                <button
                  type="button"
                  className={styles.clearAllButton}
                  onClick={handleClearAll}
                  disabled={clearingAll || removingRepoIds.size > 0}
                  aria-busy={clearingAll}
                  aria-live="polite"
                >
                  {clearingAll ? (
                    <>
                      <Loader2 className={styles.clearAllSpinner} aria-hidden="true" />
                      Clearing…
                    </>
                  ) : (
                    "Clear all"
                  )}
                </button>
              </div>
            </div>
            <div className={styles.repoList}>
              {repos.map(repo => (
                <div key={repo.id} className={styles.repoCard}>
                  <button
                    type="button"
                    onClick={() => router.push(`/repos/${repo.id}`)}
                    className={styles.repoButton}
                  >
                    <span className={styles.repoIcon}>
                      <Github aria-hidden="true" />
                    </span>
                    <span className={styles.repoInfo}>
                      <span className={styles.repoName}>{repo.full_name}</span>
                      <span className={styles.repoMeta}>
                        {repo.provider} <span>·</span> {repo.default_branch}
                      </span>
                    </span>
                    <ArrowRight className={styles.repoArrow} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    className={styles.removeRepoButton}
                    onClick={event => handleRemoveRepo(event, repo.id)}
                    disabled={removingRepoIds.has(repo.id) || clearingAll}
                    aria-label={
                      removingRepoIds.has(repo.id)
                        ? `Removing ${repo.full_name}`
                        : `Remove ${repo.full_name}`
                    }
                    aria-busy={removingRepoIds.has(repo.id)}
                    title={`Remove ${repo.full_name}`}
                  >
                    {removingRepoIds.has(repo.id) ? (
                      <Loader2 className={styles.removeSpinner} aria-hidden="true" />
                    ) : (
                      <X aria-hidden="true" />
                    )}
                  </button>
                </div>
              ))}
            </div>
            {repoActionError && (
              <p className={styles.repoActionError} role="alert">
                <AlertCircle aria-hidden="true" />
                {repoActionError}
              </p>
            )}
          </section>
        )}

        {/* ── Features ─────────────────────────────────────────── */}
        <section className={styles.features} aria-labelledby="approach-heading">
          <div className={styles.featureIntro}>
            <span className={styles.sectionIndex}>03 / THE APPROACH</span>
            <h2 id="approach-heading">Clarity you can trace.</h2>
          </div>
          <FeatureItem
            number="A"
            icon={<FileSearch aria-hidden="true" />}
            title="Persistent intelligence"
            description="Index a repository once. Reuse unchanged entries. Maintain a version-aware understanding of the codebase."
          />
          <FeatureItem
            number="B"
            icon={<Search aria-hidden="true" />}
            title="Evidence-first review"
            description="Every claim links to source code, scanner results, or tool evidence. No AI-only safety claims."
          />
          <FeatureItem
            number="C"
            icon={<Eye aria-hidden="true" />}
            title="Plain-English reports"
            description="An executive summary for non-technical reviewers and technical evidence for engineers."
          />
        </section>

        <footer className={styles.footer}>
          <div className={styles.footerBrand}>
            <PrismIcon aria-hidden="true" />
            <span>PRISM</span>
          </div>
          <span>UNDERSTAND THE CHANGE. EXPLAIN THE RISK. PROVE THE REVIEW.</span>
        </footer>
      </div>
    </div>
  );
}

// ── Sub-components ──────────────────────────────────────────────

function StatusItem({
  icon,
  label,
  value,
  status,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  status: "online" | "offline";
}) {
  return (
    <div className={styles.statusItem}>
      <div className={styles.statusLabel}>
        {icon}
        {label}
        <span className={cn(styles.statusDot, status === "online" && styles.online)} />
      </div>
      <p>{value}</p>
    </div>
  );
}

function FeatureItem({
  number,
  icon,
  title,
  description,
}: {
  number: string;
  icon: React.ReactNode;
  title: string;
  description: string;
}) {
  return (
    <div className={styles.featureItem}>
      <div className={styles.featureTopline}>
        <span>{number}</span>
        {icon}
      </div>
      <h3>{title}</h3>
      <p>{description}</p>
    </div>
  );
}

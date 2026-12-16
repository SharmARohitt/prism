/**
 * PRISM API client — typed wrappers for all backend endpoints.
 */

import type { EvidenceClass, GraphNodeType, RelationType } from "./graphTypes";

const API_BASE = (process.env.NEXT_PUBLIC_API_URL || "").replace(/\/+$/, "");

/** An HTTP failure from the API, including FastAPI's unmodified `detail`. */
export class APIError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown, statusText?: string) {
    const message =
      typeof detail === "string" && detail
        ? detail
        : detail != null
          ? JSON.stringify(detail)
          : statusText || `API error: ${status}`;
    super(message);
    this.name = "APIError";
    this.status = status;
    this.detail = detail;
  }
}

export async function apiFetch<T>(path: string, options?: RequestInit & { timeout?: number }): Promise<T> {
  const headers = new Headers(options?.headers);
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");

  // Add timeout via AbortController (default 60 seconds, can be overridden)
  const timeoutMs = options?.timeout ?? 60000;
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const res = await fetch(`${API_BASE}${path}`, {
      ...options,
      credentials: options?.credentials ?? "include",
      headers,
      signal: controller.signal,
    });

    if (!res.ok) {
      const body = await res.json().catch(() => null);
      const detail = body && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : res.statusText;
      throw new APIError(res.status, detail, res.statusText);
    }

    return res.json();
  } catch (err) {
    // Handle abort errors (timeout)
    if (err instanceof Error && err.name === "AbortError") {
      throw new Error("Request timed out. Backend may be offline or processing is taking too long.");
    }
    throw err;
  } finally {
    clearTimeout(timeoutId);
  }
}

function toQuery(values: Record<string, string | number | boolean | null | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== null && value !== undefined && value !== "") params.set(key, String(value));
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

// ── Types ──────────────────────────────────────────────────

export interface Repository {
  id: string;
  url: string;
  provider: string;
  deployment_type: "cloud" | "data_center" | null;
  full_name: string;
  default_branch: string;
  selected_branch: string | null;
  production_branch: string | null;
  security_review_branch: string | null;
  mirror_path: string | null;
  description: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface LanguageStat {
  language: string;
  file_count: number;
  symbol_count: number;
  percentage: number;
}

export interface FileChangeFrequency {
  file_path: string;
  change_count: number;
  last_modified: string | null;
  reference_count: number;
  status: string;
}

export interface IndexVersion {
  id: string;
  repository_id: string;
  commit_sha: string;
  analyzer_version: string;
  status: string;
  languages: Record<string, number>;
  files_indexed: number;
  symbols_indexed: number;
  relationships_indexed: number;
  files_unsupported: string[];
  errors: string[];
  warnings: string[];
  source_size_bytes?: number | null;
  source_file_count?: number | null;
  source_size_measured_at?: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface RepositoryStorage {
  status: "ready" | "preparing" | "stale";
  snapshot_sha: string | null;
  source_bytes: number | null;
  source_file_count: number | null;
  source_measured_at: string | null;
  mirror_bytes: number | null;
  mirror_measured_at: string | null;
}

export interface RepositoryOverview {
  repository: Repository;
  commit_sha: string | null;
  default_branch: string;
  selected_branch: string;
  branch_head_commit_sha: string | null;
  analysis_current: boolean;
  storage: RepositoryStorage;
  languages: LanguageStat[];
  total_files: number;
  total_symbols: number;
  total_relationships: number;
  frequently_changed: FileChangeFrequency[];
  recent_commits: Array<{
    sha: string;
    full_sha: string;
    message: string;
    author: string;
    external_commit_url: string | null;
    committed_at: string | null;
    explanation?: string | null;
    explanation_detail?: Partial<CommitExplanationDetail> | null;
    category?: string;
  }>;
  index_status: string;
  index_version: IndexVersion | null;
}

export type BranchRole =
  | "default"
  | "selected"
  | "security_review"
  | "production"
  | "pr_source"
  | "pr_target";

export interface BranchInfo {
  id: string;
  name: string;
  roles: BranchRole[];
  is_default: boolean;
  is_accessible: boolean;
  is_deleted: boolean;
  head_commit_sha: string | null;
  analyzed_commit_sha: string | null;
  analysis_current: boolean;
  analysis_version: string | null;
  analysis_status: string | null;
  latest_commit: {
    sha: string;
    short_sha: string;
    message: string;
    committed_at: string | null;
  } | null;
  commit_count: number;
  sync_status: string;
  last_synced_at: string | null;
  last_successful_analysis_at: string | null;
  review_state: string;
  analysis_error: string | null;
  deleted_at: string | null;
}

export interface BranchListResponse {
  branches: BranchInfo[];
  total: number;
  selected_branch: string | null;
  default_branch: string;
  production_branch: string | null;
  security_review_branch: string | null;
}

export interface BranchSelectionResponse {
  selected_branch: string | null;
  security_review_branch: string | null;
  production_branch: string | null;
}

export interface BranchComparison {
  base_branch: string;
  head_branch: string;
  base_sha: string;
  head_sha: string;
  merge_base_sha: string | null;
  base_only_count: number;
  head_only_count: number;
  base_only_shas: string[];
  head_only_shas: string[];
  commits_truncated: boolean;
  files_changed: Array<{
    path: string;
    old_path: string | null;
    side: "both" | "head" | "base";
    status: string;
    additions: number;
    deletions: number;
  }>;
  files_changed_count: number;
  semantics: string;
}

export interface IngestionStageStatus {
  name: string;
  key?: string | null;
  status: string;
  detail?: string | null;
  operation?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  duration_ms?: number | null;
  processed?: number | null;
  total?: number | null;
  error?: string | null;
  metrics?: Record<string, unknown>;
}

export interface IngestionStatus {
  repository_id: string;
  job_id: string;
  job_type: string;
  status: string;
  overall_status?: string;
  progress: number;
  commit_sha: string | null;
  current_step: string | null;
  worker_status?: string | null;
  worker_ready?: boolean;
  worker_id?: string | null;
  queue_wait_ms?: number | null;
  retry_count?: number;
  max_retries?: number;
  next_retry_at?: string | null;
  languages_detected: Record<string, number>;
  files_indexed: number;
  symbols_indexed: number;
  relationships_indexed?: number;
  unsupported_languages: Record<string, number>;
  branches_discovered: number;
  branches_accessible: number;
  stages?: IngestionStageStatus[];
  llm_status?: Record<string, unknown>;
  metrics?: Record<string, unknown>;
  repository_overview?: {
    summary?: string;
    languages?: Record<string, number>;
    modules?: Array<{ name: string; file_count: number }>;
    entry_points?: string[];
    manifests?: string[];
    internal_dependencies?: Array<{ source: string | null; target: string | null; type: string }>;
    ai_enrichment_status?: string;
    llm_available?: boolean;
  } | null;
  errors: string[];
  warnings: string[];
  error_message: string | null;
  // Truthfulness fields
  has_symbols: boolean;
  has_accessible_branches: boolean;
  selected_branch_ready: boolean;
  indexing_status: "complete" | "partial" | "failed" | "pending";
  indexing_summary: string;
}

export interface GraphNode {
  id: string;
  label: string;
  type: GraphNodeType;
  file_path: string | null;
  language: string | null;
  change_count: number;
  last_modified: string | null;
}

export interface GraphEdge {
  source: string;
  target: string;
  relation_type: RelationType;
  certainty: EvidenceClass;
}

export interface CodeGraph {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface Finding {
  id: string;
  title: string;
  description: string;
  severity: string;
  confidence: string;
  file_path: string | null;
  line_range: number[];
  category: string | null;
  rule_id: string | null;
  scanner_source: string;
  is_blocking: boolean;
  evidence?: Array<{
    file_path: string;
    line_range: number[];
    source: string;
  }>;
}

export interface CheckResult {
  name: string;
  status: string;
  source: string;
  details: string | null;
}

export interface ReviewReport {
  id: string;
  pull_request_id: string;
  repository_id: string;
  commit_sha: string;
  base_sha: string;
  review_state: string;
  change_summary: string;
  functional_purpose: string | null;
  affected_components: Array<{
    file_path: string;
    status: string;
    language: string | null;
    symbols_changed: number;
  }>;
  potential_security_impacts: Array<{
    description: string;
    severity: string;
    confidence: string;
    evidence_ref: string[];
  }>;
  executive_summary: Record<string, unknown>;
  technical_evidence: Record<string, unknown>;
  findings: Finding[];
  uncertainty: string | null;
  analysis_coverage: Record<string, unknown>;
  recommended_action: string | null;
  required_checks: CheckResult[];
  llm_model: string | null;
  is_stale: boolean;
  created_at: string;
}

export interface PullRequest {
  id: string;
  pr_number: number;
  title: string;
  author: string | null;
  base_sha: string | null;
  head_sha: string | null;
  base_branch: string;
  head_branch: string;
  /** The list endpoint currently omits this nullable schema field. */
  body?: string | null;
  created_at: string;
  // enhanced fields
  state: string; // open | closed | merged
  merged_at: string | null;
  merge_commit_sha: string | null;
  additions: number;
  deletions: number;
  changed_files: number;
  review_state: string | null;       // PRISM analysis state
  github_review_state: string | null; // APPROVED | CHANGES_REQUESTED | PENDING
  github_configured: boolean;
}

export interface ExplanationPoint {
  area: string;
  change: string;
  why: string;
  files: string[];
}

export interface GlossaryTerm {
  term: string;
  meaning: string;
}

export interface CommitExplanationDetail {
  summary: string;
  breakdown: ExplanationPoint[];
  impact: string;
  review_note: string;
  old_behavior?: string;
  new_behavior?: string;
  how_it_works?: string;
  triggers?: string[];
  inputs?: string[];
  outputs?: string[];
  failure_behavior?: string;
  tests?: string[];
  affected_components?: string[];
  security_questions?: string[];
  uncertainty?: string;
  terms: GlossaryTerm[];
  evidence: string;
  used_llm: boolean;
}

export interface CommitItem {
  id: string;
  sha: string;
  short_sha: string;
  external_commit_url: string | null;
  message: string;
  message_headline: string;
  author_name: string;
  author_email: string | null;
  committed_at: string | null;
  stats_additions: number;
  stats_deletions: number;
  files_changed: string[];
  files_changed_count: number;
  parent_shas: string[];
  is_merge: boolean;
  linked_pr: {
    id: string;
    pr_number: number;
    title: string;
    state: string;
    review_state: string | null;
  } | null;
  extracted_pr_number: number | null;
  explanation: string | null;
  explanation_model: string | null;
  explanation_analyzer_version?: string | null;
  explanation_fallback_reason?: string | null;
  explanation_detail?: Partial<CommitExplanationDetail> | null;
  explanation_needs_refresh?: boolean;
  analysis_status: string | null;
  analysis_version: string | null;
  category: string;
  security_relevant: boolean;
}

export interface CommitFileChange {
  path: string;
  old_path: string | null;
  status: string;
  additions: number;
  deletions: number;
  old_content_hash: string | null;
  content_hash: string | null;
  hunks: unknown;
  patch: string;
  patch_truncated: boolean;
}

export interface CommitDetail extends CommitItem {
  branches: string[];
  changes: CommitFileChange[];
  explanation_generation: number | null;
  branch_context: {
    name: string;
    head_commit_sha: string | null;
    analyzed_commit_sha: string | null;
    analysis_current: boolean;
  } | null;
  security_review: {
    status: string;
    summary: string | null;
    changed_components: unknown;
    questions: unknown;
    controls: unknown;
    limitations: unknown;
  } | null;
}

export interface ExplanationVersion {
  id: string;
  generation: number;
  summary: string;
  detail: Partial<CommitExplanationDetail>;
  analyzer_version: string;
  model: string | null;
  fallback_reason?: string | null;
  branch_context: string | null;
  context_hash: string;
  evidence: Array<Record<string, unknown>>;
  uncertainty: string | null;
  is_current: boolean;
  supersedes_id: string | null;
  created_at: string | null;
}

export interface CommitSource {
  path: string;
  commit_sha: string;
  start: number;
  end: number;
  total_lines: number;
  lines: string[];
}

export interface CommitHistoryResponse {
  items: CommitItem[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
  branch: string | null;
  days: number | null;
  search: string | null;
}

export interface DigestArea {
  name: string;
  count: number;
  visible: boolean;
}

export interface DigestWatchItem {
  sha: string;
  text: string;
  reason: string;
}

export interface ActivityDigest {
  since: string | null;
  until: string | null;
  commit_count: number;
  author_count: number;
  authors: string[];
  additions: number;
  deletions: number;
  files_touched: number;
  what_happened: string;
  what_changed: string[];
  why_it_matters: string | null;
  behind_the_scenes: string | null;
  worth_checking: DigestWatchItem[];
  main_areas: string[];
  areas: DigestArea[];
  used_llm: boolean;
}

export interface ExplainStatus {
  total: number;
  explained: number;
  pending: number;
  running: boolean;
  job_status: string | null;
  job_progress: number | null;
}

// Commit is the basic type; CommitItem is the enriched version from /commits
export interface Commit {
  id: string;
  sha: string;
  message: string;
  author_name: string;
  committed_at: string | null;
  stats_additions: number;
  stats_deletions: number;
  files_changed: string[];
}

export interface HealthResponse {
  status: string;
  version: string;
  database: string;
  llm_provider: string;
  llm_model: string;
  llm_available: boolean;
}

export interface SettingsResponse {
  llm: {
    provider: string;
    model: string;
    base_url: string;
    is_available: boolean;
    model_info: Record<string, unknown>;
  };
  integrations: Array<{
    name: string;
    type: string;
    configured: boolean;
    status: string;
    details: Record<string, unknown>;
  }>;
  database_type: string;
}

// ── API Methods ────────────────────────────────────────────

export const api = {
  // Health
  health: () => apiFetch<HealthResponse>("/health"),

  // Repositories
  listRepos: () =>
    apiFetch<{ repositories: Repository[]; total: number }>("/api/repositories"),

  getRepo: (id: string) => apiFetch<Repository>(`/api/repositories/${id}`),

  connectRepo: (url: string, provider?: string, branch?: string) =>
    apiFetch<Repository>("/api/repositories", {
      method: "POST",
      body: JSON.stringify({ url, provider, branch }),
    }),

  deleteRepo: (id: string) =>
    apiFetch<{ deleted: boolean; repository_id: string; freed_bytes?: number; cancelled_jobs?: number }>(
      `/api/repositories/${id}`,
      { method: "DELETE" }
    ),

  getStorageSummary: () =>
    apiFetch<{
      repository_count: number;
      total_snapshots: number;
      total_mirror_bytes: number;
      total_workspace_bytes: number;
      total_bytes: number;
      repositories: Array<{
        repository_id: string;
        full_name: string;
        is_active: boolean;
        snapshot_count: number;
        active_jobs: number;
        mirror_bytes: number;
        workspace_bytes: number;
        total_bytes: number;
      }>;
    }>("/api/repositories/storage-summary"),

  clearAllRepos: (confirm = "CLEAR_ALL_REPOSITORIES") =>
    apiFetch<{
      cleared: boolean;
      deleted: number;
      freed_bytes: number;
      cancelled_jobs: number;
      verified_clean: boolean;
      message: string;
    }>("/api/repositories/clear", {
      method: "POST",
      body: JSON.stringify({ confirm }),
    }),

  deleteAllRepos: () =>
    apiFetch<{ deleted: number; message: string; freed_bytes?: number }>(
      "/api/repositories?confirm=CLEAR_ALL_REPOSITORIES",
      { method: "DELETE" }
    ),

  inspectRepo: (url: string) =>
    apiFetch<{
      url: string;
      provider: string;
      full_name: string;
      name: string;
      description: string | null;
      default_branch: string;
      branches: Array<{
        name: string;
        sha: string;
        is_default: boolean;
        protected: boolean;
      }>;
      stars: number | null;
      language: string | null;
      is_public: boolean;
      already_connected: boolean;
      connected_repo_id: string | null;
      fetch_error: string | null;
    }>(`/api/repositories/inspect?url=${encodeURIComponent(url)}`),

  getOverview: (id: string, branch?: string) =>
    apiFetch<RepositoryOverview>(
      `/api/repositories/${id}/overview${toQuery({ branch })}`,
    ),

  listBranches: (id: string, includeDeleted = false) =>
    apiFetch<BranchListResponse>(
      `/api/repositories/${id}/branches${toQuery({ include_deleted: includeDeleted })}`,
    ),

  selectBranch: (id: string, branch: string, purpose: "view" | "security_review" | "production" = "view") =>
    apiFetch<BranchSelectionResponse>(`/api/repositories/${id}/branches/select`, {
      method: "POST",
      body: JSON.stringify({ branch, purpose }),
    }),

  compareBranches: (id: string, base: string, head: string, commitLimit = 200) =>
    apiFetch<BranchComparison>(
      `/api/repositories/${id}/branches/compare${toQuery({ base, head, commit_limit: commitLimit })}`,
    ),

  syncRepo: (id: string) =>
    apiFetch<{ triggered: boolean; repository_id: string; head_sha: string | null; last_synced_at: string | null }>(
      `/api/repositories/${id}/sync`,
      { method: "POST" }
    ),

  getIngestionStatus: (id: string) =>
    apiFetch<IngestionStatus>(`/api/repositories/${id}/ingestion-status`),

  retryIngestion: (id: string) =>
    apiFetch<{ scheduled: boolean; job_id: string }>(
      `/api/repositories/${id}/ingestion/retry`,
      { method: "POST" }
    ),

  getCodeGraph: (id: string, limit?: number) =>
    apiFetch<CodeGraph>(`/api/repositories/${id}/graph${limit ? `?limit=${limit}` : ""}`),

  getCommits: (
    id: string,
    options: {
      branch?: string;
      search?: string;
      days?: number;
      page?: number;
      pageSize?: number;
    } = {},
  ) =>
    apiFetch<CommitHistoryResponse>(
      `/api/repositories/${id}/commits${toQuery({
        branch: options.branch,
        search: options.search,
        days: options.days,
        page: options.page ?? 1,
        page_size: options.pageSize ?? 25,
      })}`,
    ),

  getCommitDetail: (id: string, commitSha: string, branch?: string) =>
    apiFetch<CommitDetail>(
      `/api/repositories/${id}/commits/${encodeURIComponent(commitSha)}${toQuery({ branch })}`,
    ),

  getExplanationHistory: (id: string, commitSha: string, branch?: string) =>
    apiFetch<{ items: ExplanationVersion[]; branch: string | null }>(
      `/api/repositories/${id}/commits/${encodeURIComponent(commitSha)}/explanations${toQuery({ branch })}`,
    ),

  getCommitSource: (id: string, commitSha: string, filePath: string, start = 1, end = 400) =>
    apiFetch<CommitSource>(
      `/api/repositories/${id}/commits/${encodeURIComponent(commitSha)}/source${toQuery({
        file_path: filePath,
        start,
        end,
      })}`,
    ),

  // Reviews
  startReview: (repoId: string, data: {
    base_sha: string;
    head_sha: string;
    pr_number?: number;
    pr_title?: string;
    pr_author?: string;
    pr_body?: string;
    base_branch?: string;
    head_branch?: string;
  }) =>
    apiFetch<{ job_id: string; pr_id: string | null; status: string; message: string }>(
      `/api/repositories/${repoId}/reviews`,
      { method: "POST", body: JSON.stringify(data) }
    ),

  getReviewReport: (repoId: string, prId: string) =>
    apiFetch<ReviewReport>(`/api/repositories/${repoId}/reviews/${prId}`),

  getPullRequests: (repoId: string) =>
    apiFetch<{
      pull_requests: PullRequest[];
      total: number;
      github_configured: boolean;
      provider_configured: boolean;
      provider: string;
    }>(
      `/api/repositories/${repoId}/pull-requests`
    ),

  approvePR: (repoId: string, prId: string) =>
    apiFetch<{ success: boolean; message: string; html_url: string | null; pr_number: number }>(
      `/api/repositories/${repoId}/pull-requests/${prId}/approve`,
      { method: "POST" }
    ),

  mergePR: (repoId: string, prId: string, mergeMethod = "squash") =>
    apiFetch<{ success: boolean; message: string; merge_commit_sha: string | null; pr_number: number }>(
      `/api/repositories/${repoId}/pull-requests/${prId}/merge?merge_method=${mergeMethod}`,
      { method: "POST" }
    ),

  explainCommit: (repoId: string, commitSha: string, refresh = false, branch?: string) =>
    apiFetch<{
      sha: string;
      explanation: string;
      detail: CommitExplanationDetail;
      category: string;
      security_relevant: boolean;
      cached: boolean;
      model: string | null;
      generation: number;
      context_hash: string;
      analyzer_version: string;
      fallback_reason: string | null;
    }>(
      `/api/repositories/${repoId}/commits/${encodeURIComponent(commitSha)}/explain${toQuery({ refresh, branch })}`,
      { timeout: 330_000 },
    ),

  getActivityDigest: (repoId: string, refresh = false, branch?: string) =>
    apiFetch<ActivityDigest>(
      `/api/repositories/${repoId}/commits/digest${toQuery({ refresh, branch })}`,
    ),

  getExplainStatus: (repoId: string) =>
    apiFetch<ExplainStatus>(`/api/repositories/${repoId}/commits/explain-status`),

  explainPendingCommits: (repoId: string) =>
    apiFetch<{ scheduled: boolean; job_id: string; total: number; explained: number; pending: number }>(
      `/api/repositories/${repoId}/commits/explain`,
      { method: "POST" }
    ),

  // Settings
  getSettings: () => apiFetch<SettingsResponse>("/api/settings"),

  // MCP
  listMcpTools: () =>
    apiFetch<{ tools: Array<{ name: string; description: string }> }>("/api/mcp/tools"),

  // Architecture Graph
  getArchitectureGraph: (
    repoId: string,
    level: "module" | "file" | "symbol" = "module",
    limit = 200,
    scope: { branch?: string; commitSha?: string } = {},
  ) =>
    apiFetch<import("./graphTypes").ArchGraphData>(
      `/api/repositories/${repoId}/architecture-graph${toQuery({
        level,
        limit,
        branch: scope.branch,
        commit_sha: scope.commitSha,
      })}`,
    ),

  getCommitImpact: (
    repoId: string,
    commitSha: string,
    branch?: string,
    limit = 200,
  ) =>
    apiFetch<import("./graphTypes").CommitImpactGraph>(
      `/api/repositories/${repoId}/architecture-graph/impact${toQuery({
        commit_sha: commitSha,
        branch,
        limit,
      })}`,
    ),

  getNodeDetails: (
    repoId: string,
    nodeId: string,
    scope: { branch?: string; commitSha?: string } = {},
  ) =>
    apiFetch<import("./graphTypes").NodeDetails>(
      `/api/repositories/${repoId}/architecture-graph/node${toQuery({
        node_id: nodeId,
        branch: scope.branch,
        commit_sha: scope.commitSha,
      })}`,
    ),

  searchGraph: (
    repoId: string,
    query: string,
    limit = 20,
    scope: { branch?: string; commitSha?: string } = {},
  ) =>
    apiFetch<import("./graphTypes").SearchResponse>(
      `/api/repositories/${repoId}/architecture-graph/search${toQuery({
        q: query,
        limit,
        branch: scope.branch,
        commit_sha: scope.commitSha,
      })}`,
    ),

  tracePath: (
    repoId: string,
    source: string,
    target: string,
    maxDepth = 5,
    scope: { branch?: string; commitSha?: string } = {},
  ) =>
    apiFetch<import("./graphTypes").PathTraceResponse>(
      `/api/repositories/${repoId}/architecture-graph/path${toQuery({
        source,
        target,
        max_depth: maxDepth,
        branch: scope.branch,
        commit_sha: scope.commitSha,
      })}`,
    ),

  getUnusedComponents: (
    repoId: string,
    scope: { branch?: string; commitSha?: string } = {},
  ) =>
    apiFetch<import("./graphTypes").UnusedComponentsResponse>(
      `/api/repositories/${repoId}/architecture-graph/unused${toQuery({
        branch: scope.branch,
        commit_sha: scope.commitSha,
      })}`,
    ),
};

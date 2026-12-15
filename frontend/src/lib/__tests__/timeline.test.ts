import { describe, expect, it } from "vitest";
import type { BranchInfo, CommitItem, PullRequest } from "../api";
import { mergedPrsForCommitPage, timelineEmptyMessage } from "../timeline";

const commit: CommitItem = {
  id: "commit",
  sha: "abcdef1234567890abcdef1234567890abcdef12",
  short_sha: "abcdef123456",
  external_commit_url: null,
  message: "Merge pull request",
  message_headline: "Merge pull request",
  author_name: "Ada",
  author_email: null,
  committed_at: "2026-01-01T00:00:00Z",
  stats_additions: 1,
  stats_deletions: 0,
  files_changed: ["src/app.ts"],
  files_changed_count: 1,
  parent_shas: [],
  is_merge: true,
  linked_pr: null,
  extracted_pr_number: null,
  explanation: null,
  explanation_model: null,
  analysis_status: null,
  analysis_version: null,
  category: "feature",
  security_relevant: false,
};

const pr: PullRequest = {
  id: "pr-1",
  pr_number: 65,
  title: "Fix branch selection",
  author: "Ada",
  base_sha: null,
  head_sha: null,
  base_branch: "main",
  head_branch: "feature",
  body: undefined,
  created_at: "2025-12-31T00:00:00Z",
  state: "merged",
  merged_at: "2026-01-01T00:00:00Z",
  merge_commit_sha: "abcdef123456",
  additions: 1,
  deletions: 0,
  changed_files: 1,
  review_state: null,
  github_review_state: null,
  github_configured: false,
};

function branch(overrides: Partial<BranchInfo> = {}): BranchInfo {
  return {
    id: "main",
    name: "main",
    roles: ["selected"],
    is_default: true,
    is_accessible: true,
    is_deleted: false,
    head_commit_sha: commit.sha,
    analyzed_commit_sha: commit.sha,
    analysis_current: true,
    analysis_version: "v1",
    analysis_status: "completed",
    latest_commit: null,
    commit_count: 1,
    sync_status: "idle",
    last_synced_at: null,
    last_successful_analysis_at: null,
    review_state: "not_reviewed",
    analysis_error: null,
    deleted_at: null,
    ...overrides,
  };
}

describe("mergedPrsForCommitPage", () => {
  it("matches emitted short merge SHAs against full commits on the filtered page", () => {
    expect(mergedPrsForCommitPage([pr], [commit], "main")).toEqual([pr]);
    expect(mergedPrsForCommitPage([pr], [], "main")).toEqual([]);
    expect(mergedPrsForCommitPage([pr], [commit], "other")).toEqual([]);
  });

  it("does not duplicate PRs already linked to the commit", () => {
    expect(mergedPrsForCommitPage([pr], [{ ...commit, linked_pr: { id: pr.id, pr_number: pr.pr_number, title: pr.title, state: pr.state, review_state: null } }], "main")).toEqual([]);
    expect(mergedPrsForCommitPage([pr], [{ ...commit, extracted_pr_number: pr.pr_number }], "main")).toEqual([]);
  });
});

describe("timelineEmptyMessage", () => {
  it("distinguishes missing, inaccessible, and unanalyzed branches", () => {
    expect(timelineEmptyMessage({ repositoryLoading: false, repositoryError: null, branches: [], selectedBranch: null, query: "", days: 14 })).toContain("No branches");
    expect(timelineEmptyMessage({ repositoryLoading: false, repositoryError: null, branches: [branch({ is_accessible: false })], selectedBranch: null, query: "", days: 14 })).toContain("No accessible");
    expect(timelineEmptyMessage({ repositoryLoading: false, repositoryError: null, branches: [branch({ analyzed_commit_sha: null, analysis_current: false })], selectedBranch: "main", query: "", days: 14 })).toContain("no current analyzed snapshot");
  });

  it("distinguishes filtered emptiness from no recorded commits", () => {
    expect(timelineEmptyMessage({ repositoryLoading: false, repositoryError: null, branches: [branch()], selectedBranch: "main", query: "auth", days: 30 })).toContain("No commits or merged pull requests match");
    expect(timelineEmptyMessage({ repositoryLoading: false, repositoryError: null, branches: [branch()], selectedBranch: "main", query: "", days: null })).toContain("No commits have been recorded");
  });
});

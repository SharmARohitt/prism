import type { BranchInfo, CommitItem, PullRequest } from "./api";

function commitMatchesPr(commit: CommitItem, pr: PullRequest): boolean {
  if (!pr.merge_commit_sha) return false;
  const commitSha = commit.sha.toLowerCase();
  const mergeSha = pr.merge_commit_sha.toLowerCase();
  return mergeSha.length >= 7 && commitSha.startsWith(mergeSha);
}

/** Inject a PR only where its merge commit survives the backend's current filters. */
export function mergedPrsForCommitPage(
  pullRequests: PullRequest[],
  commits: CommitItem[],
  selectedBranch: string | null,
): PullRequest[] {
  if (!selectedBranch) return [];
  return pullRequests.filter((pr) => {
    if (pr.base_branch !== selectedBranch || !pr.merged_at) return false;
    const matchingCommit = commits.find((commit) => commitMatchesPr(commit, pr));
    if (!matchingCommit) return false;
    return !(
      matchingCommit.linked_pr?.id === pr.id ||
      matchingCommit.extracted_pr_number === pr.pr_number
    );
  });
}

export function timelineEmptyMessage({
  repositoryLoading,
  repositoryError,
  branches,
  selectedBranch,
  query,
  days,
}: {
  repositoryLoading: boolean;
  repositoryError: string | null;
  branches: BranchInfo[];
  selectedBranch: string | null;
  query: string;
  days: number | null;
}): string {
  if (repositoryLoading) return "Loading repository branches…";
  if (repositoryError) return repositoryError;
  if (!selectedBranch) {
    return branches.some((branch) => !branch.is_accessible && !branch.is_deleted)
      ? "No accessible branches are available. Sync the repository or restore access to a branch."
      : "No branches have been discovered yet. Sync the repository to fetch its remote refs.";
  }

  const branch = branches.find((item) => item.name === selectedBranch);
  if (!branch || !branch.is_accessible || branch.is_deleted) {
    return "This branch is inaccessible or has been deleted. Choose another accessible branch.";
  }
  if (branch.analysis_error) {
    return `No history is available because branch analysis failed: ${branch.analysis_error}`;
  }
  if (!branch.analyzed_commit_sha || !branch.analysis_current) {
    return "No commits match this view. This branch also has no current analyzed snapshot; sync or finish analysis to enable architecture and complete evidence.";
  }
  if (query || days != null) {
    return "No commits or merged pull requests match this branch and filter. Try a wider time range or a different search.";
  }
  return "No commits have been recorded for this branch yet.";
}

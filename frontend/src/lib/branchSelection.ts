import type { BranchInfo } from "./api";

export function isUsableBranch(branch: BranchInfo | null | undefined): branch is BranchInfo {
  // A branch is usable if it's not deleted. Pending branches are still usable - they just show analysis status
  return Boolean(branch && !branch.is_deleted);
}

export function isFullyAccessibleBranch(branch: BranchInfo | null | undefined): branch is BranchInfo {
  // Fully accessible means no errors and analysis is current
  return Boolean(branch && branch.is_accessible && !branch.is_deleted);
}

export function accessibleBranches(branches: BranchInfo[]): BranchInfo[] {
  // Return usable branches (includes pending ones for dashboard display)
  return branches.filter(isUsableBranch);
}

export function fullyAccessibleBranches(branches: BranchInfo[]): BranchInfo[] {
  // Return only fully accessible branches (excludes pending/error branches)
  return branches.filter(isFullyAccessibleBranch);
}

export function orderedBranches(branches: BranchInfo[], selectedBranch: string | null): BranchInfo[] {
  const rank = (branch: BranchInfo) =>
    branch.is_default ? 0 : branch.name === selectedBranch ? 1 : 2;
  return [...branches].sort((left, right) =>
    rank(left) - rank(right) || left.name.localeCompare(right.name),
  );
}

export function branchOptionLabel(branch: BranchInfo, selectedBranch: string | null): string {
  const labels = [branch.name];
  if (branch.name === selectedBranch) labels.push("current");
  if (branch.is_default) labels.push("default branch");
  if (!branch.is_accessible) labels.push("analysis pending");
  if (branch.is_deleted) labels.push("deleted");
  if (branch.roles.includes("production")) labels.push("production");
  if (!branch.analysis_current) labels.push("changes detected");
  return labels.join(" · ");
}

/**
 * Resolve every branch hint against the branches the backend can actually use.
 * A valid route value wins; invalid or empty values fall back to persisted state.
 */
export function normalizeSelectedBranch({
  branches,
  routeBranch,
  storedBranch,
  listedBranch,
  defaultBranch,
}: {
  branches: BranchInfo[];
  routeBranch?: string | null;
  storedBranch?: string | null;
  listedBranch?: string | null;
  defaultBranch?: string | null;
}): string | null {
  const usable = accessibleBranches(branches);
  for (const candidate of [routeBranch, storedBranch, listedBranch, defaultBranch]) {
    if (!candidate) continue;
    if (usable.some((branch) => branch.name === candidate)) return candidate;
  }
  return usable[0]?.name ?? null;
}

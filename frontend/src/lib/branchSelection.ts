import type { BranchInfo } from "./api";

export function isUsableBranch(branch: BranchInfo | null | undefined): branch is BranchInfo {
  return Boolean(branch && branch.is_accessible && !branch.is_deleted);
}

export function accessibleBranches(branches: BranchInfo[]): BranchInfo[] {
  return branches.filter(isUsableBranch);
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
  if (!isUsableBranch(branch)) labels.push("inaccessible");
  if (branch.roles.includes("production")) labels.push("production");
  if (!branch.analysis_current) labels.push("analysis pending");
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

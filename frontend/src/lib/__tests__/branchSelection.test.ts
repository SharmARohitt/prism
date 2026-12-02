import { describe, expect, it } from "vitest";
import type { BranchInfo } from "../api";
import {
  accessibleBranches,
  branchOptionLabel,
  normalizeSelectedBranch,
  orderedBranches,
} from "../branchSelection";

function branch(name: string, overrides: Partial<BranchInfo> = {}): BranchInfo {
  return {
    id: name,
    name,
    roles: [],
    is_default: false,
    is_accessible: true,
    is_deleted: false,
    head_commit_sha: `${name}-head`,
    analyzed_commit_sha: `${name}-analyzed`,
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

describe("normalizeSelectedBranch", () => {
  const branches = [
    branch("main", { is_default: true }),
    branch("feature"),
    branch("locked", { is_accessible: false }),
    branch("deleted", { is_deleted: true }),
  ];

  it("gives a valid route branch priority over persisted selection", () => {
    expect(normalizeSelectedBranch({
      branches,
      routeBranch: "feature",
      storedBranch: "main",
      listedBranch: "main",
      defaultBranch: "main",
    })).toBe("feature");
  });

  it("normalizes empty and unknown route values to a usable stored branch", () => {
    expect(normalizeSelectedBranch({
      branches,
      routeBranch: "missing",
      storedBranch: "feature",
      listedBranch: "main",
      defaultBranch: "main",
    })).toBe("feature");
    expect(normalizeSelectedBranch({
      branches,
      routeBranch: "",
      storedBranch: "locked",
      listedBranch: "main",
      defaultBranch: "main",
    })).toBe("main");
  });

  it("ignores deleted and inaccessible branches", () => {
    expect(accessibleBranches(branches).map((item) => item.name)).toEqual(["main", "feature"]);
    expect(normalizeSelectedBranch({
      branches,
      storedBranch: "deleted",
      defaultBranch: "locked",
    })).toBe("main");
  });

  it("finishes with null when no usable branches exist", () => {
    expect(normalizeSelectedBranch({
      branches: [branch("locked", { is_accessible: false })],
      routeBranch: "locked",
      storedBranch: "locked",
      defaultBranch: "locked",
    })).toBeNull();
    expect(normalizeSelectedBranch({ branches: [] })).toBeNull();
  });
});

describe("branch presentation", () => {
  it("puts the default branch first and the current branch second", () => {
    const branches = [
      branch("zeta"),
      branch("feature"),
      branch("main", { is_default: true, roles: ["default"] }),
      branch("alpha"),
    ];

    expect(orderedBranches(branches, "feature").map((item) => item.name)).toEqual([
      "main",
      "feature",
      "alpha",
      "zeta",
    ]);
  });

  it("labels the current and default branches without hiding other branches", () => {
    const current = branch("feature", { roles: ["selected"] });
    const defaultBranch = branch("master", { is_default: true, roles: ["default"] });
    const locked = branch("locked", { is_accessible: false });

    expect(branchOptionLabel(current, "feature")).toBe("feature · current");
    expect(branchOptionLabel(defaultBranch, "feature")).toBe("master · default branch");
    expect(branchOptionLabel(locked, "feature")).toBe("locked · inaccessible");
    expect(orderedBranches([current, defaultBranch, locked], "feature")).toHaveLength(3);
  });
});

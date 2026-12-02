import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, type BranchInfo, type BranchListResponse, type Repository } from "@/lib/api";
import { RepositoryProvider, useRepository } from "../RepositoryContext";

const navigation = vi.hoisted(() => ({
  searchParams: new URLSearchParams(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: navigation.replace }),
  usePathname: () => "/repos/repo/timeline",
  useSearchParams: () => navigation.searchParams,
}));

vi.mock("@/lib/api", () => ({
  api: {
    getRepo: vi.fn(),
    listBranches: vi.fn(),
    selectBranch: vi.fn(),
  },
}));

function repo(selectedBranch: string | null): Repository {
  return {
    id: "repo",
    url: "https://example.test/repo.git",
    provider: "github",
    full_name: "example/repo",
    default_branch: "main",
    selected_branch: selectedBranch,
    production_branch: null,
    security_review_branch: null,
    mirror_path: null,
    description: null,
    is_active: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

function branch(name: string): BranchInfo {
  return {
    id: name,
    name,
    roles: [],
    is_default: name === "main",
    is_accessible: true,
    is_deleted: false,
    head_commit_sha: `${name}-head`,
    analyzed_commit_sha: `${name}-head`,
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
  };
}

function branchList(selectedBranch: string | null, names: string[]): BranchListResponse {
  return {
    branches: names.map(branch),
    total: names.length,
    selected_branch: selectedBranch,
    default_branch: "main",
    production_branch: null,
    security_review_branch: null,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => { resolve = next; });
  return { promise, resolve };
}

function Consumer() {
  const { selectedBranch, loading, error, refresh } = useRepository();
  return (
    <div>
      <span data-testid="selection">{selectedBranch ?? "none"}</span>
      <span data-testid="loading">{String(loading)}</span>
      <span data-testid="error">{error ?? ""}</span>
      <button onClick={() => void refresh()}>Refresh</button>
    </div>
  );
}

describe("RepositoryProvider", () => {
  beforeEach(() => {
    navigation.searchParams = new URLSearchParams();
    navigation.replace.mockReset();
    vi.mocked(api.getRepo).mockReset();
    vi.mocked(api.listBranches).mockReset();
    vi.mocked(api.selectBranch).mockReset();
  });

  it("finishes loading with no selection when there are zero branches", async () => {
    vi.mocked(api.getRepo).mockResolvedValue(repo(null));
    vi.mocked(api.listBranches).mockResolvedValue(branchList(null, []));
    render(<RepositoryProvider repoId="repo"><Consumer /></RepositoryProvider>);

    await waitFor(() => expect(screen.getByTestId("loading").textContent).toBe("false"));
    expect(screen.getByTestId("selection").textContent).toBe("none");
    expect(api.selectBranch).not.toHaveBeenCalled();
  });

  it("does not let an older refresh overwrite a newer branch selection", async () => {
    const firstRepo = deferred<Repository>();
    const firstBranches = deferred<BranchListResponse>();
    vi.mocked(api.getRepo).mockReturnValueOnce(firstRepo.promise).mockResolvedValueOnce(repo("feature"));
    vi.mocked(api.listBranches).mockReturnValueOnce(firstBranches.promise).mockResolvedValueOnce(branchList("feature", ["feature"]));
    render(<RepositoryProvider repoId="repo"><Consumer /></RepositoryProvider>);

    await waitFor(() => expect(api.getRepo).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByText("Refresh"));
    await waitFor(() => expect(screen.getByTestId("selection").textContent).toBe("feature"));

    await act(async () => {
      firstRepo.resolve(repo("main"));
      firstBranches.resolve(branchList("main", ["main"]));
      await Promise.all([firstRepo.promise, firstBranches.promise]);
    });
    expect(screen.getByTestId("selection").textContent).toBe("feature");
  });

  it("rewrites an unknown route branch to the normalized global selection", async () => {
    navigation.searchParams = new URLSearchParams("branch=missing");
    vi.mocked(api.getRepo).mockResolvedValue(repo("main"));
    vi.mocked(api.listBranches).mockResolvedValue(branchList("main", ["main"]));
    render(<RepositoryProvider repoId="repo"><Consumer /></RepositoryProvider>);

    await waitFor(() => expect(screen.getByTestId("loading").textContent).toBe("false"));
    expect(screen.getByTestId("selection").textContent).toBe("main");
    expect(navigation.replace).toHaveBeenCalledWith("/repos/repo/timeline?branch=main", { scroll: false });
  });
});

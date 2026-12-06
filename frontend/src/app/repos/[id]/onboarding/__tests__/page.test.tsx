import "@testing-library/jest-dom/vitest";
import { cleanup, render } from "@testing-library/react";
import { screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type IngestionStatus, type Repository } from "@/lib/api";
import OnboardingPage from "../page";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "repo" }),
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock("@/lib/api", () => ({
  api: {
    getRepo: vi.fn(),
    getIngestionStatus: vi.fn(),
    retryIngestion: vi.fn(),
  },
}));

const repository: Repository = {
  id: "repo",
  url: "https://example.test/repo.git",
  provider: "github",
  full_name: "example/repo",
  default_branch: "main",
  selected_branch: "main",
  production_branch: null,
  security_review_branch: null,
  mirror_path: null,
  description: null,
  is_active: true,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const queuedStatus: IngestionStatus = {
  repository_id: "repo",
  job_id: "job",
  job_type: "initial_ingestion",
  status: "queued",
  progress: 0,
  commit_sha: null,
  current_step: null,
  languages_detected: {},
  files_indexed: 0,
  symbols_indexed: 0,
  unsupported_languages: {},
  branches_discovered: 0,
  branches_accessible: 0,
  errors: [],
  warnings: [],
  error_message: null,
  has_symbols: false,
  has_accessible_branches: false,
  selected_branch_ready: false,
  indexing_status: "pending",
  indexing_summary: "Waiting for a worker to analyze the selected branch.",
};

describe("OnboardingPage", () => {
  beforeEach(() => {
    vi.mocked(api.getRepo).mockReset().mockResolvedValue(repository);
    vi.mocked(api.getIngestionStatus).mockReset().mockResolvedValue(queuedStatus);
    vi.mocked(api.retryIngestion).mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  it("labels queued work as queued instead of working or complete", async () => {
    render(<OnboardingPage />);

    expect(await screen.findByText("Waiting to start")).toBeInTheDocument();
    expect(screen.getAllByText("queued")).toHaveLength(2);
    expect(screen.queryByText("working")).not.toBeInTheDocument();
    expect(screen.queryByText("complete")).not.toBeInTheDocument();
  });

  it("does not mark discovered branches as ready before selected-branch analysis", async () => {
    vi.mocked(api.getIngestionStatus).mockResolvedValue({
      ...queuedStatus,
      branches_discovered: 4,
      branches_accessible: 4,
      has_accessible_branches: true,
      indexing_status: "complete",
    });

    render(<OnboardingPage />);

    expect(await screen.findByText("Waiting to start")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /view dashboard/i })).not.toBeInTheDocument();
    expect(screen.queryByText("100%")).not.toBeInTheDocument();
  });
});

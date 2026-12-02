import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api, type ActivityDigest as DigestData } from "@/lib/api";
import { ActivityDigest } from "../ActivityDigest";

vi.mock("@/lib/api", () => ({
  api: {
    getActivityDigest: vi.fn(),
  },
}));

const digest: DigestData = {
  since: "2026-07-02T12:00:00Z",
  until: "2026-09-13T12:00:00Z",
  commit_count: 2,
  author_count: 1,
  authors: ["Digest Author"],
  additions: 6,
  deletions: 2,
  files_touched: 2,
  what_happened: "The latest 2 recorded changes were made from Jul 2, 2026 to Sep 13, 2026 by one person.",
  what_changed: [
    "Updated the background work that processes repository jobs.",
    "Updated the settings people see on screen.",
  ],
  why_it_matters: null,
  behind_the_scenes: null,
  worth_checking: [],
  main_areas: ["the work the application does on its own"],
  areas: [],
  used_llm: false,
};

describe("ActivityDigest", () => {
  beforeEach(() => {
    vi.mocked(api.getActivityDigest).mockReset();
    vi.mocked(api.getActivityDigest).mockResolvedValue(digest);
  });

  it("shows the real recorded date range instead of a 14-day fallback", async () => {
    render(<ActivityDigest repoId="repo" branch="main" />);

    await waitFor(() => expect(screen.getByText(
      "Latest 2 recorded changes · 1 author · Jul 2, 2026 – Sep 13, 2026",
    )).toBeTruthy());
    expect(api.getActivityDigest).toHaveBeenCalledWith("repo", false, "main");
    expect(document.body.textContent).toContain(digest.what_changed[0]);
    expect(document.body.textContent).not.toContain("14 days");
    expect(document.body.textContent).not.toContain("No change landed");
  });
});

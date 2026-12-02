import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { SearchResponse } from "@/lib/graphTypes";
import { GraphSearch } from "../GraphSearch";

vi.mock("@/lib/api", () => ({
  api: { searchGraph: vi.fn() },
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => { resolve = next; });
  return { promise, resolve };
}

const searchResponse: SearchResponse = {
  results: [{
    node_id: "file:src/old.ts",
    label: "Old result",
    type: "file",
    file_path: "src/old.ts",
    module: "src",
    language: "TypeScript",
  }],
  total: 1,
  snapshot: null,
  branch: null,
  requested_commit_sha: null,
};

describe("GraphSearch", () => {
  beforeEach(() => {
    vi.mocked(api.searchGraph).mockReset();
  });

  it("invalidates an in-flight search when the query is cleared or shortened", async () => {
    const pending = deferred<SearchResponse>();
    vi.mocked(api.searchGraph).mockReturnValueOnce(pending.promise);
    render(<GraphSearch repoId="repo" branch="main" commitSha="abc123" onSelect={vi.fn()} />);

    fireEvent.change(screen.getByLabelText("Search graph nodes"), { target: { value: "old" } });
    await waitFor(() => expect(api.searchGraph).toHaveBeenCalledTimes(1));
    fireEvent.change(screen.getByLabelText("Search graph nodes"), { target: { value: "x" } });
    await act(async () => {
      pending.resolve(searchResponse);
      await pending.promise;
    });

    expect(screen.queryByText("Old result")).toBeNull();
    expect(screen.queryByText("Searching this snapshot…")).toBeNull();
  });

  it("shows search failures instead of a false no-results message", async () => {
    vi.mocked(api.searchGraph).mockRejectedValueOnce(new Error("Snapshot unavailable"));
    render(<GraphSearch repoId="repo" branch="main" commitSha="abc123" onSelect={vi.fn()} />);

    fireEvent.change(screen.getByLabelText("Search graph nodes"), { target: { value: "auth" } });
    expect(await screen.findByText("Search is unavailable: Snapshot unavailable")).toBeDefined();
    expect(screen.queryByText(/No nodes found/)).toBeNull();
  });
});

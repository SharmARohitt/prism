import { describe, expect, it } from "vitest";
import {
  buildCommitSourceHref,
  canOpenSourcePath,
  firstChangedLineRange,
  normalizeSourceRange,
} from "../sourceLinks";

describe("source links", () => {
  it("rejects directories, modules, absolute paths, and traversal", () => {
    expect(canOpenSourcePath("src/")).toBe(false);
    expect(canOpenSourcePath("src", "module")).toBe(false);
    expect(canOpenSourcePath("/etc/passwd")).toBe(false);
    expect(canOpenSourcePath("../secret.ts")).toBe(false);
    expect(canOpenSourcePath("Dockerfile")).toBe(true);
    expect(canOpenSourcePath("src/app.ts")).toBe(true);
  });

  it("normalizes and bounds requested line ranges", () => {
    expect(normalizeSourceRange("12", "4")).toEqual({ start: 12, end: 12 });
    expect(normalizeSourceRange(10, 2000)).toEqual({ start: 10, end: 509 });
    expect(normalizeSourceRange(undefined, undefined, { start: 20, end: 30 })).toEqual({ start: 20, end: 30 });
  });

  it("uses persisted hunk metadata before patch text", () => {
    expect(firstChangedLineRange({
      status: "modified",
      hunks: [{ new_start: 42, new_lines: 3 }],
      patch: "@@ -4 +90 @@\n-old\n+new",
    })).toEqual({ start: 42, end: 44 });
    expect(firstChangedLineRange({
      status: "added",
      hunks: [],
      patch: "@@ -0,0 +7,2 @@\n+a\n+b",
    })).toEqual({ start: 7, end: 8 });
    expect(firstChangedLineRange({ status: "deleted", hunks: [], patch: "" })).toBeNull();
  });

  it("builds encoded commit deep links with branch and range", () => {
    const href = buildCommitSourceHref({
      repoId: "repo id",
      commitSha: "abc123",
      filePath: "src/my file.ts",
      branch: "feature/auth",
      start: 12,
      end: 18,
    });
    expect(href).toBe("/repos/repo%20id/commits/abc123?file=src%2Fmy+file.ts&branch=feature%2Fauth&start=12&end=18");
    expect(buildCommitSourceHref({
      repoId: "repo",
      commitSha: "abc123",
      filePath: "src/",
      branch: "main",
    })).toBeNull();
  });
});

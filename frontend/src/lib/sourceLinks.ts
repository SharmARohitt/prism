import type { CommitFileChange } from "./api";

const MAX_SOURCE_LINES = 500;

/** Modules and directory-like paths are not files and cannot be opened as source. */
export function canOpenSourcePath(
  filePath: string | null | undefined,
  nodeType?: string | null,
): filePath is string {
  if (!filePath || nodeType === "module" || nodeType === "repository") return false;
  const path = filePath.trim();
  if (!path || path === "." || path.endsWith("/") || path.endsWith("\\")) return false;
  if (path.startsWith("/") || path.startsWith("\\") || /^[A-Za-z]:/.test(path)) return false;
  if (path.includes("\0")) return false;
  return !path.split(/[\\/]/).includes("..");
}

export interface SourceRange {
  start: number;
  end: number;
}

function positiveInteger(value: unknown): number | null {
  const number = typeof value === "number" ? value : Number(value);
  return Number.isInteger(number) && number > 0 ? number : null;
}

/** Keep requested ranges intact, but never ask the backend for more than 500 lines. */
export function normalizeSourceRange(
  start?: unknown,
  end?: unknown,
  fallback?: SourceRange | null,
): SourceRange {
  const first = positiveInteger(start) ?? fallback?.start ?? 1;
  const last = positiveInteger(end) ?? fallback?.end ?? first + 399;
  return { start: first, end: Math.max(first, Math.min(last, first + MAX_SOURCE_LINES - 1)) };
}

/** Prefer persisted hunk metadata, with the patch header as a compatibility fallback. */
export function firstChangedLineRange(
  change: Pick<CommitFileChange, "hunks" | "patch" | "status">,
): SourceRange | null {
  if (change.status === "deleted") return null;
  const hunks = Array.isArray(change.hunks) ? change.hunks : [];
  for (const hunk of hunks) {
    if (!hunk || typeof hunk !== "object") continue;
    const record = hunk as Record<string, unknown>;
    const start = positiveInteger(record.new_start);
    const count = positiveInteger(record.new_lines);
    if (start && count) return normalizeSourceRange(start, start + count - 1);
  }

  const match = change.patch?.match(/^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@/m);
  const start = positiveInteger(match?.[1]);
  const count = positiveInteger(match?.[2] ?? 1);
  if (start && count) return normalizeSourceRange(start, start + count - 1);
  return null;
}

export function buildCommitSourceHref({
  repoId,
  commitSha,
  filePath,
  branch,
  start,
  end,
  nodeType,
}: {
  repoId: string;
  commitSha: string;
  filePath: string | null | undefined;
  branch?: string | null;
  start?: number | null;
  end?: number | null;
  nodeType?: string | null;
}): string | null {
  if (!canOpenSourcePath(filePath, nodeType)) return null;
  const params = new URLSearchParams({ file: filePath });
  if (branch) params.set("branch", branch);
  if (start != null && end != null) {
    const range = normalizeSourceRange(start, end);
    params.set("start", String(range.start));
    params.set("end", String(range.end));
  }
  return `/repos/${encodeURIComponent(repoId)}/commits/${encodeURIComponent(commitSha)}?${params.toString()}`;
}

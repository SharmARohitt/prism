"use client";

import { Copy, ExternalLink } from "lucide-react";
import { shortSha } from "@/lib/utils";

interface CommitIdentityProps {
  message: string;
  authorName: string | null | undefined;
  sha: string;
  externalUrl?: string | null;
  compact?: boolean;
  showSha?: boolean;
  showAuthor?: boolean;
  showMessage?: boolean;
  copied?: boolean;
  onCopySha?: () => void;
}

export function CommitIdentity({
  message,
  authorName,
  sha,
  externalUrl,
  compact = false,
  showSha = false,
  showAuthor = true,
  showMessage = true,
  copied = false,
  onCopySha,
}: CommitIdentityProps) {
  const author = authorName?.trim() || "Unknown author";
  return (
    <div className="min-w-0">
      {showAuthor && (
        <p className="text-[10px] font-medium text-slate-500">
          Committed by {author}
        </p>
      )}
      {showMessage && (
        <p
          className={compact
            ? "mt-1 line-clamp-2 text-[15px] font-medium leading-relaxed text-slate-100"
            : "mt-1 whitespace-pre-wrap text-[18px] font-semibold leading-relaxed text-slate-100"}
        >
          {message || "Commit message unavailable"}
        </p>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {showSha && (
          <div className="flex min-w-0 items-center gap-1.5 rounded-md border border-white/[0.07] bg-black/20 px-2 py-1">
            <span className="text-[9px] font-semibold uppercase tracking-[0.12em] text-slate-600">
              {compact ? "Short SHA" : "Full SHA"}
            </span>
            <span className="break-all font-mono text-[10px] text-slate-400">
              {compact ? shortSha(sha) : sha}
            </span>
            {!compact && onCopySha && (
              <button
                type="button"
                onClick={onCopySha}
                className="ml-1 inline-flex items-center text-slate-500 hover:text-prism-mint"
                aria-label="Copy full commit SHA"
              >
                {copied ? "Copied" : <Copy className="h-3 w-3" />}
              </button>
            )}
          </div>
        )}
        {externalUrl && (
          <a
            href={externalUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-[11px] text-sky-300 hover:text-sky-200"
          >
            View Original Commit <ExternalLink className="h-3 w-3" />
          </a>
        )}
      </div>
    </div>
  );
}

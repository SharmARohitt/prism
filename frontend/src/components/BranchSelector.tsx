"use client";

import Link from "next/link";
import { GitBranch, GitFork, Loader2 } from "lucide-react";
import { useRepository } from "./RepositoryContext";
import { accessibleBranches, branchOptionLabel, orderedBranches } from "@/lib/branchSelection";
import { cn } from "@/lib/utils";

export function BranchSelector({ className }: { className?: string }) {
  const { repoId, branches, selectedBranch, loading, selecting, selectBranch } = useRepository();
  const usable = accessibleBranches(branches);
  const visible = orderedBranches(branches, selectedBranch);

  return (
    <div className={cn("flex min-w-0 items-center gap-2", className)}>
      <div className="relative min-w-0 flex-1">
        <GitBranch
          className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-prism-mint"
          aria-hidden
        />
        {selecting && (
          <Loader2
            className="pointer-events-none absolute right-8 top-1/2 h-3.5 w-3.5 -translate-y-1/2 animate-spin text-prism-mint"
            aria-hidden
          />
        )}
        <select
          value={selectedBranch ?? ""}
          disabled={selecting || usable.length === 0}
          onChange={(event) => void selectBranch(event.target.value).catch(() => undefined)}
          aria-label="Selected branch"
          className="h-9 w-full min-w-0 appearance-none rounded-full border border-prism-mint/20 bg-prism-mint/[0.055] pl-9 pr-16 text-xs font-medium text-slate-200 outline-none transition-colors hover:border-prism-mint/35 focus:border-prism-mint/60 disabled:opacity-50"
        >
          {usable.length === 0 ? (
            <option value="">{loading ? "Loading branches…" : "No accessible branches"}</option>
          ) : (
            visible.map((branch) => (
              <option
                key={branch.id}
                value={branch.name}
                disabled={!branch.is_accessible || branch.is_deleted}
                className="bg-[#0b1118]"
              >
                {branchOptionLabel(branch, selectedBranch)}
              </option>
            ))
          )}
        </select>
      </div>
      <Link
        href={`/repos/${repoId}/branches${selectedBranch ? `?branch=${encodeURIComponent(selectedBranch)}` : ""}`}
        className="grid h-9 w-9 shrink-0 place-items-center rounded-full border border-white/[0.08] bg-white/[0.025] text-slate-400 transition-colors hover:border-prism-mint/30 hover:text-prism-mint"
        title="Explore and compare branches"
        aria-label="Explore and compare branches"
      >
        <GitFork className="h-3.5 w-3.5" />
      </Link>
    </div>
  );
}

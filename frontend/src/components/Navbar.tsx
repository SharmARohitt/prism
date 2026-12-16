"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import {
  Clock3,
  GitFork,
  LayoutDashboard,
  Network,
  Settings2,
  Waypoints,
} from "lucide-react";
import { BranchSelector } from "./BranchSelector";
import { CommitSenseBrand } from "./CommitSenseBrand";
import { useRepository } from "./RepositoryContext";

export function Navbar() {
  const pathname = usePathname();
  const router = useRouter();
  const repoMatch = pathname.match(/^\/repos\/([^/]+)/);
  const repoId = repoMatch?.[1];
  const { error, selectedBranch } = useRepository();
  const branchQuery = selectedBranch ? `?branch=${encodeURIComponent(selectedBranch)}` : "";
  const [username, setUsername] = useState<string | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetch("/auth", { cache: "no-store", credentials: "same-origin" })
      .then(async (response) => {
        if (!response.ok) throw new Error("Could not load the signed-in profile.");
        const session = await response.json() as { username: string };
        if (active) setUsername(session.username);
      })
      .catch(() => {
        if (active) setAuthError("Profile unavailable");
      });
    return () => {
      active = false;
    };
  }, []);

  const signOut = async () => {
    setAuthError(null);
    try {
      const response = await fetch("/auth", {
        method: "DELETE",
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("Sign-out failed.");
      router.replace("/login");
      router.refresh();
    } catch {
      setAuthError("Sign-out failed");
    }
  };

  return (
    <nav className="sticky top-0 z-50 border-b border-[var(--border-soft)] bg-white">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-2 md:min-h-16 md:flex-nowrap md:py-0">
        <Link href="/" aria-label="CommitSense home" className="flex shrink-0 items-center rounded-md focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[var(--brand-primary)]">
          <CommitSenseBrand size="medium" />
        </Link>

        {repoId && (
          <>
            <div className="order-3 w-full min-w-0 md:order-none md:w-[210px]">
              <BranchSelector />
              {error && <p className="mt-1 truncate px-3 text-[10px] text-prism-danger">{error}</p>}
            </div>
            <div className="no-scrollbar order-4 flex w-full items-center gap-1 overflow-x-auto border-t border-[var(--border-soft)] pt-1 md:order-none md:w-auto md:border-0 md:pt-0">
              <NavPill
                href={`/repos/${repoId}${branchQuery}`}
                label="Dashboard"
                icon={<LayoutDashboard className="h-3.5 w-3.5" />}
                active={pathname === `/repos/${repoId}`}
              />
              <NavPill
                href={`/repos/${repoId}/timeline${branchQuery}`}
                label="Timeline"
                icon={<Clock3 className="h-3.5 w-3.5" />}
                active={pathname.includes("/timeline") || pathname.includes("/commits/")}
              />
              <NavPill
                href={`/repos/${repoId}/branches${branchQuery}`}
                label="Branches"
                icon={<GitFork className="h-3.5 w-3.5" />}
                active={pathname.includes("/branches")}
              />
              <NavPill
                href={`/repos/${repoId}/architecture${branchQuery}`}
                label="Architecture"
                icon={<Network className="h-3.5 w-3.5" />}
                active={pathname.includes("/architecture")}
              />
              <NavPill
                href={`/repos/${repoId}/settings${branchQuery}`}
                label="Settings"
                icon={<Settings2 className="h-3.5 w-3.5" />}
                active={pathname.includes("/settings")}
              />
            </div>
          </>
        )}

        <div className="ml-auto flex shrink-0 items-center gap-2">
          <div className="flex items-center gap-2 rounded-md border border-[var(--border-soft)] bg-white px-2.5 py-1.5">
            <span className="grid h-6 w-6 place-items-center rounded-full bg-red-50 text-[10px] font-bold uppercase text-red-700">
              {username?.slice(0, 1) ?? "?"}
            </span>
            <span className="max-w-28 truncate text-[11px] font-medium text-[var(--text-primary)]" title={username ?? undefined}>
              {username ?? authError ?? "Account"}
            </span>
            <button
              type="button"
              onClick={() => void signOut()}
              className="text-[10px] font-semibold text-[var(--text-muted)] hover:text-red-700"
            >
              Sign out
            </button>
          </div>
          <Link
            href="/"
            className="group flex shrink-0 items-center gap-2 rounded-md border border-[var(--border-soft)] bg-white px-3 py-2 text-[11px] font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--brand-primary)] hover:bg-[var(--brand-soft)] hover:text-[var(--brand-dark)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--brand-primary)]"
          >
            <Waypoints className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">All repositories</span>
            <span className="sm:hidden">Repos</span>
          </Link>
        </div>
      </div>
      {authError && <p className="px-4 pb-1 text-right text-[10px] text-prism-danger">{authError}</p>}
    </nav>
  );
}

function NavPill({
  href,
  label,
  icon,
  active,
}: {
  href: string;
  label: string;
  icon: React.ReactNode;
  active: boolean;
}) {
  return (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      className={`relative flex items-center gap-1.5 whitespace-nowrap border-b-2 px-2.5 py-3 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--brand-primary)] ${
        active
          ? "border-[var(--brand-primary)] text-[var(--brand-dark)]"
          : "border-transparent text-[var(--text-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--text-primary)]"
      }`}
    >
      <span className={active ? "text-[var(--brand-primary)]" : "text-[var(--text-muted)]"}>{icon}</span>
      {label}
    </Link>
  );
}

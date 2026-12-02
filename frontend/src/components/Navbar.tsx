"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Clock3, GitFork, LayoutDashboard, Network, Settings2, ShieldCheck, Waypoints } from "lucide-react";
import { BranchSelector } from "./BranchSelector";
import { useRepository } from "./RepositoryContext";

export function Navbar() {
  const pathname = usePathname();

  const repoMatch = pathname.match(/^\/repos\/([^/]+)/);
  const repoId = repoMatch?.[1];
  const { error, selectedBranch } = useRepository();
  const branchQuery = selectedBranch ? `?branch=${encodeURIComponent(selectedBranch)}` : "";

  return (
    <nav
      className="sticky top-0 z-50"
      style={{
        borderBottom: "1px solid rgba(126,164,177,0.14)",
        background:
          "linear-gradient(180deg, rgba(7,10,14,0.88), rgba(6,9,12,0.72))",
        backdropFilter: "blur(20px) saturate(1.6)",
        WebkitBackdropFilter: "blur(20px) saturate(1.6)",
      }}
    >
      {/* Animated accent line at the very top */}
      <div
        aria-hidden
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          right: 0,
          height: 1,
          background:
            "linear-gradient(90deg, transparent 0%, rgba(94,234,212,0.55) 32%, rgba(56,189,248,0.5) 62%, transparent 100%)",
          backgroundSize: "220% 100%",
          animation: "prism-sheen 9s linear infinite",
        }}
      />

      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-2 md:h-14 md:flex-nowrap md:py-0">
        {/* Brand */}
        <Link href="/" className="group flex shrink-0 items-center gap-2.5">
          <span
            className="relative grid h-8 w-8 place-items-center rounded-[10px] border border-prism-mint/25 bg-prism-mint/[0.07] transition-all duration-300 group-hover:border-prism-mint/50 group-hover:bg-prism-mint/[0.12]"
            style={{ boxShadow: "inset 0 1px 0 rgba(255,255,255,0.08), 0 0 20px -8px rgba(94,234,212,0.65)" }}
          >
            <ShieldCheck
              className="h-[18px] w-[18px] transition-transform duration-300 group-hover:scale-110"
              style={{ color: "#5eead4", filter: "drop-shadow(0 0 6px rgba(94,234,212,0.55))" }}
            />
          </span>
          <span className="flex flex-col leading-none">
            <span
              className="text-[13px] font-bold text-slate-100"
              style={{ letterSpacing: "0.2em" }}
            >
              PRISM
            </span>
            <span
              className="mt-0.5 text-[8px] text-slate-500"
              style={{ letterSpacing: "0.24em", fontFamily: "var(--font-mono)" }}
            >
              REPO INTELLIGENCE
            </span>
          </span>
        </Link>

        {repoId && (
          <>
            <div className="order-3 w-full min-w-0 px-1 md:order-none md:w-[210px] md:px-0">
              <BranchSelector />
              {error && <p className="mt-1 truncate px-3 text-[10px] text-prism-danger">{error}</p>}
            </div>
            <div className="no-scrollbar order-4 flex w-full items-center justify-center gap-0.5 overflow-x-auto rounded-full border border-white/[0.07] bg-white/[0.025] p-1 shadow-[inset_0_1px_0_rgba(255,255,255,0.04)] md:order-none md:w-auto">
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

        {/* Right side */}
        <Link
          href="/"
          className="group flex shrink-0 items-center gap-2 rounded-full border border-white/[0.07] bg-white/[0.02] px-3 py-1.5 text-[11px] text-slate-400 transition-all duration-200 hover:border-prism-mint/30 hover:bg-prism-mint/[0.06] hover:text-prism-mint"
          style={{ fontFamily: "var(--font-mono)", letterSpacing: "0.06em" }}
        >
          <Waypoints className="h-3.5 w-3.5 transition-transform duration-300 group-hover:-rotate-12" />
          <span className="hidden sm:inline">All repositories</span>
          <span className="sm:hidden">Repos</span>
        </Link>
      </div>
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
      className="relative flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-1.5 text-xs font-medium transition-all duration-200"
      style={
        active
          ? {
              color: "#eafffb",
              background:
                "linear-gradient(118deg, rgba(94,234,212,0.2), rgba(56,189,248,0.14))",
              border: "1px solid rgba(94,234,212,0.32)",
              boxShadow:
                "0 8px 20px -14px rgba(94,234,212,0.9), inset 0 1px 0 rgba(255,255,255,0.06)",
            }
          : {
              color: "#7c8f98",
              border: "1px solid transparent",
            }
      }
    >
      <span style={{ color: active ? "#5eead4" : "#64748b" }}>{icon}</span>
      {label}
    </Link>
  );
}

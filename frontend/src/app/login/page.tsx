"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { Eye, EyeOff, LoaderCircle, ShieldCheck } from "lucide-react";
import { CommitSenseBrand } from "@/components/CommitSenseBrand";

export default function LoginPage() {
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const response = await fetch("/auth", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ username, password }),
      });
      const result = await response.json().catch(() => null) as { detail?: unknown } | null;
      if (!response.ok) {
        setError(
          typeof result?.detail === "string"
            ? result.detail
            : "Sign-in failed. Check the server configuration and try again.",
        );
        return;
      }

      const requestedPath = new URLSearchParams(window.location.search).get("next");
      const nextPath = requestedPath?.startsWith("/") && !requestedPath.startsWith("//")
        ? requestedPath
        : "/";
      router.replace(nextPath);
      router.refresh();
    } catch {
      setError("Could not reach the sign-in service. Check that the application is running.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main
      className="flex min-h-[100svh] items-center justify-center overflow-y-auto px-5 py-6 sm:px-8 sm:py-8"
      style={{ background: "#fbf9f7" }}
    >
      <section className="relative w-full max-w-[440px] overflow-hidden rounded-[14px] border border-[var(--border-soft)] bg-[var(--surface-card)] px-6 py-7 shadow-[0_18px_50px_rgba(41,44,49,.10)] sm:px-9 sm:py-9">
        <div
          aria-hidden="true"
          className="absolute inset-x-0 top-0 h-[3px]"
          style={{
            background: "linear-gradient(90deg, var(--brand-primary), #ff7a7a)",
          }}
        />

        <header>
          <CommitSenseBrand size="medium" />

          <div className="mt-7">
            <div className="mb-4 inline-flex items-center gap-1.5 rounded-[6px] border border-[var(--border-soft)] bg-[var(--surface-muted)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-secondary)]">
              <ShieldCheck className="h-3.5 w-3.5 text-[var(--brand-primary)]" strokeWidth={1.8} />
              Secure workspace
            </div>
            <h1 className="text-[30px] font-semibold leading-tight tracking-[-0.035em] text-[var(--text-primary)] sm:text-[34px]">
              Welcome back
            </h1>
            <p className="mt-2 text-sm leading-6 text-[var(--text-secondary)]">
              Sign in to continue to your workspace.
            </p>
          </div>
        </header>

        <form className="mt-7 space-y-5" onSubmit={submit}>
          <div>
            <label htmlFor="username" className="mb-2 block text-sm font-medium text-[var(--text-primary)]">
              Username
            </label>
            <input
              id="username"
              name="username"
              autoComplete="username"
              maxLength={64}
              required
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              className="h-12 w-full rounded-[9px] border border-[var(--border-strong)] bg-white px-3.5 text-[15px] text-[var(--text-primary)] outline-none transition placeholder:text-[var(--text-secondary)] hover:border-[var(--text-secondary)] focus:border-[var(--brand-primary)] focus:ring-4 focus:ring-[var(--brand-light)]"
              placeholder="Your display name"
            />
            <p className="mt-1.5 text-xs leading-5 text-[var(--text-secondary)]">
              Used as your profile label.
            </p>
          </div>

          <div>
            <label htmlFor="password" className="mb-2 block text-sm font-medium text-[var(--text-primary)]">
              Admin password
            </label>
            <div className="relative">
              <input
                id="password"
                name="password"
                type={showPassword ? "text" : "password"}
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                className="h-12 w-full rounded-[9px] border border-[var(--border-strong)] bg-white px-3.5 pr-12 text-[15px] text-[var(--text-primary)] outline-none transition placeholder:text-[var(--text-secondary)] hover:border-[var(--text-secondary)] focus:border-[var(--brand-primary)] focus:ring-4 focus:ring-[var(--brand-light)]"
                placeholder="Enter the shared password"
              />
              <button
                type="button"
                onClick={() => setShowPassword((visible) => !visible)}
                aria-label={showPassword ? "Hide password" : "Show password"}
                aria-pressed={showPassword}
                className="absolute right-1.5 top-1.5 flex h-9 w-9 items-center justify-center rounded-[7px] text-[var(--text-secondary)] transition hover:bg-[var(--surface-muted)] hover:text-[var(--text-primary)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--brand-primary)]"
              >
                {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            <p className="mt-1.5 text-xs leading-5 text-[var(--text-secondary)]">
              The shared admin password controls access.
            </p>
          </div>

          {error && (
            <p
              role="alert"
              className="rounded-[9px] border border-[var(--brand-light)] bg-[var(--brand-soft)] px-3.5 py-3 text-sm leading-5 text-[var(--brand-dark)]"
            >
              {error}
            </p>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="flex h-12 w-full items-center justify-center gap-2 rounded-[9px] bg-[var(--brand-deep)] px-4 text-sm font-semibold text-white shadow-[0_8px_18px_rgba(212,0,0,.16)] transition hover:bg-[var(--brand-dark)] hover:shadow-[0_10px_22px_rgba(212,0,0,.22)] focus-visible:outline-2 focus-visible:outline-offset-3 focus-visible:outline-[var(--brand-primary)] active:translate-y-px disabled:cursor-wait disabled:opacity-70"
          >
            {submitting && <LoaderCircle className="h-4 w-4 animate-spin" />}
            {submitting ? "Signing in…" : "Sign in"}
          </button>

          <p className="text-center text-xs leading-5 text-[var(--text-secondary)]">
            Your username becomes your profile label; the shared admin password controls access.
          </p>
        </form>
      </section>
    </main>
  );
}

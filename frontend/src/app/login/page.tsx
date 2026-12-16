"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { Eye, EyeOff, LoaderCircle, LockKeyhole, ShieldCheck } from "lucide-react";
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
      className="relative flex min-h-screen items-center justify-center overflow-hidden px-5 py-8 sm:px-8"
      style={{
        background:
          "radial-gradient(circle at 18% 18%, rgba(255,219,219,.72), transparent 25%), radial-gradient(circle at 82% 82%, rgba(255,244,244,.9), transparent 28%), var(--surface-main)",
      }}
    >
      <div
        aria-hidden="true"
        className="absolute left-[8%] top-[12%] h-32 w-32 rounded-full border border-[var(--brand-light)] opacity-70"
      />
      <div
        aria-hidden="true"
        className="absolute bottom-[9%] right-[7%] h-20 w-20 rounded-full bg-[var(--brand-soft)] opacity-80"
      />

      <section className="relative grid w-full max-w-[920px] overflow-hidden rounded-[18px] border border-[var(--border-soft)] bg-[var(--surface-card)] shadow-[0_24px_70px_rgba(41,44,49,.12)] md:grid-cols-[0.78fr_1.22fr]">
        <aside className="relative hidden min-h-[590px] flex-col justify-between border-r border-[var(--border-soft)] bg-[var(--brand-soft)] p-9 md:flex">
          <div
            aria-hidden="true"
            className="absolute -right-16 bottom-20 h-44 w-44 rounded-full border-[28px] border-white/50"
          />
          <CommitSenseBrand size="medium" />

          <div className="relative max-w-[260px]">
            <div className="mb-5 flex h-10 w-10 items-center justify-center rounded-[10px] border border-[var(--brand-light)] bg-white shadow-[0_8px_20px_rgba(212,0,0,.06)]">
              <ShieldCheck className="h-5 w-5 text-[var(--brand-primary)]" strokeWidth={1.8} />
            </div>
            <p className="prism-eyebrow text-[var(--brand-dark)]">Secure workspace</p>
            <p className="mt-3 text-[25px] font-semibold leading-[1.18] tracking-[-0.035em] text-[var(--text-primary)]">
              Understand every change. Move with confidence.
            </p>
          </div>

          <p className="relative flex items-center gap-2 text-xs text-[var(--text-secondary)]">
            <LockKeyhole className="h-3.5 w-3.5" />
            Local administrator access
          </p>
        </aside>

        <div className="flex min-h-[590px] flex-col justify-center px-6 py-9 sm:px-10 md:px-14">
          <div className="mb-8 md:hidden">
            <CommitSenseBrand size="medium" />
          </div>

          <div>
            <p className="prism-eyebrow mb-3 text-[var(--brand-dark)]">CommitSense workspace</p>
            <h1 className="text-[30px] font-semibold leading-tight tracking-[-0.035em] text-[var(--text-primary)] sm:text-[34px]">
              Welcome back
            </h1>
            <p className="mt-2 max-w-[430px] text-sm leading-6 text-[var(--text-secondary)]">
              Sign in to continue to your shared workspace.
            </p>
          </div>

          <form className="mt-8 space-y-5" onSubmit={submit}>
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
                className="h-12 w-full rounded-[9px] border border-[var(--border-strong)] bg-white px-3.5 text-[15px] text-[var(--text-primary)] outline-none transition placeholder:text-[var(--text-muted)] hover:border-[var(--text-muted)] focus:border-[var(--brand-primary)] focus:ring-4 focus:ring-[var(--brand-light)]"
                placeholder="Your display name"
              />
              <p className="mt-1.5 text-xs leading-5 text-[var(--text-muted)]">
                Used to identify your profile in this workspace.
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
                  className="h-12 w-full rounded-[9px] border border-[var(--border-strong)] bg-white px-3.5 pr-12 text-[15px] text-[var(--text-primary)] outline-none transition placeholder:text-[var(--text-muted)] hover:border-[var(--text-muted)] focus:border-[var(--brand-primary)] focus:ring-4 focus:ring-[var(--brand-light)]"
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
              <p className="mt-1.5 text-xs leading-5 text-[var(--text-muted)]">
                Access is granted only with the configured shared admin password.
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
              className="flex h-12 w-full items-center justify-center gap-2 rounded-[9px] bg-[var(--brand-primary)] px-4 text-sm font-semibold text-white shadow-[0_8px_18px_rgba(237,27,36,.16)] transition hover:bg-[var(--brand-deep)] hover:shadow-[0_10px_22px_rgba(237,27,36,.22)] focus-visible:outline-2 focus-visible:outline-offset-3 focus-visible:outline-[var(--brand-primary)] active:translate-y-px disabled:cursor-wait disabled:opacity-70"
            >
              {submitting && <LoaderCircle className="h-4 w-4 animate-spin" />}
              {submitting ? "Signing in…" : "Sign in"}
            </button>
          </form>
        </div>
      </section>
    </main>
  );
}

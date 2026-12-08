"use client";

import { useEffect, useState } from "react";
import { useParams } from "next/navigation";
import {
  GitBranch,
  ShieldCheck,
  Brain,
  Plug,
  Database,
  KeyRound,
} from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { PageHeader } from "@/components/PageHeader";
import { api, type SettingsResponse } from "@/lib/api";

export default function SettingsPage() {
  const params = useParams();
  const repoId = params.id as string;
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api.getSettings().then(setSettings).catch(() => {}).finally(() => setLoading(false));
  }, []);

  if (loading || !settings) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-6">
        <div className="prism-surface h-28 animate-pulse" />
        <div className="mt-4 space-y-4">
          {[0, 1, 2].map((i) => (
            <div key={i} className="prism-surface h-36 animate-pulse" />
          ))}
        </div>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-3xl space-y-6 px-4 py-6">
      <PageHeader
        eyebrow={`Repository · ${repoId.slice(0, 8)}`}
        title="Settings & integrations"
        description="Configure the language model, scanners, and review rules that decide how CommitSense explains and checks this project."
      />

      {/* LLM Configuration */}
      <Card className="prism-reveal">
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2">
            <span className="grid h-6 w-6 place-items-center rounded-md border border-prism-mint/20 bg-prism-mint/[0.07] text-prism-mint">
              <Brain className="h-3.5 w-3.5" />
            </span>
            Language model
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3.5">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Provider" value={settings.llm.provider} />
            <Field label="Model" value={settings.llm.model} />
          </div>
          <Field label="Base URL" value={settings.llm.base_url} mono />
          <div className="flex items-center justify-between border-t border-white/[0.06] pt-3">
            <span className="text-sm text-prism-text-muted">Status</span>
            <Badge variant={settings.llm.is_available ? "success" : "error"}>
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  settings.llm.is_available ? "bg-emerald-400" : "bg-red-400"
                }`}
              />
              {settings.llm.is_available ? "Available" : "Not available"}
            </Badge>
          </div>
          {!settings.llm.is_available && (
            <p className="rounded-lg border border-amber-400/20 bg-amber-400/[0.05] px-3 py-2 text-xs leading-relaxed text-amber-200/90">
              Ollama is not running or the model is not installed. CommitSense will use deterministic
              fallback analysis without natural-language explanations.
            </p>
          )}
        </CardContent>
      </Card>

      {/* Database */}
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2">
            <span className="grid h-6 w-6 place-items-center rounded-md border border-white/10 bg-white/[0.04] text-slate-300">
              <Database className="h-3.5 w-3.5" />
            </span>
            Storage
          </CardTitle>
        </CardHeader>
        <CardContent>
          <Field label="Database" value={settings.database_type} />
        </CardContent>
      </Card>

      {/* Integrations */}
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2">
            <span className="grid h-6 w-6 place-items-center rounded-md border border-white/10 bg-white/[0.04] text-slate-300">
              <Plug className="h-3.5 w-3.5" />
            </span>
            Integrations
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-2">
          {settings.integrations.map((integration) => (
            <div
              key={integration.name}
              className="prism-row flex items-center justify-between gap-3 px-3 py-2.5"
            >
              <div className="flex min-w-0 items-center gap-2.5">
                <span className="grid h-7 w-7 shrink-0 place-items-center rounded-md border border-white/[0.08] bg-white/[0.03] text-prism-text-muted">
                  {integration.type === "scanner" ? (
                    <ShieldCheck className="h-3.5 w-3.5" />
                  ) : (
                    <GitBranch className="h-3.5 w-3.5" />
                  )}
                </span>
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium capitalize text-slate-200">
                    {integration.name}
                  </p>
                  <p className="text-[11px] capitalize text-prism-text-muted">
                    {integration.type}
                  </p>
                </div>
              </div>
              <Badge variant={integration.configured ? "success" : "secondary"}>
                {integration.status.replace(/_/g, " ")}
              </Badge>
            </div>
          ))}
        </CardContent>
      </Card>

      {/* Review Policies */}
      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2">
            <span className="grid h-6 w-6 place-items-center rounded-md border border-white/10 bg-white/[0.04] text-slate-300">
              <KeyRound className="h-3.5 w-3.5" />
            </span>
            Review policies
          </CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-sm leading-relaxed text-prism-text-muted">
            Review states are decided by deterministic rules, not by the language model. These are
            the states a pull request can land in:
          </p>
          <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
            {[
              ["READY_FOR_POLICY_REVIEW", "All checks passed, eligible for approval"],
              ["REVIEW_REQUIRED", "Manual review needed"],
              ["BLOCKED_BY_FINDING", "High-severity finding blocks approval"],
              ["ANALYSIS_INCOMPLETE", "Indexing or analysis not finished"],
              ["FAILED_CHECKS", "CI/tests/scanners failed"],
              ["HUMAN_SECURITY_REVIEW_REQUIRED", "Security-sensitive change needs human review"],
            ].map(([state, desc]) => (
              <div
                key={state}
                className="prism-row px-3 py-2.5 transition-colors hover:border-prism-mint/25"
              >
                <p
                  className="text-[10px] font-semibold text-prism-mint/90"
                  style={{ fontFamily: "var(--font-mono)" }}
                >
                  {state}
                </p>
                <p className="mt-1 text-[11px] leading-relaxed text-prism-text-muted">{desc}</p>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

function Field({
  label,
  value,
  mono,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div className="prism-surface-soft flex items-center justify-between gap-3 px-3 py-2.5">
      <span className="text-[11px] uppercase tracking-[0.14em] text-prism-text-muted">
        {label}
      </span>
      <span
        className={`min-w-0 truncate text-right text-[13px] text-slate-200 ${
          mono ? "font-mono text-xs" : ""
        }`}
      >
        {value}
      </span>
    </div>
  );
}

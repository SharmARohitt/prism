"use client";

import {
  AlertCircle,
  ArrowRight,
  BookOpenCheck,
  Boxes,
  Braces,
  CircleHelp,
  FileCheck2,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import type { CommitExplanationDetail } from "@/lib/api";
import { cn } from "@/lib/utils";

export function CommitExplanation({
  detail,
  model,
  className,
}: {
  detail: Partial<CommitExplanationDetail>;
  model?: string | null;
  className?: string;
}) {
  return (
    <div className={cn("space-y-4", className)}>
      {(detail.breakdown?.length ?? 0) > 0 && (
        <section>
          <SectionTitle icon={<Braces className="h-3.5 w-3.5" />}>What changed</SectionTitle>
          <ol className="space-y-2">
            {detail.breakdown?.map((point, index) => (
              <li key={`${point.area}-${index}`} className="rounded-lg border border-white/[0.07] bg-black/20 p-3">
                <div className="flex items-start gap-2.5">
                  <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-full border border-prism-mint/25 bg-prism-mint/10 font-mono text-[10px] text-prism-mint">
                    {index + 1}
                  </span>
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-slate-200">{point.area}</p>
                    <p className="mt-1 text-[13px] leading-relaxed text-slate-300">{point.change}</p>
                    {point.why && <p className="mt-1 text-xs leading-relaxed text-prism-text-muted">{point.why}</p>}
                    {(point.files?.length ?? 0) > 0 && (
                      <div className="mt-2 flex flex-wrap gap-1">
                        {point.files?.map((file) => (
                          <span key={file} title={file} className="max-w-full truncate rounded border border-white/[0.07] bg-black/30 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">
                            {file}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </li>
            ))}
          </ol>
        </section>
      )}

      {(detail.old_behavior || detail.new_behavior) && (
        <section className="grid gap-2 md:grid-cols-2">
          {detail.old_behavior && (
            <div className="rounded-lg border border-white/[0.07] bg-black/15 p-3">
              <SectionTitle icon={<ArrowRight className="h-3.5 w-3.5" />}>Before</SectionTitle>
              <p className="text-[13px] leading-relaxed text-slate-300">{detail.old_behavior}</p>
            </div>
          )}
          {detail.new_behavior && (
            <div className="rounded-lg border border-prism-mint/20 bg-prism-mint/[0.045] p-3">
              <SectionTitle icon={<ArrowRight className="h-3.5 w-3.5 text-prism-mint" />}>Now</SectionTitle>
              <p className="text-[13px] leading-relaxed text-slate-200">{detail.new_behavior}</p>
            </div>
          )}
        </section>
      )}

      {detail.how_it_works && (
        <section>
          <SectionTitle icon={<Sparkles className="h-3.5 w-3.5" />}>How it works now</SectionTitle>
          <p className="text-[13px] leading-relaxed text-slate-300">{detail.how_it_works}</p>
        </section>
      )}

      <div className="grid gap-2 sm:grid-cols-2">
        <StringList title="Triggers" icon={<CircleHelp className="h-3.5 w-3.5" />} items={detail.triggers} empty="No trigger conditions were established." />
        <StringList title="Inputs" icon={<Braces className="h-3.5 w-3.5" />} items={detail.inputs} empty="No input changes were established." />
        <StringList title="Outputs" icon={<ArrowRight className="h-3.5 w-3.5" />} items={detail.outputs} empty="No output changes were established." />
        <StringList title="Tests" icon={<BookOpenCheck className="h-3.5 w-3.5" />} items={detail.tests} empty="No related test evidence was recorded." />
      </div>

      {detail.failure_behavior && (
        <section className="rounded-lg border border-amber-400/20 bg-amber-400/[0.045] p-3">
          <SectionTitle icon={<AlertCircle className="h-3.5 w-3.5 text-amber-300" />}>If it fails</SectionTitle>
          <p className="text-[13px] leading-relaxed text-slate-300">{detail.failure_behavior}</p>
        </section>
      )}

      {(detail.affected_components?.length || 0) > 0 && (
        <section>
          <SectionTitle icon={<Boxes className="h-3.5 w-3.5" />}>Affected components</SectionTitle>
          <div className="flex flex-wrap gap-1.5">
            {detail.affected_components?.map((component) => (
              <span key={component} className="rounded-md border border-sky-400/20 bg-sky-400/[0.06] px-2 py-1 font-mono text-[10px] text-sky-200">
                {component}
              </span>
            ))}
          </div>
        </section>
      )}

      {(detail.security_questions?.length || 0) > 0 || detail.review_note ? (
        <section className="rounded-lg border border-amber-400/25 bg-amber-400/[0.055] p-3">
          <SectionTitle icon={<ShieldCheck className="h-3.5 w-3.5 text-amber-300" />}>
            {(detail.security_questions?.length ?? 0) > 0 ? "What security review should check" : "Reviewer attention"}
          </SectionTitle>
          {detail.security_questions?.length ? (
            <ul className="space-y-1.5">
              {detail.security_questions.map((question) => (
                <li key={question} className="flex items-start gap-2 text-[13px] leading-relaxed text-slate-300">
                  <span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-amber-300" />{question}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-[13px] leading-relaxed text-slate-300">{detail.review_note}</p>
          )}
        </section>
      ) : null}

      {detail.impact && (
        <section>
          <SectionTitle icon={<Boxes className="h-3.5 w-3.5" />}>Impact</SectionTitle>
          <p className="text-[13px] leading-relaxed text-slate-300">{detail.impact}</p>
        </section>
      )}

      {detail.uncertainty && (
        <section className="rounded-lg border border-white/[0.07] bg-black/15 p-3">
          <SectionTitle icon={<CircleHelp className="h-3.5 w-3.5" />}>What remains uncertain</SectionTitle>
          <p className="text-[13px] leading-relaxed text-prism-text-muted">{detail.uncertainty}</p>
        </section>
      )}

      <details className="rounded-lg border border-white/[0.07] bg-black/15 p-3">
        <summary className="cursor-pointer text-xs font-medium text-slate-400">Terms used in this explanation</summary>
        {(detail.terms?.length ?? 0) > 0 ? (
          <dl className="mt-2 space-y-1.5">
            {detail.terms?.map((term) => (
              <div key={term.term} className="text-xs leading-relaxed">
                <dt className="inline font-semibold text-slate-300">{term.term}</dt>
                <dd className="inline text-prism-text-muted"> — {term.meaning}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="mt-2 text-xs text-prism-text-muted">No technical terms need defining for this change.</p>
        )}
      </details>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-white/[0.06] pt-3 text-[10px] text-slate-600">
        <span className="flex items-center gap-1"><FileCheck2 className="h-3 w-3" />{detail.evidence || "Stored commit and code evidence"}</span>
        <span>{detail.used_llm ? `Explained by ${model || "the configured local model"}` : "Built from recorded analysis; no model used"}</span>
      </div>
    </div>
  );
}

function SectionTitle({ icon, children }: { icon: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-[0.13em] text-slate-500">
      {icon}{children}
    </div>
  );
}

function StringList({
  title,
  icon,
  items,
  empty,
}: {
  title: string;
  icon: React.ReactNode;
  items?: string[];
  empty: string;
}) {
  return (
    <div className="rounded-lg border border-white/[0.06] bg-black/15 p-3">
      <SectionTitle icon={icon}>{title}</SectionTitle>
      {items?.length ? (
        <ul className="space-y-1 text-xs leading-relaxed text-slate-400">
          {items.map((item) => <li key={item}>{item}</li>)}
        </ul>
      ) : (
        <p className="text-xs leading-relaxed text-slate-600">{empty}</p>
      )}
    </div>
  );
}

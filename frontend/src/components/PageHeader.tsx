import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/**
 * Shared hero header for inner pages. Keeps every screen feeling like the
 * same product: mono eyebrow, soft gradient title, plain-English subtitle,
 * meta chips and actions on one glass panel.
 */
export function PageHeader({
  eyebrow,
  title,
  description,
  meta,
  actions,
  className,
}: {
  eyebrow?: ReactNode;
  title: ReactNode;
  description?: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <header className={cn("prism-hero prism-reveal px-5 py-5 sm:px-6 sm:py-6", className)}>
      <div className="flex flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0">
          {eyebrow && (
            <div className="prism-eyebrow mb-2.5">
              <span
                className="h-px w-4 shrink-0"
                style={{
                  background: "linear-gradient(90deg, #5eead4, transparent)",
                  boxShadow: "0 0 8px rgba(94,234,212,0.6)",
                }}
              />
              {eyebrow}
            </div>
          )}
          <h1 className="prism-gradient-text text-[23px] font-semibold leading-[1.12] tracking-[-0.02em] sm:text-[27px]">
            {title}
          </h1>
          {description && (
            <p className="mt-2 max-w-2xl text-[13px] leading-relaxed text-prism-text-muted sm:text-sm">
              {description}
            </p>
          )}
          {meta && <div className="mt-3.5 flex flex-wrap items-center gap-2">{meta}</div>}
        </div>
        {actions && (
          <div className="flex shrink-0 flex-wrap items-center gap-2 lg:justify-end">{actions}</div>
        )}
      </div>
    </header>
  );
}

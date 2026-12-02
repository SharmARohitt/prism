import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex items-center gap-1 rounded-full border px-2.5 py-[3px] text-[11px] font-medium leading-4 tracking-tight transition-colors",
  {
    variants: {
      variant: {
        default:
          "border-prism-mint/25 bg-prism-mint/[0.12] text-prism-mint",
        secondary:
          "border-white/10 bg-white/[0.055] text-slate-300",
        destructive:
          "border-red-500/25 bg-red-500/[0.12] text-red-300",
        outline:
          "border-white/15 bg-transparent text-slate-300",
        success:
          "border-emerald-400/25 bg-emerald-400/[0.12] text-emerald-300",
        warning:
          "border-amber-400/25 bg-amber-400/[0.12] text-amber-300",
        error:
          "border-red-400/25 bg-red-400/[0.12] text-red-300",
        info:
          "border-sky-400/25 bg-sky-400/[0.12] text-sky-300",
      },
    },
    defaultVariants: { variant: "default" },
  }
);

export interface BadgeProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof badgeVariants> {}

function Badge({ className, variant, ...props }: BadgeProps) {
  return <div className={cn(badgeVariants({ variant }), className)} {...props} />;
}

export { Badge, badgeVariants };

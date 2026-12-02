import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-[background-color,border-color,color,box-shadow,transform,filter] duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-prism-mint/60 focus-visible:ring-offset-2 focus-visible:ring-offset-[#07090c] active:scale-[0.985] disabled:pointer-events-none disabled:opacity-45",
  {
    variants: {
      variant: {
        default:
          "bg-[linear-gradient(118deg,#8df5e1_0%,#5eead4_46%,#38bdf8_100%)] text-[#04211e] font-semibold shadow-[0_10px_26px_-14px_rgba(94,234,212,0.85)] hover:brightness-[1.08] hover:shadow-[0_14px_32px_-14px_rgba(94,234,212,0.85)]",
        destructive:
          "bg-destructive text-destructive-foreground shadow-[0_10px_26px_-16px_rgba(248,113,113,0.8)] hover:bg-destructive/90",
        outline:
          "border border-white/10 bg-white/[0.02] text-slate-200 hover:border-prism-mint/40 hover:bg-prism-mint/[0.07] hover:text-white",
        secondary:
          "border border-white/10 bg-white/[0.05] text-slate-200 hover:border-white/20 hover:bg-white/[0.08]",
        ghost:
          "text-slate-300 hover:bg-white/[0.06] hover:text-white",
        link: "text-prism-mint underline-offset-4 hover:underline",
      },
      size: {
        default: "h-10 px-4 py-2",
        sm: "h-8 px-3 text-xs",
        lg: "h-12 px-6 text-base",
        icon: "h-9 w-9",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    );
  }
);
Button.displayName = "Button";

export { Button, buttonVariants };

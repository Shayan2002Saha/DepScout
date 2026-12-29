import { type VariantProps, cva } from "class-variance-authority";
import type { HTMLAttributes } from "react";
import { cn } from "../../lib/utils";

// shadcn/ui's badge (DS-89), with DepScout's outcome colours.
const badgeVariants = cva(
  "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-semibold whitespace-nowrap",
  {
    variants: {
      tone: {
        neutral: "border-line text-muted",
        accent: "border-accent/40 bg-accent-soft text-accent",
        avoid: "border-avoid/40 text-avoid",
        caution: "border-caution/40 text-caution",
        clear: "border-clear/40 text-clear",
        review: "border-review/40 text-review",
      },
    },
    defaultVariants: { tone: "neutral" },
  },
);

export interface BadgeProps
  extends HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, tone, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ tone }), className)} {...props} />;
}

import { Slot } from "@radix-ui/react-slot";
import { type VariantProps, cva } from "class-variance-authority";
import type { ButtonHTMLAttributes } from "react";
import { cn } from "../../lib/utils";

// shadcn/ui's button (DS-89), on DepScout's tokens.
const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 rounded-lg text-sm font-semibold whitespace-nowrap " +
    "transition-colors disabled:pointer-events-none disabled:opacity-55 m-0",
  {
    variants: {
      variant: {
        default: "bg-accent text-accent-fg hover:opacity-90 border border-transparent",
        outline: "border border-line bg-transparent text-fg hover:bg-panel-raised",
        ghost: "border border-transparent bg-transparent text-muted hover:text-fg hover:bg-panel-raised",
        link: "border-0 bg-transparent p-0 text-accent underline-offset-4 hover:underline",
      },
      size: {
        default: "h-10 px-4",
        sm: "h-8 px-3 text-[0.8rem]",
        lg: "h-11 px-6 text-base",
        icon: "h-9 w-9 p-0",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

export function Button({ className, variant, size, asChild = false, ...props }: ButtonProps) {
  const Comp = asChild ? Slot : "button";
  return <Comp className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}

export { buttonVariants };

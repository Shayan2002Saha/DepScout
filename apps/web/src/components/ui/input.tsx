import type { InputHTMLAttributes, TextareaHTMLAttributes } from "react";
import { cn } from "../../lib/utils";

// shadcn/ui's input and textarea (DS-89).
const field =
  "w-full rounded-lg border border-line bg-panel px-3 py-2 text-sm text-fg placeholder:text-muted/70 " +
  "focus-visible:border-accent disabled:opacity-55 m-0";

export function Input({ className, ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cn(field, "h-10", className)} {...props} />;
}

export function Textarea({ className, ...props }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={cn(field, "min-h-20", className)} {...props} />;
}

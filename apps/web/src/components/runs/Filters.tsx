import type { ReactNode, SelectHTMLAttributes } from "react";
import { cn } from "../../lib/utils";

// The Runs filters' small parts (DS-93). A native <select>: the browser's own keyboard and
// screen-reader handling, styled like the design system's fields.
export function NativeSelect({ className, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select
      className={cn(
        "m-0 h-10 w-full rounded-lg border border-line bg-panel px-3 text-sm text-fg " +
          "focus-visible:border-accent",
        className,
      )}
      {...props}
    />
  );
}

export function Field({ label, htmlFor, children }: { label: string; htmlFor: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <label htmlFor={htmlFor} className="text-xs font-medium text-muted">
        {label}
      </label>
      {children}
    </div>
  );
}

export interface ViewOption<T extends string> {
  value: T;
  label: string;
}

/** A segmented control: one pressed button at a time. */
export function Segmented<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: ViewOption<T>[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="inline-flex gap-1 rounded-lg border border-line bg-panel p-1">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "m-0 rounded-md border-0 bg-transparent px-3 py-1.5 text-sm font-medium text-muted " +
              "cursor-pointer transition-colors hover:text-fg",
            value === option.value && "bg-accent-soft text-accent hover:text-accent",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

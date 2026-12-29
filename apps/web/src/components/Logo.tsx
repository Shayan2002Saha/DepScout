import { useId } from "react";

/** DepScout's mark: a package (an isometric box) under a magnifying glass whose sights show a
 * check. Drawn inline, so nothing is loaded from elsewhere. */
export function Logo({ className }: { className?: string }) {
  const id = `ds-logo-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const g = `url(#${id})`;
  return (
    <svg viewBox="0 0 40 40" className={className} fill="none" aria-hidden="true">
      <defs>
        <linearGradient id={id} x1="4" y1="3" x2="36" y2="37" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#22d3ee" />
          <stop offset="1" stopColor="#8b5cf6" />
        </linearGradient>
      </defs>
      {/* the box */}
      <path d="M17 3.5 29 10.4v13.8L17 31.1 5 24.2V10.4Z" fill={g} fillOpacity="0.12" stroke={g} strokeWidth="2" strokeLinejoin="round" />
      <path d="M5 10.4 17 17.3 29 10.4M17 17.3v13.8M11 7l12 6.9" stroke={g} strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round" opacity="0.8" />
      {/* the glass, covering the box behind it */}
      <circle cx="25" cy="25" r="8.2" style={{ fill: "var(--bg)" }} stroke={g} strokeWidth="2.4" />
      <path d="M25 18.6v1.8M25 29.6v1.8M18.6 25h1.8M29.6 25h1.8" stroke={g} strokeWidth="1.4" strokeLinecap="round" />
      <path d="m21.9 25.2 2.2 2.2 4.3-4.7" stroke="#34d399" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
      <path d="m31.1 31.1 5 5" stroke={g} strokeWidth="3.4" strokeLinecap="round" />
    </svg>
  );
}

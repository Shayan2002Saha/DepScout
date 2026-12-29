import { useId } from "react";

/** DepScout's mark: a package (the hexagon) holding a small dependency tree, with one dependency
 * caught in the scout's sights. Drawn inline, so nothing is loaded from elsewhere. */
export function Logo({ className }: { className?: string }) {
  const id = `ds-logo-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  return (
    <svg viewBox="0 0 32 32" className={className} fill="none" aria-hidden="true">
      <defs>
        <linearGradient id={id} x1="4" y1="3" x2="28" y2="29" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#22d3ee" />
          <stop offset="1" stopColor="#8b5cf6" />
        </linearGradient>
      </defs>
      <path
        d="M16 2.5 27.7 9.25v13.5L16 29.5 4.3 22.75V9.25Z"
        fill={`url(#${id})`}
        fillOpacity="0.14"
        stroke={`url(#${id})`}
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
      <path d="M16 10.5 11 19M16 10.5 20.5 18" stroke={`url(#${id})`} strokeWidth="1.6" strokeLinecap="round" />
      <circle cx="16" cy="10" r="2.2" fill={`url(#${id})`} />
      <circle cx="11" cy="19.5" r="2" fill={`url(#${id})`} />
      <circle cx="21" cy="19.5" r="1.6" fill="currentColor" className="text-fg" />
      <circle cx="21" cy="19.5" r="4" stroke={`url(#${id})`} strokeWidth="1.4" strokeDasharray="3.2 2" />
    </svg>
  );
}

import { type MouseEvent, useEffect, useRef, useState } from "react";

/** True when the person asked their system for less motion. */
export function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
}

/** A ref that turns `data-visible` on once the element scrolls into view (the .reveal class). */
export function useReveal<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    if (typeof IntersectionObserver === "undefined" || prefersReducedMotion()) {
      element.dataset.visible = "true";
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            (entry.target as HTMLElement).dataset.visible = "true";
            observer.unobserve(entry.target);
          }
        }
      },
      { threshold: 0.15 },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return ref;
}

/** Moves a .spotlight card's light to the mouse (CSS variables set from script, CSP-safe). */
export function followMouse(event: MouseEvent<HTMLElement>): void {
  const box = event.currentTarget.getBoundingClientRect();
  event.currentTarget.style.setProperty("--x", `${event.clientX - box.left}px`);
  event.currentTarget.style.setProperty("--y", `${event.clientY - box.top}px`);
}

/** A counter that steps 0..steps-1 every `ms`, looping; frozen at the end with reduced motion. */
export function useTicker(steps: number, ms: number): number {
  const [tick, setTick] = useState(() => (prefersReducedMotion() ? steps - 1 : 0));
  useEffect(() => {
    if (prefersReducedMotion()) return;
    const timer = setInterval(() => setTick((t) => (t + 1) % steps), ms);
    return () => clearInterval(timer);
  }, [steps, ms]);
  return tick;
}

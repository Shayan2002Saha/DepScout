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

/** The id of the last section whose heading has scrolled past the upper part of the screen (none
 * at the top of the page), for highlighting its link in the header. */
export function useActiveSection(ids: readonly string[]): string | null {
  const [active, setActive] = useState<string | null>(null);
  const key = ids.join(",");
  useEffect(() => {
    const list = key.split(",");
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        let current: string | null = null;
        for (const id of list) {
          const top = document.getElementById(id)?.getBoundingClientRect().top;
          if (top !== undefined && top < window.innerHeight * 0.4) current = id;
        }
        setActive(current);
      });
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, [key]);
  return active;
}

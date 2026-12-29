import { useEffect, useRef } from "react";
import { prefersReducedMotion } from "./motion";

/** A slow field of linked points behind the hero: a quiet nod to dependency graphs and AI. Drawn on
 * a canvas (no library), paused when off screen, still with reduced motion. */
export function ParticleField() {
  const canvas = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const element = canvas.current;
    const context = element?.getContext("2d");
    if (!element || !context) return;
    const still = prefersReducedMotion();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    let width = 0;
    let height = 0;
    let frame = 0;
    let visible = true;
    type Point = { x: number; y: number; vx: number; vy: number };
    let points: Point[] = [];

    const colour = () =>
      getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#22d3ee";

    function resize() {
      if (!element) return;
      width = element.clientWidth;
      height = element.clientHeight;
      element.width = Math.round(width * dpr);
      element.height = Math.round(height * dpr);
      context?.setTransform(dpr, 0, 0, dpr, 0, 0);
      const count = Math.round(Math.min(70, Math.max(24, (width * height) / 16000)));
      points = Array.from({ length: count }, () => ({
        x: Math.random() * width,
        y: Math.random() * height,
        vx: (Math.random() - 0.5) * 0.25,
        vy: (Math.random() - 0.5) * 0.25,
      }));
    }

    function draw() {
      if (!context) return;
      context.clearRect(0, 0, width, height);
      const accent = colour();
      const reach = 130;
      for (let i = 0; i < points.length; i++) {
        const a = points[i]!;
        for (let j = i + 1; j < points.length; j++) {
          const b = points[j]!;
          const d = Math.hypot(a.x - b.x, a.y - b.y);
          if (d < reach) {
            context.globalAlpha = (1 - d / reach) * 0.35;
            context.strokeStyle = accent;
            context.lineWidth = 1;
            context.beginPath();
            context.moveTo(a.x, a.y);
            context.lineTo(b.x, b.y);
            context.stroke();
          }
        }
      }
      context.globalAlpha = 0.7;
      context.fillStyle = accent;
      for (const p of points) {
        context.beginPath();
        context.arc(p.x, p.y, 1.4, 0, Math.PI * 2);
        context.fill();
      }
      context.globalAlpha = 1;
    }

    function step() {
      for (const p of points) {
        p.x += p.vx;
        p.y += p.vy;
        if (p.x < 0 || p.x > width) p.vx *= -1;
        if (p.y < 0 || p.y > height) p.vy *= -1;
      }
      draw();
      if (visible) frame = requestAnimationFrame(step);
    }

    resize();
    draw();
    const onResize = () => {
      resize();
      draw();
    };
    window.addEventListener("resize", onResize);
    const observer =
      typeof IntersectionObserver === "undefined"
        ? null
        : new IntersectionObserver(([entry]) => {
            visible = !!entry?.isIntersecting;
            cancelAnimationFrame(frame);
            if (visible && !still) frame = requestAnimationFrame(step);
          });
    observer?.observe(element);
    if (!still && !observer) frame = requestAnimationFrame(step);
    return () => {
      cancelAnimationFrame(frame);
      observer?.disconnect();
      window.removeEventListener("resize", onResize);
    };
  }, []);

  return <canvas ref={canvas} className="absolute inset-0 h-full w-full opacity-60" aria-hidden="true" />;
}

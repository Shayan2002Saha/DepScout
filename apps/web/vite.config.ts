/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The app lives under /app (DS-64); the App API answers /app/api, /app/login and friends on the
// same origin, so the browser never talks to another site.
export default defineConfig({
  base: "/app/",
  plugins: [react(), tailwindcss()],
  // Development only (`npm run dev`): the App API's paths go to the running stack, so the dev
  // server's pages get real answers (signed-out, that is the landing page). Never in the build.
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: Object.fromEntries(
      ["/app/api", "/app/login", "/app/callback", "/app/logout"].map((path) => [
        path,
        // The stack's proxy, whose local certificate the dev server doesn't need to trust.
        { target: "https://localhost", changeOrigin: true, secure: false },
      ]),
    ),
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    // Everything in files of its own: the Content-Security-Policy allows no inline script.
    assetsInlineLimit: 0,
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"], // e2e/ is Playwright's (./e2e.sh)
    restoreMocks: true,
  },
});

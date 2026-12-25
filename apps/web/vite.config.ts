/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The app lives under /app (DS-64); the App API answers /app/api, /app/login and friends on the
// same origin, so the browser never talks to another site.
export default defineConfig({
  base: "/app/",
  plugins: [react()],
  build: {
    outDir: "dist",
    sourcemap: false,
    // Everything in files of its own: the Content-Security-Policy allows no inline script.
    assetsInlineLimit: 0,
  },
  test: {
    environment: "jsdom",
    restoreMocks: true,
  },
});

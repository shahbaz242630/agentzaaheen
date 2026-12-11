import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The built UI is served by our own API (tools/dashboard.py) under a strict CSP:
// no inline script, no data: URIs, so nothing is inlined into the HTML.
// Read without Node's types (this project has none): the dev server's environment, if any.
function apiTarget(): string | undefined {
  return (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env.AGENTZAAHEEN_API;
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
    sourcemap: false,
  },
  server: {
    host: "127.0.0.1",
    // Keep the browser's Host: the API checks Origin against it, and a passkey against localhost.
    // AGENTZAAHEEN_API: where the API is (e.g. an SSH tunnel to a server on another local port).
    proxy: { "/api": { target: apiTarget() ?? "http://127.0.0.1:8765", changeOrigin: false } },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
  },
});

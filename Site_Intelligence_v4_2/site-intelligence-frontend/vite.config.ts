/**
 * Development proxy: the browser calls same-origin "/si-api/…"; Vite forwards to the
 * Site Intelligence API and adds the key server-side. SITE_INTEL_API_KEY has no "VITE_"
 * prefix, so Vite never exposes it to browser code.
 *
 *   SITE_INTEL_API_URL=http://127.0.0.1:8100 SITE_INTEL_API_KEY=… npm run dev
 *
 * Production: do the same in your gateway / Hakase backend (forward /si-api/* and add the key).
 */
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = env.SITE_INTEL_API_URL ?? "http://127.0.0.1:8100";
  const key = env.SITE_INTEL_API_KEY;
  return {
    plugins: [react()],
    server: {
      proxy: {
        "/si-api": {
          target,
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/si-api/, ""),
          ...(key ? { headers: { "X-API-Key": key } } : {}),
        },
      },
    },
  };
});

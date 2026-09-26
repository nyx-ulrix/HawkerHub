import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Vite build and dev-server settings for the React frontend.
//
// Development: `npm run dev` serves the app on http://localhost:5173 with hot reload.
// Any request to /api is forwarded (proxied) to the Flask API, by default on
// http://127.0.0.1:5000; set VITE_API_TARGET to point elsewhere. Because the browser only
// ever talks to :5173, the session cookie and fetch calls work without any CORS setup.
//
// Production: `npm run build` writes static files to web/dist, and Flask serves them
// itself, so the page and /api share one origin and no proxy is needed.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // changeOrigin rewrites the Host header so Flask sees a request addressed to itself.
    proxy: { "/api": { target: process.env.VITE_API_TARGET || "http://127.0.0.1:5000", changeOrigin: true } },
  },
  build: { outDir: "dist" },
});

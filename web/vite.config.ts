import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev server on :5173 forwards /api to Flask (VITE_API_TARGET, default :5000); builds go to web/dist.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": { target: process.env.VITE_API_TARGET || "http://127.0.0.1:5000", changeOrigin: true } },
  },
});

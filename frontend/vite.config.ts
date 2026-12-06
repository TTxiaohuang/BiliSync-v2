import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8010",
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: "../web",
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes("node_modules")) return undefined;
          if (id.includes("lucide-react")) return "vendor-icons";
          if (id.includes("@radix-ui")) return "vendor-radix";
          if (
            id.includes("/react/") ||
            id.includes("/react-dom/") ||
            id.includes("\\react\\") ||
            id.includes("\\react-dom\\") ||
            id.includes("scheduler") ||
            id.includes("zustand")
          ) {
            return "vendor-react";
          }
          return undefined;
        },
      },
    },
  },
});

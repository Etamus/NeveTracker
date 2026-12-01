import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";

// The local launcher uses Vite as its web server. Authenticate against the
// same session database even when the API is down. No shell is involved.
function localBackendRecovery(apiUrl) {
  return {
    name: "local-backend-recovery",
    configureServer(server) {
      const project = createHash("sha256").update(server.config.root.replaceAll("\\", "/").toLowerCase()).digest("hex");
      server.middlewares.use("/nevetracker-instance", (_req, res) => {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({project, backend: apiUrl || "http://127.0.0.1:8000"}));
      });
      server.middlewares.use("/server-recovery", (req, res) => {
        const finish = (status) => { res.statusCode = status; res.end(); };
        if (!["GET", "POST"].includes(req.method)) return finish(405);
        res.setHeader("Cache-Control", "private, no-store");
        const bearer = req.headers.authorization || "";
        if (!/^Bearer [^\s]{1,512}$/i.test(bearer)) return finish(401);
        const api = new URL(apiUrl || "http://127.0.0.1:8000", "http://localhost");
        if (!["127.0.0.1", "localhost"].includes(api.hostname) || !api.port) return finish(503);
        const backend = fileURLToPath(new URL("./backend/", import.meta.url));
        const python = fileURLToPath(new URL("./backend/.venv/Scripts/python.exe", import.meta.url));
        const requestRecovery = req.method === "POST";
        const helper = spawn(python, ["backend_recovery.py", api.port, requestRecovery ? "request" : "check"], {
          cwd: backend, windowsHide: true, timeout: 10000, stdio: ["pipe", "ignore", "ignore"],
        });
        helper.stdin.on("error", () => {});
        helper.stdin.end(bearer);
        helper.on("error", () => finish(503));
        helper.on("close", code => {
          if (!res.writableEnded) finish(code === 0 ? (requestRecovery ? 202 : 204) : code === 2 ? 401 : code === 3 ? 403 : 503);
        });
      });
    },
  };
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");

  return {
    base: env.VITE_BASE_PATH || "/",
    plugins: [react(), tailwindcss(), localBackendRecovery(env.VITE_API_URL)],
    build: {
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (!id.includes("node_modules")) return undefined;
            if (id.includes("lucide-react")) return "icons";
            return undefined;
          },
        },
      },
    },
    server: {
      host: "127.0.0.1",
      port: 5173,
      strictPort: true,
      allowedHosts: ["localhost", "127.0.0.1"],
      watch: {
        // Chromium locks its session databases while scraping. These runtime
        // files and backend outputs are not frontend sources or HMR inputs.
        ignored: [/(?:^|[/\\])(?:\.tools|\.logs|backend|Nevereferencia|\.artifacts|\.iniciar\.lock|\.install\.lock|playwright-report|test-results)(?:[/\\]|$)/],
      },
    },
  };
});

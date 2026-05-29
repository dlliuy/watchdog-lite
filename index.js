/**
 * Watchdog-Lite OpenClaw Plugin (v3.3 — 修复安全性和并发问题)
 *
 * 薄层 JS 入口：
 *   - start: spawn Python Worker → 轮询 /health 等就绪
 *   - stop:  kill Worker
 *   - before_prompt_build: 确保 Worker 就绪后注入上下文
 *   - tool_result_persist: POST /observations/capture (fire & forget)
 *   - /watchdog 命令: 转发到 Worker REST API
 */

import { spawn } from "node:child_process";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WORKER_SCRIPT = resolve(__dirname, "worker", "server.py");
const DEFAULT_PORT = 37779;
const DEFAULT_HOST = "127.0.0.1";
const MAX_TOOL_RESPONSE_LENGTH = 8000;
const WORKER_START_TIMEOUT = 30000;
const WORKER_RETRY_INTERVAL = 500;

// ── HTTP helpers ──────────────────────────────────────

function workerUrl(host, port, path) {
  return `http://${host}:${port}${path}`;
}

async function workerPost(host, port, path, body, logger, timeoutMs = 10000) {
  try {
    const resp = await fetch(workerUrl(host, port, path), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!resp.ok) {
      logger.warn(`[watchdog-lite] POST ${path} returned ${resp.status}`);
      return null;
    }
    return await resp.json();
  } catch (err) {
    logger.warn(`[watchdog-lite] POST ${path} failed: ${err.message}`);
    return null;
  }
}

function workerPostBg(host, port, path, body, logger) {
  // 修复: 增至 30 秒，支持 LLM 重试（2s + 4s + 8s + 缓冲）
  fetch(workerUrl(host, port, path), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(30000),
  }).catch((err) => {
    logger.warn(`[watchdog-lite] bg POST ${path} failed: ${err.message}`);
  });
}

function extractToolOutput(message) {
  if (!message?.content) return "";
  const content = Array.isArray(message.content)
    ? message.content
    : [message.content];
  const text = content
    .filter((b) => (b.type === "tool_result" || b.type === "text") && "text" in b)
    .map((b) => String(b.text))
    .join("\n");
  return text.length > MAX_TOOL_RESPONSE_LENGTH
    ? text.slice(0, MAX_TOOL_RESPONSE_LENGTH)
    : text;
}

// ── Worker lifecycle ──────────────────────────────────

function startWorker(host, port, logger) {
  logger.info(`[watchdog-lite] Starting Worker: python3 ${WORKER_SCRIPT}`);
  const proc = spawn("python3", [WORKER_SCRIPT], {
    env: { ...process.env, WATCHDOG_WORKER_PORT: String(port), WATCHDOG_WORKER_HOST: host },
    stdio: ["ignore", "pipe", "pipe"],
  });
  proc.stdout.on("data", (d) => logger.info(`[watchdog-lite] [worker] ${d.toString().trim()}`));
  proc.stderr.on("data", (d) => logger.warn(`[watchdog-lite] [worker] ${d.toString().trim()}`));
  proc.on("exit", (code) => logger.info(`[watchdog-lite] Worker exited (code=${code})`));
  return proc;
}

async function checkWorkerHealth(host, port) {
  try {
    const resp = await fetch(workerUrl(host, port, "/health"), {
      signal: AbortSignal.timeout(2000),
    });
    if (resp.ok) {
      return await resp.json();
    }
  } catch { /* not ready */ }
  return null;
}

// ── Plugin ────────────────────────────────────────────

export default function watchdogLitePlugin(api) {
  const logger = api.logger;
  const pluginCfg = api.pluginConfig || {};
  const port = pluginCfg.workerPort || parseInt(process.env.WATCHDOG_WORKER_PORT) || DEFAULT_PORT;
  const host = pluginCfg.workerHost || process.env.WATCHDOG_WORKER_HOST || DEFAULT_HOST;

  let workerProc = null;
  let workerReady = false;
  let workerStarting = false;
  let gatewayStarted = false;

  // ── Worker 启动函数（带锁，防止并发启动）────────────

  async function ensureWorkerRunning(timeoutMs = WORKER_START_TIMEOUT) {
    // 已经就绪
    if (workerReady) return true;
    
    // 正在启动中，等待完成
    if (workerStarting) {
      logger.info("[watchdog-lite] Worker already starting, waiting...");
      const start = Date.now();
      while (workerStarting && (Date.now() - start < timeoutMs)) {
        await new Promise((r) => setTimeout(r, WORKER_RETRY_INTERVAL));
        if (workerReady) return true;
      }
      return workerReady;
    }

    workerStarting = true;
    logger.info(`[watchdog-lite] Starting Worker (timeout: ${timeoutMs}ms)...`);
    
    try {
      workerProc = startWorker(host, port, logger);
      
      // 修复: 添加异常退出处理（避免孤儿进程）
      workerProc.on("exit", (code) => {
        if (code !== 0 && code !== null) {
          logger.warn(`[watchdog-lite] Worker exited unexpectedly (code=${code})`);
        }
        workerReady = false;
        workerProc = null;
      });
      
      // 等待 Worker 就绪
      const start = Date.now();
      while (Date.now() - start < timeoutMs) {
        const health = await checkWorkerHealth(host, port);
        if (health) {
          workerReady = true;
          logger.info(`[watchdog-lite] Worker ready on ${host}:${port} (${health.observations || 0} obs)`);
          
          // 首次运行 API Key 检测
          const cfg = pluginCfg || {};
          if (!cfg.llmApiKey && !process.env.WATCHDOG_LLM_API_KEY) {
            logger.warn("[watchdog-lite] ⚠️  LLM API Key 未配置，将使用截断压缩。" +
              "请在 OpenClaw 设置 → watchdog-lite → llmApiKey 中配置。");
          }
          return true;
        }
        await new Promise((r) => setTimeout(r, WORKER_RETRY_INTERVAL));
      }
      
      logger.warn(`[watchdog-lite] Worker failed to start within ${timeoutMs / 1000}s`);
      return false;
    } finally {
      workerStarting = false;
    }
  }

  // ── Worker 生命周期 ────────────────────────────────

  api.on("gateway_start", async () => {
    logger.info("[watchdog-lite] gateway_start event received");
    gatewayStarted = true;
    await ensureWorkerRunning();
  });

  api.on("gateway_stop", async () => {
    logger.info("[watchdog-lite] gateway_stop event received");
    gatewayStarted = false;
    if (workerProc) {
      logger.info("[watchdog-lite] Stopping Worker...");
      workerProc.kill("SIGTERM");
      await new Promise((resolve) => {
        const t = setTimeout(() => {
          if (workerProc && !workerProc.killed) {
            workerProc.kill("SIGKILL");
          }
          resolve(true);
        }, 5000);
        workerProc.on("exit", () => { clearTimeout(t); resolve(true); });
      });
      workerReady = false;
      workerProc = null;
    }
  });

  // ── 热加载支持：延迟检测 gateway_start 是否触发 ──

  setTimeout(() => {
    if (!gatewayStarted && !workerReady && !workerStarting) {
      logger.info("[watchdog-lite] No gateway_start within 2s — hot-load, starting Worker");
      ensureWorkerRunning().catch(err => {
        logger.warn(`[watchdog-lite] Hot-load Worker start failed: ${err.message}`);
      });
    }
  }, 2000);

  // ── 辅助：合并 pluginConfig 到请求 body ────────────

  function pluginConfigSnapshot() {
    const cfg = {};
    for (const k of ["llmApiUrl", "llmApiKey", "llmModel", "maxObservations", "enabled"]) {
      if (pluginCfg[k] !== undefined) cfg[k] = pluginCfg[k];
    }
    return cfg;
  }

  // ── before_prompt_build: 确保 Worker 就绪后再注入 ─────

  api.on("before_prompt_build", async (_event, ctx) => {
    // 如果 Worker 未就绪，尝试启动（最多等待 15 秒）
    if (!workerReady) {
      logger.info("[watchdog-lite] before_prompt_build: Worker not ready, starting...");
      const started = await ensureWorkerRunning(15000);
      if (!started) {
        logger.warn("[watchdog-lite] before_prompt_build: Worker start failed, skipping injection");
        return;
      }
    }

    try {
      const resp = await workerPost(host, port, "/context/inject", {
        plugin_config: pluginConfigSnapshot(),
      }, logger);
      if (resp?.context) {
        logger.info("[watchdog-lite] Context injected successfully");
        return { appendSystemContext: resp.context };
      }
    } catch (err) {
      logger.warn(`[watchdog-lite] Context inject failed: ${err.message}`);
    }
  });

  // ── tool_result_persist ─────────────────────────────

  api.on("tool_result_persist", (event, ctx) => {
    if (!workerReady) return;
    const toolName = event.toolName;
    if (!toolName) return;
    if (toolName.startsWith("memory_") || toolName.startsWith("watchdog")) return;

    const toolOutput = extractToolOutput(event.message);
    if (!toolOutput) return;

    workerPostBg(host, port, "/observations/capture", {
      tool_name: toolName,
      tool_input: event.params || {},
      tool_output: toolOutput,
      session_id: ctx.sessionKey || "",
      project: ctx.agentId ? `openclaw-${ctx.agentId}` : null,
      plugin_config: pluginConfigSnapshot(),
    }, logger);
  });

  // ── /watchdog 命令 ──────────────────────────────────

  api.registerCommand({
    name: "watchdog",
    description: "Watchdog-Lite: search|recent|stats|clear|config",
    acceptsArgs: true,
    handler: async (ctx) => {
      // 命令也等待 Worker 就绪
      if (!workerReady) {
        const started = await ensureWorkerRunning(10000);
        if (!started) {
          return { text: "⚠️ Watchdog-Lite Worker 启动失败，请检查日志。" };
        }
      }
      
      const raw = (ctx.args || "").trim();
      const parts = raw ? raw.split(/\s+/) : [];
      const cmd = parts[0] || "recent";
      const rest = parts.slice(1);

      try {
        let resp;
        switch (cmd) {
          case "search": {
            const query = rest.join(" ");
            if (!query) return { text: "用法: /watchdog search <关键词>" };
            resp = await workerPost(host, port, "/search",
              { query, limit: 10, plugin_config: pluginConfigSnapshot() }, logger);
            if (!resp) return { text: "Worker unavailable." };
            const results = resp.results || [];
            if (!results.length) return { text: `未找到 "${query}" 的匹配结果。` };
            const icons = { discovery: "🔵", insight: "💡", bugfix: "🐛",
              feature: "✨", change: "🔧", decision: "🎯", correction: "⚠️" };
            const lines = [`## 搜索: "${query}" (${results.length} 条)\n`];
            for (const r of results) {
              lines.push(`- ${icons[r.type] || "📌"} **${r.title}**`);
              lines.push(`  \`${(r.created_at || "").slice(0, 16)}\` | ${r.type} | ${r.tool_name || ""}`);
              if (r.summary) lines.push(`  ${r.summary.slice(0, 150)}`);
              lines.push("");
            }
            return { text: lines.join("\n") };
          }
          case "recent": {
            const n = parseInt(rest[0]) || 10;
            resp = await workerPost(host, port, "/recent",
              { limit: n, plugin_config: pluginConfigSnapshot() }, logger);
            if (!resp) return { text: "Worker unavailable." };
            const results = resp.results || [];
            if (!results.length) return { text: "暂无观察记录。" };
            const icons = { discovery: "🔵", insight: "💡", bugfix: "🐛",
              feature: "✨", change: "🔧", decision: "🎯", correction: "⚠️" };
            const lines = [`## 最近 ${results.length} 条观察\n`];
            for (const r of results) {
              lines.push(`- ${icons[r.type] || "📌"} **${r.title}**`);
              lines.push(`  \`${(r.created_at || "").slice(0, 16)}\` | ${r.type} | ${r.tool_name || ""}`);
              if (r.summary) lines.push(`  ${r.summary.slice(0, 200)}`);
              lines.push("");
            }
            return { text: lines.join("\n") };
          }
          case "stats": {
            resp = await workerPost(host, port, "/stats",
              { plugin_config: pluginConfigSnapshot() }, logger);
            if (!resp) return { text: "Worker unavailable." };
            const orig = resp.tokens_original || 0;
            const comp = resp.tokens_compressed || 0;
            const pct = orig ? Math.round((orig - comp) / orig * 100) : 0;
            const lines = [
              "## Watchdog-Lite 统计\n",
              "| 指标 | 值 |",
              "|------|-----|",
              `| 总观察数 | ${resp.total} |`,
              `| 原始 tokens | ${orig.toLocaleString()} |`,
              `| 压缩后 tokens | ${comp.toLocaleString()} |`,
              `| 节省 tokens | ${(orig - comp).toLocaleString()} (${pct}%) |`,
              "",
              "### 按类型分布\n",
            ];
            for (const r of (resp.by_type || [])) {
              lines.push(`- ${r.type}: ${r.n}`);
            }
            return { text: lines.join("\n") };
          }
          case "clear": {
            if (!rest.includes("--yes") && !rest.includes("-y")) {
              return { text: "⚠️ 此操作将清空所有观察记录。确认请执行: `/watchdog clear --yes`" };
            }
            resp = await workerPost(host, port, "/clear", {}, logger);
            return { text: resp ? "✅ 所有观察记录已清空。" : "Worker unavailable." };
          }
          case "config": {
            resp = await workerPost(host, port, "/config",
              { plugin_config: pluginConfigSnapshot() }, logger);
            if (!resp) return { text: "Worker unavailable." };
            return { text: "```json\n" + JSON.stringify(resp, null, 2) + "\n```" };
          }
          default:
            return { text: "用法: /watchdog search|recent|stats|clear|config" };
        }
      } catch (err) {
        return { text: `Watchdog-Lite 错误: ${err.message}` };
      }
    },
  });

  logger.info(`[watchdog-lite] Plugin loaded (v3.3) — waiting for gateway_start or hot-load timeout`);
}

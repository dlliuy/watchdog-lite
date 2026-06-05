/**
 * Watchdog-Lite OpenClaw Plugin (v4.0)
 *
 * 两阶段架构:
 *   Phase 1 (实时): llm_input/llm_output/tool_result_persist → 原文直存 SQLite
 *   Phase 2 (离线): agent_end → /sessions/analyze → LLM 批量分析
 */

import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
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
  fetch(workerUrl(host, port, path), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(60000),  // 60s: 离线分析可能较慢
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

function simpleHash(text) {
  return createHash("sha256").update(text).digest("hex").slice(0, 16);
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
  return proc;
}

async function checkWorkerHealth(host, port) {
  try {
    const resp = await fetch(workerUrl(host, port, "/health"), {
      signal: AbortSignal.timeout(2000),
    });
    if (resp.ok) return await resp.json();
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

  // ── 去重缓存: sessionId:contentHash → true ──────────
  /** @type {Map<string, Set<string>>} */
  const seenHashes = new Map();

  function isDuplicate(sessionId, hash) {
    if (!sessionId || !hash) return false;
    let set = seenHashes.get(sessionId);
    if (!set) {
      set = new Set();
      seenHashes.set(sessionId, set);
      // 限制缓存大小
      if (seenHashes.size > 50) {
        const firstKey = seenHashes.keys().next().value;
        seenHashes.delete(firstKey);
      }
    }
    if (set.has(hash)) return true;
    set.add(hash);
    return false;
  }

  function clearSessionHashes(sessionId) {
    seenHashes.delete(sessionId);
  }

  // ── Worker 启动 ────────────────────────────────────

  async function ensureWorkerRunning(timeoutMs = WORKER_START_TIMEOUT) {
    if (workerReady) return true;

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

      workerProc.on("exit", (code) => {
        if (code !== 0 && code !== null && gatewayStarted) {
          logger.warn(`[watchdog-lite] Worker crashed (code=${code}), restarting in 5s...`);
          workerReady = false;
          workerProc = null;
          setTimeout(() => {
            ensureWorkerRunning().catch(err => {
              logger.warn(`[watchdog-lite] Worker restart failed: ${err.message}`);
            });
          }, 5000);
        } else {
          logger.info(`[watchdog-lite] Worker exited (code=${code})`);
          workerReady = false;
          workerProc = null;
        }
      });

      const start = Date.now();
      while (Date.now() - start < timeoutMs) {
        const health = await checkWorkerHealth(host, port);
        if (health) {
          workerReady = true;
          logger.info(`[watchdog-lite] Worker ready on ${host}:${port} (${health.observations || 0} obs)`);

          const cfg = pluginCfg || {};
          if (!cfg.llmApiKey && !process.env.WATCHDOG_LLM_API_KEY) {
            logger.warn("[watchdog-lite] ⚠️  LLM API Key 未配置，离线分析不可用 (实时捕获正常)。" +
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
          if (workerProc && !workerProc.killed) workerProc.kill("SIGKILL");
          resolve(true);
        }, 5000);
        workerProc.on("exit", () => { clearTimeout(t); resolve(true); });
      });
      workerReady = false;
      workerProc = null;
    }
  });

  // ── 热加载 ──────────────────────────────────────────

  setTimeout(() => {
    if (!gatewayStarted && !workerReady && !workerStarting) {
      logger.info("[watchdog-lite] No gateway_start within 2s — hot-load, starting Worker");
      ensureWorkerRunning().catch(err => {
        logger.warn(`[watchdog-lite] Hot-load Worker start failed: ${err.message}`);
      });
    }
  }, 2000);

  // ── 辅助 ────────────────────────────────────────────

  function pluginConfigSnapshot() {
    const cfg = {};
    for (const k of ["llmApiUrl", "llmApiKey", "llmModel", "maxObservations", "enabled"]) {
      if (pluginCfg[k] !== undefined) cfg[k] = pluginCfg[k];
    }
    return cfg;
  }

  // ──────────────────────────────────────────────────────
  //  Phase 1: 实时捕获 (无 LLM)
  // ──────────────────────────────────────────────────────

  // ── llm_input: 捕获用户输入原文 ─────────────────────

  // 噪音前缀 (钉钉/企业微信等平台注入的元数据头)
  const INPUT_NOISE_PREFIXES = [
    /^Conversation info \(untrusted metadata\):\s*json\s*\{[\s\S]*?\}\s*/,
    /^Conversation info \(trusted metadata\):\s*json\s*\{[\s\S]*?\}\s*/,
    /^## Conversation Info\n[\s\S]*?(?=\n[^#\n]|\n##|\n```|$)/,
    /^Conversation info \(untrusted metadata\):\s*\{[\s\S]*?\}\s*/,
    /^Conversation info \(trusted metadata\):\s*\{[\s\S]*?\}\s*/,
  ];

  function cleanNoisePrefix(prompt) {
    if (!prompt || typeof prompt !== "string") return "";
    let cleaned = prompt;
    for (const re of INPUT_NOISE_PREFIXES) {
      cleaned = cleaned.replace(re, "").trim();
    }
    return cleaned;
  }

  api.on("llm_input", (_event, ctx) => {
    if (!workerReady) return;

    const rawPrompt = _event.prompt;
    const prompt = cleanNoisePrefix(rawPrompt);
    if (prompt.length < 5) return;  // "查数据"=3字,"帮我查数据"=5字

    const sessionId = ctx.sessionKey || "";
    const hash = simpleHash(prompt);
    if (isDuplicate(sessionId, hash)) return;

    workerPostBg(host, port, "/observations/capture", {
      type: "turn_user",
      session_id: sessionId,
      content: prompt,
      content_hash: hash,
      metadata: {
        source: "llm_input",
        input_length: prompt.length,
        images_count: _event.imagesCount || 0,
      },
    }, logger);
  });

  // ── llm_output: 捕获助手回复原文 ────────────────────

  api.on("llm_output", (_event, ctx) => {
    if (!workerReady) return;

    const text = _event.assistantTexts;
    if (!text || typeof text !== "string" || text.length < 20) return;

    const sessionId = _event.sessionId || ctx.sessionKey || "";
    const hash = simpleHash(text);
    if (isDuplicate(sessionId, hash)) return;

    workerPostBg(host, port, "/observations/capture", {
      type: "turn_assistant",
      session_id: sessionId,
      content: text,
      content_hash: hash,
      metadata: {
        source: "llm_output",
        provider: _event.provider,
        model: _event.model,
        usage: _event.usage || {},
        response_length: text.length,
      },
    }, logger);
  });

  // ── tool_result_persist: 规则引擎捕获工具输出 ───────

  api.on("tool_result_persist", (event, ctx) => {
    if (!workerReady) return;
    const toolName = event.toolName;
    if (!toolName) return;

    // 黑名单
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

  // ──────────────────────────────────────────────────────
  //  agent_end: 汇总 + 触发 Phase 2 LLM 分析
  // ──────────────────────────────────────────────────────

  api.on("agent_end", async (event, ctx) => {
    if (!workerReady) return;

    const sessionId = ctx.sessionKey || "";
    const finalMessages = event.messages || [];
    const successState = event.successState || "unknown";

    // 统计
    let userCount = 0, assistantCount = 0, toolCount = 0;
    for (const msg of finalMessages) {
      if (msg.role === "user") userCount++;
      else if (msg.role === "assistant") assistantCount++;
      else if (msg.role === "tool" || msg.type === "tool_result") toolCount++;
    }

    logger.info(`[watchdog-lite] agent_end: session summary (${finalMessages.length} msgs, ${successState})`);

    // 1. 存 session_summary
    workerPostBg(host, port, "/observations/capture", {
      type: "session_summary",
      session_id: sessionId,
      content: JSON.stringify({
        message_count: finalMessages.length,
        user_msg_count: userCount,
        assistant_msg_count: assistantCount,
        tool_call_count: toolCount,
        success_state: successState,
        duration_ms: event.durationMs || 0,
      }),
      metadata: {
        session_end: true,
        success_state: successState,
        run_id: event.runId || "",
      },
    }, logger);

    // 2. 触发 dedup
    workerPostBg(host, port, "/observations/dedup", {
      session_id: sessionId,
    }, logger);

    // 3. 触发 Phase 2: LLM 离线分析 (fire & forget)
    workerPostBg(host, port, "/sessions/analyze", {
      session_id: sessionId,
      plugin_config: pluginConfigSnapshot(),
    }, logger);

    // 4. 清理内存去重缓存
    clearSessionHashes(sessionId);
  });

  // ── before_prompt_build ─────────────────────────────

  api.on("before_prompt_build", async (_event, ctx) => {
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
        // 自动触发 Phase 2: agent_end hook 可能因注册时序竞争被漏掉
        // (OpenClaw Issue #5513)，这里作为兜底自动检查未分析 session
        workerPostBg(host, port, "/sessions/auto-analyze", {
          plugin_config: pluginConfigSnapshot(),
        }, logger);
        return { appendSystemContext: resp.context };
      }
    } catch (err) {
      logger.warn(`[watchdog-lite] Context inject failed: ${err.message}`);
    }
  });

  // ── /watchdog 命令 ──────────────────────────────────

  api.registerCommand({
    name: "watchdog",
    description: "Watchdog-Lite: search|recent|stats|analyze|sessions|clear|config",
    acceptsArgs: true,
    handler: async (ctx) => {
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
            const icons = {
              discovery: "🔵", insight: "💡", bugfix: "🐛",
              feature: "✨", change: "🔧", decision: "🎯", correction: "⚠️",
              session_summary: "📝", turn_user: "💬", turn_assistant: "🤖",
              tool_exec: "🔧",
            };
            const lines = [`## 搜索: "${query}" (${results.length} 条)\n`];
            for (const r of results) {
              const title = r.title || (r.content || "").slice(0, 80);
              lines.push(`- ${icons[r.type] || "📌"} **${title}**`);
              lines.push(`  \`${(r.created_at || "").slice(0, 16)}\` | ${r.type} | ${r.tool_name || ""}`);
              const summary = r.summary || "";
              if (summary) lines.push(`  ${summary.slice(0, 150)}`);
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
            const icons = {
              discovery: "🔵", insight: "💡", bugfix: "🐛",
              feature: "✨", change: "🔧", decision: "🎯", correction: "⚠️",
              session_summary: "📝", turn_user: "💬", turn_assistant: "🤖",
              tool_exec: "🔧",
            };
            const lines = [`## 最近 ${results.length} 条观察\n`];
            for (const r of results) {
              const title = r.title || (r.content || "").slice(0, 80);
              lines.push(`- ${icons[r.type] || "📌"} **${title}**`);
              lines.push(`  \`${(r.created_at || "").slice(0, 16)}\` | ${r.type} | ${r.tool_name || ""}`);
              const summary = r.summary || (r.content || "").slice(0, 200);
              if (summary && summary !== title) lines.push(`  ${summary.slice(0, 200)}`);
              lines.push("");
            }
            return { text: lines.join("\n") };
          }
          case "analyze": {
            // 手动触发 Phase 2 分析: /watchdog analyze [session_id]
            const sid = rest[0] || (ctx.sessionKey || "");
            if (!sid) {
              // 列出可用 session
              resp = await workerPost(host, port, "/sessions",
                { limit: 5 }, logger);
              if (!resp?.sessions?.length) return { text: "暂无可用 session。请指定: /watchdog analyze <session_id>" };
              const lines = ["## 最近 Session (请选一个分析)\n", "```"];
              for (const s of resp.sessions) {
                lines.push(`${s.session_id.slice(-12)}  obs:${s.obs_count}  analyzed:${s.analyzed_count}  last:${(s.last_active || "").slice(0, 16)}`);
              }
              lines.push("```\n用法: `/watchdog analyze <session_id>`");
              return { text: lines.join("\n") };
            }
            resp = await workerPost(host, port, "/sessions/analyze",
              { session_id: sid, plugin_config: pluginConfigSnapshot() }, logger, 60000);
            if (!resp) return { text: "Worker unavailable." };
            if (resp.analyzed) {
              return { text: `✅ Phase 2 分析完成，生成 ${resp.insights_count} 条洞察。` };
            }
            return { text: `⚠️ 未执行分析: ${resp.reason || "未知原因"}` };
          }
          case "sessions": {
            const n = parseInt(rest[0]) || 10;
            resp = await workerPost(host, port, "/sessions",
              { limit: n }, logger);
            if (!resp?.sessions?.length) return { text: "暂无 session 记录。" };
            const lines = ["## 最近 Session\n", "| Session ID | 观测数 | 已分析 | 最后活跃 |", "|-----------|-------|--------|---------|"];
            for (const s of resp.sessions) {
              const sid = (s.session_id || "").slice(-16);
              lines.push(`| \`${sid}\` | ${s.obs_count} | ${s.analyzed_count || 0} | ${(s.last_active || "").slice(0, 16)} |`);
            }
            lines.push("\n用法: `/watchdog analyze <session_id>`");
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
            return { text: "用法: /watchdog search|recent|stats|analyze|sessions|clear|config" };
        }
      } catch (err) {
        return { text: `Watchdog-Lite 错误: ${err.message}` };
      }
    },
  });

  logger.info("[watchdog-lite] Plugin loaded (v4.0) — Phase 1 (capture) + Phase 2 (LLM analysis)");
}

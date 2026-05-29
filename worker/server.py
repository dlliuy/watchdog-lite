#!/usr/bin/env python3
"""Watchdog-Lite Worker — 常驻 HTTP 服务（Flask），供 OpenClaw Plugin 调用."""

import json
import logging
import os
import sys
import time
from datetime import datetime

from flask import Flask, jsonify, request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from db import MemoryDB, load_config
from compressor import compress, extract_files, count_tokens

app = Flask(__name__)
app.logger.setLevel(logging.INFO)

# ── 初始化 ──────────────────────────────────────────────

_config = None
_db = None
_start_time = time.time()


def build_config(plugin_config=None):
    """合并插件配置(configSchema) + config.json + 环境变量."""
    cfg = load_config(plugin_config)
    return cfg


def get_db():
    global _db
    if _db is None:
        cfg = load_config()
        _db = MemoryDB(cfg.get("db_path", "~/.watchdog-lite/memory.db"))
    return _db


# ── Health ──────────────────────────────────────────────

@app.route("/health", methods=["GET"])
def health():
    db = get_db()
    stats = db.stats()
    return jsonify({
        "status": "ok",
        "observations": stats["total"],
        "tokens_saved": stats["tokens_original"] - stats["tokens_compressed"],
        "uptime": round(time.time() - _start_time),
    })


# ── before_prompt_build ─────────────────────────────────

@app.route("/context/inject", methods=["POST"])
def context_inject():
    data = request.get_json(silent=True) or {}
    cfg = build_config(data.get("plugin_config"))

    hook_cfg = cfg.get("hooks", {}).get("before_prompt_build", {})
    if not hook_cfg.get("enabled", True):
        return jsonify({"context": ""})

    max_obs = hook_cfg.get("max_observations", 20)
    max_tokens = hook_cfg.get("max_tokens", 2000)
    days_lookback = hook_cfg.get("days_lookback", 7)
    types_include = hook_cfg.get("types_include") or None
    project = hook_cfg.get("project_filter") or None

    db = get_db()
    observations = db.get_recent(
        limit=max_obs, types=types_include,
        project=project, days_lookback=days_lookback,
    )

    if not observations:
        return jsonify({"context": ""})

    context = _format_observations(observations, max_tokens)
    app.logger.info("Injecting %d observations (%d chars)",
                    len(observations), len(context))
    return jsonify({"context": context})


def _format_observations(observations, max_tokens=2000):
    grouped = {}
    type_icons = {
        "discovery": "🔵", "insight": "💡", "bugfix": "🐛",
        "feature": "✨", "change": "🔧", "decision": "🎯", "correction": "⚠️",
    }
    type_names = {
        "discovery": "Discovery", "insight": "Insight", "bugfix": "Bugfix",
        "feature": "Feature", "change": "Change", "decision": "Decision",
        "correction": "Correction",
    }
    for obs in observations:
        t = obs.get("type", "discovery")
        grouped.setdefault(t, []).append(obs)

    lines = ["## 📚 Recent Context (Last 7 days)", ""]
    total_tokens = 0
    total_count = 0

    for t in ["bugfix", "insight", "decision", "discovery", "feature", "change", "correction"]:
        if t not in grouped:
            continue
        items = grouped[t]
        icon = type_icons.get(t, "📌")
        name = type_names.get(t, t)
        lines.append(f"### {icon} {name} ({len(items)})")
        for obs in items:
            created = obs.get("created_at", "")[:16]
            lines.append(f"- [{created}] {obs.get('title', '(untitled)')}")
            total_tokens += 30
            total_count += 1
            if total_tokens >= max_tokens:
                break
        lines.append("")
        if total_tokens >= max_tokens:
            break

    tokens_orig = sum(obs.get("tokens_original", 0) for obs in observations[:total_count])
    lines.append("---")
    lines.append(f"📊 Stats: {total_count} observations | "
                 f"{tokens_orig} tokens original → {total_tokens} tokens injected")
    saved = tokens_orig - total_count * 50
    if saved > 0:
        lines[-1] += f" | ~{saved} tokens saved ({int(saved / max(1, tokens_orig) * 100)}%)"
    return "\n".join(lines)


# ── tool_result_persist ──────────────────────────────────

@app.route("/observations/capture", methods=["POST"])
def observations_capture():
    data = request.get_json(silent=True) or {}
    cfg = build_config(data.get("plugin_config"))

    hook_cfg = cfg.get("hooks", {}).get("tool_result_persist", {})
    if not hook_cfg.get("enabled", True):
        return jsonify({"captured": False, "reason": "disabled"})

    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input", {})
    tool_output = data.get("tool_output", "")
    session_id = data.get("session_id", "")
    project = data.get("project", "")

    if not tool_name:
        return jsonify({"captured": False, "reason": "no tool_name"})

    tools_include = hook_cfg.get("tools_include", ["read", "write", "edit", "exec"])
    if tool_name not in tools_include:
        return jsonify({"captured": False, "reason": "tool not in include list"})

    output_str = str(tool_output) if tool_output else ""
    min_len = hook_cfg.get("min_output_length", 100)
    if len(output_str) < min_len:
        return jsonify({"captured": False, "reason": "output too short"})

    skip_patterns = hook_cfg.get("skip_patterns", [])
    for pattern in skip_patterns:
        if pattern.lower() in output_str.lower():
            return jsonify({"captured": False, "reason": f"matched skip: {pattern}"})

    # 修复: 添加 try-catch 处理 LLM 调用异常
    try:
        compressed = compress(tool_name, tool_input, output_str,
                              context={"session_id": session_id}, config=cfg)
    except Exception as e:
        app.logger.error("Compression failed: %s", e)
        # 降级到简单截断压缩
        compressed = _fallback_compress(tool_name, tool_output, output_str)
    
    if compressed is None:
        return jsonify({"captured": False, "reason": "compression returned None"})

    files_read = compressed.get("files_read") or extract_files(
        tool_input, output_str, tool_name)

    db = get_db()
    obs_id = db.add_observation(
        session_id=session_id,
        project=project or None,
        type_=compressed.get("type", "discovery"),
        title=compressed.get("title", f"{tool_name}: {output_str[:50]}"),
        summary=compressed.get("summary", output_str[:200]),
        details=output_str[:5000] if len(output_str) > 200 else None,
        tool_name=tool_name,
        files_read=files_read,
        files_modified=compressed.get("files_modified", []),
        tokens_original=count_tokens(output_str),
        tokens_compressed=count_tokens(compressed.get("summary", "")),
    )

    retention = cfg.get("retention", {})
    if retention.get("auto_cleanup"):
        db.cleanup_old(retention.get("days_retention", 90))

    app.logger.info("Observation #%d captured: tool=%s type=%s",
                    obs_id, tool_name, compressed.get("type"))
    return jsonify({"captured": True, "id": obs_id, "type": compressed.get("type")})


def _fallback_compress(tool_name, tool_output, output_str):
    """降级压缩: 当 LLM 不可用时使用简单截断."""
    return {
        "type": "discovery",
        "title": f"{tool_name}: {output_str[:50]}",
        "summary": output_str[:200],
        "files_read": [],
        "files_modified": [],
    }


# ── /watchdog 命令端点 ──────────────────────────────────

@app.route("/search", methods=["POST"])
def search():
    data = request.get_json(silent=True) or {}
    query = data.get("query", "")
    limit = data.get("limit", 10)
    if not query:
        return jsonify({"results": []})
    db = get_db()
    return jsonify({"results": db.search(query, limit)})


@app.route("/recent", methods=["POST"])
def recent():
    data = request.get_json(silent=True) or {}
    limit = data.get("limit", 10)
    cfg = build_config(data.get("plugin_config"))
    db = get_db()
    return jsonify({"results": db.get_recent(limit=limit)})


@app.route("/stats", methods=["POST"])
def stats():
    db = get_db()
    return jsonify(db.stats())


@app.route("/clear", methods=["POST"])
def clear():
    db = get_db()
    db.delete_all()
    return jsonify({"ok": True})


@app.route("/config", methods=["POST"])
def config_view():
    """返回合并后的完整配置 (api_key 脱敏)."""
    data = request.get_json(silent=True) or {}
    cfg = build_config(data.get("plugin_config"))
    safe = json.loads(json.dumps(cfg))
    key = safe.get("llm", {}).get("api_key", "")
    if key and len(key) > 12:
        safe["llm"]["api_key"] = key[:8] + "..." + key[-4:]
    return jsonify(safe)


# ── 启动 ─────────────────────────────────────────────────

def main():
    port = int(os.getenv("WATCHDOG_WORKER_PORT", "37779"))
    host = os.getenv("WATCHDOG_WORKER_HOST", "127.0.0.1")
    api_key = os.getenv("WATCHDOG_LLM_API_KEY", "")
    config_path = os.path.expanduser("~/.watchdog-lite/config.json")

    print(f"[watchdog-lite] Worker starting on {host}:{port}")
    print(f"[watchdog-lite] Config: {config_path}")
    if not api_key:
        print("[watchdog-lite] ⚠️  LLM API Key 未配置，将使用截断压缩。")
    else:
        print(f"[watchdog-lite] LLM configured: model={os.getenv('WATCHDOG_LLM_MODEL', 'gpt-4o-mini')}")

    app.run(host=host, port=port, debug=False)


if __name__ == "__main__":
    main()

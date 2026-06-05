#!/usr/bin/env python3
"""Watchdog-Lite Worker v4.0 — 两阶段架构: 实时捕获(无LLM) + 离线分析(LLM).

Phase 1 (实时): llm_input/llm_output/tool_result_persist → 原文直存 SQLite
Phase 2 (离线): agent_end → POST /sessions/analyze → LLM 批量分析 → 结构化洞察
"""

import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from fnmatch import fnmatch

from flask import Flask, jsonify, request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from db import MemoryDB, load_config
from compressor import (
    count_tokens as _count_tokens,
    extract_files,
    _parse_json_response,
)

app = Flask(__name__)
app.logger.setLevel(logging.INFO)

_db = None
_start_time = time.time()

# ── 规则引擎 ────────────────────────────────────────────

def should_capture(tool_name, output_str, config):
    """规则引擎: 决定是否捕获工具输出 (纯本地，无 LLM).

    只做"存/不存"二元判断，不做分类/摘要/语义分析。
    """
    hook_cfg = config.get("hooks", {}).get("tool_result_persist", {})

    # 1. always_exclude 优先
    for pattern in hook_cfg.get("always_exclude", [
        "bash:ls", "bash:cat", "bash:echo", "bash:pwd",
        "bash:cd", "bash:date", "bash:which", "bash:whoami",
    ]):
        if fnmatch(tool_name, pattern):
            return False

    # 2. always_include
    for pattern in hook_cfg.get("always_include", [
        "write", "edit", "bash:git?commit*", "bash:git?push*",
        "bash:npm?install*", "bash:pip?install*",
    ]):
        if fnmatch(tool_name, pattern):
            return True

    # 3. 长度阈值
    min_len = hook_cfg.get("min_output_length", 100)
    if len(output_str) >= min_len:
        return True

    # 4. 关键词匹配
    keyword_pattern = hook_cfg.get("keyword_patterns",
        r"error|exception|fail|traceback|panic|denied|permission denied")
    if keyword_pattern and re.search(keyword_pattern, output_str, re.IGNORECASE):
        return True

    # 5. 包含代码块
    if "```" in output_str:
        return True

    return False


# 平台元数据头部前缀 (钉钉/企微/微信等)
# 支持格式: "Header:\n```json\n{...}\n```" 或 "Header: json {...}"
_PLATFORM_META_HEADERS = [
    "Conversation info (untrusted metadata):",
    "Conversation info (trusted metadata):",
    "Conversation Info (untrusted metadata):",
    "Conversation Info (trusted metadata):",
    "Sender (untrusted metadata):",
    "Sender (trusted metadata):",
]

# 纯噪音消息 (剥离后无意义内容)
_PURE_NOISE_PATTERNS = [
    re.compile(r'^\[OpenClaw heartbeat poll\]\s*$'),
    re.compile(r'^chat_id:\s*\S+\s*$'),
    re.compile(r'^sender_id:\s*\S+\s*$'),
]


def _strip_platform_metadata(text):
    """剥离钉钉/企微/微信等平台注入的会话元数据前缀.

    处理两种格式:
    1. 行内 JSON: "Header: json {...}\\n\\n实际消息"
    2. 代码块 JSON: "Header:\\n```json\\n{...}\\n```\\n\\n实际消息"

    返回剥离后的真实消息文本。纯噪音返回空字符串.
    """
    if not isinstance(text, str):
        return text

    for pat in _PURE_NOISE_PATTERNS:
        if pat.match(text):
            return ""

    for header in _PLATFORM_META_HEADERS:
        idx = text.find(header)
        if idx != 0:
            continue

        # 跳过 header 和空白
        pos = len(header)
        while pos < len(text) and text[pos] in (' ', '\t', '\n', '\r'):
            pos += 1

        rest = text[pos:]

        # 跳过可能的代码块起始符 ```json 或 ```
        code_fence = False
        if rest.startswith('```'):
            code_fence = True
            fence_end = rest.find('\n')
            if fence_end >= 0:
                rest = rest[fence_end + 1:]
            else:
                rest = rest[3:]

        # 括号计数找 JSON 对象
        brace_start = rest.find('{')
        if brace_start < 0:
            # 没有 JSON 对象 — 剥离整个 header 行
            text = rest.strip()
            break

        depth = 0
        brace_end = -1
        for i, ch in enumerate(rest[brace_start:], brace_start):
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    brace_end = i
                    break

        if brace_end < 0:
            text = rest.strip()
            break

        # 跳过 JSON 和后续的代码块结束符 ```
        tail = rest[brace_end + 1:]
        if code_fence:
            fence_idx = tail.find('```')
            if fence_idx >= 0:
                tail = tail[fence_idx + 3:]

        text = text[0:idx] + tail
        break
    else:
        # 没有匹配到任何 header，但可能有残留的 ``` 前缀
        if text.startswith('```'):
            text = text.lstrip('`').strip()

    # 清理残留的空白行和代码块标记
    return text.strip().lstrip('`').strip()


# ── 初始化 ──────────────────────────────────────────────

def build_config(plugin_config=None):
    return load_config(plugin_config)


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

    db = get_db()

    # LLM 分析结果优先
    analysis_types = ["insight", "decision", "discovery", "bugfix",
                      "feature", "change", "correction"]
    analyzed = db.get_recent(limit=max_obs, types=analysis_types,
                             days_lookback=days_lookback)

    # Session 摘要次之
    summaries = db.get_recent(limit=3, types=["session_summary"],
                              days_lookback=days_lookback)

    if not analyzed and not summaries:
        return jsonify({"context": ""})

    context = _format_observations(analyzed, summaries, max_tokens)
    app.logger.info("Injecting %d analyzed + %d summaries (%d chars)",
                    len(analyzed), len(summaries), len(context))
    return jsonify({"context": context})


def _format_observations(analyzed, summaries, max_tokens=2000):
    type_icons = {
        "discovery": "🔵", "insight": "💡", "bugfix": "🐛",
        "feature": "✨", "change": "🔧", "decision": "🎯",
        "correction": "⚠️", "session_summary": "📝",
        "turn_user": "💬", "turn_assistant": "🤖", "tool_exec": "🔧",
    }

    lines = []
    char_budget = max_tokens * 4

    # Session 摘要
    if summaries:
        lines.append("### 📝 近期 Session 摘要")
        for s in summaries:
            t = s.get("created_at", "")[:16]
            summary_text = s.get("summary", "") or s.get("content", "")[:200]
            lines.append(f"- [{t}] {summary_text}")
        lines.append("")

    # LLM 分析结果
    if analyzed:
        grouped = {}
        for o in analyzed:
            tp = o.get("type", "discovery")
            grouped.setdefault(tp, []).append(o)

        priority = ["bugfix", "insight", "decision", "discovery",
                    "feature", "change", "correction"]
        for tp in priority:
            if tp not in grouped:
                continue
            items = grouped[tp]
            icon = type_icons.get(tp, "📌")
            lines.append(f"### {icon} {tp.title()} ({len(items)})")
            for o in items:
                t = o.get("created_at", "")[:16]
                title = o.get("title", "") or o.get("content", "")[:80]
                lines.append(f"- [{t}] {title}")
            lines.append("")

    text = "\n".join(lines)
    if len(text) > char_budget:
        text = text[:char_budget]
    return text


# ── observations/capture: 统一捕获入口 ──────────────────

SKIP_TOOLS = {"memory_search", "memory_get", "memory_set", "memory_delete",
              "watchdog", "ListFiles", "Glob", "TodoRead", "TodoWrite"}


@app.route("/observations/capture", methods=["POST"])
def observations_capture():
    """统一捕获入口。

    支持新格式: { type, session_id, content, metadata }
    兼容旧格式: { tool_name, tool_input, tool_output, session_id, ... }
    """
    data = request.get_json(silent=True) or {}
    cfg = build_config(data.get("plugin_config"))
    hook_cfg = cfg.get("hooks", {}).get("tool_result_persist", {})

    obs_type = data.get("type", "")
    session_id = data.get("session_id", "")
    content = data.get("content", "")
    metadata = data.get("metadata", {})

    # ── 新格式: type + content (llm_input/llm_output/agent_end) ──
    if obs_type in ("turn_user", "turn_assistant", "tool_exec", "session_summary"):
        if not content or (isinstance(content, str) and len(content.strip()) < 5):
            return jsonify({"captured": False, "reason": "content too short"})

        # 剥离钉钉/企微/微信等平台注入的元数据前缀
        if isinstance(content, str):
            cleaned = _strip_platform_metadata(content)
            if len(cleaned.strip()) < 5:
                app.logger.info("Skipped platform metadata noise: len=%d header=%s...",
                               len(content), content[:60])
                return jsonify({"captured": False, "reason": "pure platform metadata"})
            if cleaned != content:
                app.logger.info("Stripped platform metadata: %d→%d chars",
                               len(content), len(cleaned))
            content = cleaned

        # content_hash 用于去重 (基于清洗后的内容)
        content_hash = data.get("content_hash") or ""
        if not content_hash and isinstance(content, str):
            import hashlib
            content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]

        metadata_str = metadata if isinstance(metadata, str) else json.dumps(
            metadata, ensure_ascii=False)

        # 兜底 title/summary: Phase 2 离线分析会覆盖，但未触发时保证可读
        content_str = content if isinstance(content, str) else str(content)
        fallback_title = content_str[:80].replace("\n", " ")
        fallback_summary = content_str[:200].replace("\n", " ")

        db = get_db()
        obs_id = db.add_observation(
            session_id=session_id,
            type_=obs_type,
            title=fallback_title,
            summary=fallback_summary,
            content=content,
            metadata_json=metadata_str,
            content_hash=content_hash,
        )

        if obs_type == "session_summary":
            db.dedup_session(session_id)

        app.logger.info("Observation #%d: type=%s session=%s len=%d",
                        obs_id, obs_type,
                        session_id[-8:] if session_id else "?",
                        len(content) if isinstance(content, str) else 0)
        return jsonify({"captured": True, "id": obs_id, "type": obs_type})

    # ── 旧格式: tool_name + tool_output (tool_result_persist) ──
    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input", {})
    tool_output = data.get("tool_output", "")
    project = data.get("project", "")

    if not tool_name:
        return jsonify({"captured": False, "reason": "no tool_name"})

    # 黑名单过滤
    if tool_name in SKIP_TOOLS or tool_name.startswith("memory_"):
        return jsonify({"captured": False, "reason": "tool in skip list"})

    output_str = str(tool_output) if tool_output else ""

    # 规则引擎判断
    if not should_capture(tool_name, output_str, cfg):
        return jsonify({"captured": False, "reason": "rule engine skip"})

    # 截断保护
    max_out = hook_cfg.get("max_output_snapshot", 10000)
    output_snapshot = output_str[:max_out]

    # 组装 metadata
    meta = {
        "tool_name": tool_name,
        "tool_input_snapshot": str(tool_input)[:500] if tool_input else "",
        "output_length": len(output_str),
    }

    # 提取文件列表
    files_read = extract_files(tool_input, output_str, tool_name)

    db = get_db()
    obs_id = db.add_observation(
        session_id=session_id,
        project=project or None,
        type_="tool_exec",
        title=f"{tool_name}: {output_str[:50].strip()}",
        content=output_snapshot,
        metadata_json=json.dumps(meta, ensure_ascii=False),
        tool_name=tool_name,
        files_read=files_read,
        tokens_original=_count_tokens(output_str),
        tokens_compressed=_count_tokens(output_snapshot),
    )

    retention = cfg.get("retention", {})
    if retention.get("auto_cleanup"):
        db.cleanup_old(retention.get("days_retention", 90))

    app.logger.info("Observation #%d: tool=%s len=%d",
                    obs_id, tool_name, len(output_str))
    return jsonify({"captured": True, "id": obs_id, "type": "tool_exec"})


# ── /observations/summarize: 保留兼容 ───────────────────

@app.route("/observations/summarize", methods=["POST"])
def observations_summarize():
    """agent_end 触发: 记录助手最终回复 (兼容接口，实际推荐直接用 /capture)."""
    data = request.get_json(silent=True) or {}
    session_id = data.get("session_id", "")
    project = data.get("project", "")
    last_msg = data.get("last_assistant_message", "")

    if not last_msg or len(last_msg.strip()) < 50:
        return jsonify({"summarized": False, "reason": "too short"})

    summary = last_msg.strip()[:500]
    first_line = ""
    for line in last_msg.strip().split("\n"):
        line = line.strip().lstrip("#*-•> ")
        if line:
            first_line = line[:80]
            break
    title = first_line or f"Session {session_id[-8:] if session_id else 'unknown'} 结束"

    db = get_db()
    obs_id = db.add_observation(
        session_id=session_id,
        project=project or None,
        type_="session_summary",
        title=title,
        summary=summary,
        content=last_msg.strip()[:4000],
        tool_name="agent_end",
        tokens_original=_count_tokens(last_msg),
        tokens_compressed=_count_tokens(summary),
    )

    app.logger.info("Session summary #%d: session=%s", obs_id,
                    session_id[-8:] if session_id else "?")
    return jsonify({"summarized": True, "id": obs_id})


# ── /observations/dedup: Session 级去重 ─────────────────

@app.route("/observations/dedup", methods=["POST"])
def observations_dedup():
    data = request.get_json(silent=True) or {}
    session_id = data.get("session_id", "")
    if not session_id:
        return jsonify({"ok": False, "reason": "no session_id"})
    db = get_db()
    removed = db.dedup_session(session_id)
    return jsonify({"ok": True, "removed": removed})


# ── /sessions/analyze: Phase 2 LLM 离线分析 ────────────

# 分析类型集合
ANALYSIS_TYPES = {"discovery", "insight", "bugfix", "feature",
                  "change", "decision", "correction"}

@app.route("/sessions", methods=["POST"])
def sessions_list():
    """列出最近有 observation 的 session_id."""
    data = request.get_json(silent=True) or {}
    limit = data.get("limit", 20)
    db = get_db()
    conn = db._connect()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("""
            SELECT session_id,
                   COUNT(*) AS obs_count,
                   MAX(created_at) AS last_active,
                   MIN(created_at) AS first_active,
                   SUM(CASE WHEN type IN ('discovery','insight','bugfix','feature','change','decision','correction') THEN 1 ELSE 0 END) AS analyzed_count
            FROM observations
            WHERE session_id != ''
            GROUP BY session_id
            ORDER BY MAX(created_at_epoch) DESC
            LIMIT ?
        """, (limit,)).fetchall()
        sessions = [dict(r) for r in rows]
        return jsonify({"sessions": sessions})
    finally:
        conn.close()


@app.route("/sessions/auto-analyze", methods=["POST"])
def sessions_auto_analyze():
    """自动分析: 找最近一个未分析的 session 并触发 Phase 2 分析.

    作为 agent_end hook 注册时序竞争 (OpenClaw Issue #5513) 的兜底方案.
    """
    data = request.get_json(silent=True) or {}
    cfg = build_config(data.get("plugin_config"))
    analysis_cfg = cfg.get("analysis", {})
    if not analysis_cfg.get("enabled", True):
        return jsonify({"analyzed": False, "reason": "analysis disabled"})

    db = get_db()
    conn = db._connect()
    conn.row_factory = sqlite3.Row
    try:
        # 找到有 raw observation 但没有分析结果的最近 session
        row = conn.execute("""
            SELECT o.session_id
            FROM observations o
            WHERE o.session_id != ''
              AND o.type IN ('turn_user', 'turn_assistant', 'tool_exec', 'session_summary')
              AND o.session_id NOT IN (
                  SELECT DISTINCT a.session_id FROM observations a
                  WHERE a.type IN ('discovery','insight','bugfix','feature','change','decision','correction')
              )
            GROUP BY o.session_id
            ORDER BY MAX(o.created_at_epoch) DESC
            LIMIT 1
        """).fetchone()
    finally:
        conn.close()

    if not row:
        return jsonify({"analyzed": False, "reason": "no unanalyzed sessions"})

    session_id = row["session_id"]

    # 复用 analyze 逻辑: 取 observation → 拼 context → 调 LLM → 写入
    raw_obs = db.get_by_session(session_id)
    if not raw_obs:
        return jsonify({"analyzed": False, "reason": "no observations"})

    context_text = _build_analysis_context(raw_obs)
    if len(context_text) < 50:
        return jsonify({"analyzed": False, "reason": "context too short"})

    try:
        insights = _analyze_with_llm(context_text, cfg)
    except Exception as e:
        app.logger.error("Auto-analyze LLM failed: %s", e)
        return jsonify({"analyzed": False, "reason": str(e)})

    if not insights:
        return jsonify({"analyzed": False, "reason": "no insights generated"})

    count = 0
    for ins in insights:
        if ins.get("type") == "skip":
            continue
        db.add_observation(
            session_id=session_id,
            type_=ins.get("type", "discovery"),
            title=ins.get("title", ""),
            summary=ins.get("summary", ""),
            content=json.dumps(ins, ensure_ascii=False),
            tokens_original=_count_tokens(context_text),
            tokens_compressed=_count_tokens(ins.get("summary", "")),
        )
        count += 1

    app.logger.info("Auto-analyze session %s: %d insights from %d raw obs",
                    session_id[-8:] if session_id else "?", count, len(raw_obs))
    return jsonify({"analyzed": True, "session_id": session_id, "insights_count": count})


ANALYSIS_SYSTEM_PROMPT = """你是一个会话分析助手。你会收到一个完整的 AI 编程会话记录，包括用户输入、助手回复和工具调用。

请分析这个会话，提取有价值的观察。每条观察应包含：

## 输出格式 (JSON ONLY)
{
  "observations": [
    {
      "type": "discovery|insight|bugfix|feature|change|decision|correction",
      "title": "一句话标题 (<60字)",
      "summary": "关键摘要 (<200字)，说清楚前因后果",
      "importance": "high|medium|low"
    }
  ]
}

## 类型说明
- discovery: 发现了什么 (文件结构、bug 位置、代码逻辑)
- insight: 有价值的洞见 (设计决策、技术权衡)
- bugfix: 修复了什么 bug (修改了哪里、为什么)
- feature: 新增了什么功能
- change: 做了什么变更
- decision: 做了什么决策
- correction: 纠正了什么错误

## 重要
- 每条 title + summary 要能独立理解 (未来搜索时只能看单条)
- 不需要对每条工具调用都生成观察，提取有长期价值的
- 如果无有价值信息，返回 {"observations": []}
- 只输出 JSON，不要包含其他文字"""


@app.route("/sessions/analyze", methods=["POST"])
def session_analyze():
    data = request.get_json(silent=True) or {}
    session_id = data.get("session_id", "")
    if not session_id:
        return jsonify({"analyzed": False, "reason": "no session_id"})

    cfg = build_config(data.get("plugin_config"))
    analysis_cfg = cfg.get("analysis", {})
    if not analysis_cfg.get("enabled", True):
        return jsonify({"analyzed": False, "reason": "analysis disabled"})

    db = get_db()

    # 取该 session 全部 observation
    raw_obs = db.get_by_session(session_id)
    if not raw_obs:
        return jsonify({"analyzed": False, "reason": "no observations"})

    # 检查是否已分析过
    existing = [o for o in raw_obs if o["type"] in ANALYSIS_TYPES]
    if existing:
        return jsonify({"analyzed": False, "reason": "already analyzed",
                        "existing_insights": len(existing)})

    # 拼分析上下文
    context_text = _build_analysis_context(raw_obs)
    if len(context_text) < 50:
        return jsonify({"analyzed": False, "reason": "context too short"})

    # 调 LLM
    try:
        insights = _analyze_with_llm(context_text, cfg)
    except Exception as e:
        app.logger.error("LLM analysis failed: %s", e)
        return jsonify({"analyzed": False, "reason": str(e)})

    if not insights:
        return jsonify({"analyzed": False, "reason": "no insights generated"})

    # 写入
    count = 0
    for ins in insights:
        if ins.get("type") == "skip":
            continue
        db.add_observation(
            session_id=session_id,
            type_=ins.get("type", "discovery"),
            title=ins.get("title", ""),
            summary=ins.get("summary", ""),
            content=json.dumps(ins, ensure_ascii=False),
            tokens_original=_count_tokens(context_text),
            tokens_compressed=_count_tokens(ins.get("summary", "")),
        )
        count += 1

    app.logger.info("Session %s analyzed: %d insights from %d raw obs",
                    session_id[-8:] if session_id else "?", count, len(raw_obs))
    return jsonify({"analyzed": True, "insights_count": count})


def _build_analysis_context(raw_obs):
    """将原始 observation 拼成 LLM 可理解的会话记录."""
    lines = []
    for obs in sorted(raw_obs, key=lambda o: o.get("created_at", "") or ""):
        t = obs["type"]
        content = obs.get("content", "") or obs.get("details", "") or ""
        if t == "turn_user":
            lines.append(f"## 用户输入\n{content}\n")
        elif t == "turn_assistant":
            lines.append(f"## 助手回复\n{content[:2000]}\n")
        elif t == "tool_exec":
            meta = _safe_parse_json(obs.get("metadata_json", "{}"))
            tool_name = meta.get("tool_name", "") if isinstance(meta, dict) else ""
            lines.append(f"## 工具调用: {tool_name}\n{content[:3000]}\n")
        elif t == "session_summary":
            lines.append(f"## Session 摘要\n{content}\n")
        elif t in ("discovery", "insight", "bugfix", "feature",
                    "change", "decision", "correction"):
            continue  # 跳过已有分析结果
        else:
            title = obs.get("title", "") or obs.get("summary", "")
            if title:
                lines.append(f"## {t}: {title}\n{content[:500]}\n")
    return "\n".join(lines)


def _safe_parse_json(s):
    try:
        return json.loads(s)
    except (json.JSONDecodeError, TypeError):
        return {}


def _analyze_with_llm(context_text, config):
    """调用 LLM 批量分析完整 session."""
    llm_cfg = config.get("llm", {})
    api_url = llm_cfg.get("api_url") or os.getenv("WATCHDOG_LLM_API_URL")
    api_key = llm_cfg.get("api_key") or os.getenv("WATCHDOG_LLM_API_KEY")

    if not api_url or not api_key:
        app.logger.info("No LLM API configured, skipping analysis")
        return []

    model = llm_cfg.get("model") or os.getenv("WATCHDOG_LLM_MODEL", "gpt-4o-mini")
    max_context = config.get("analysis", {}).get("max_context_chars", 12000)
    max_tokens = llm_cfg.get("max_tokens", 1000)
    temperature = llm_cfg.get("temperature", 0.3)
    timeout_val = llm_cfg.get("timeout", 30)
    retry_attempts = config.get("analysis", {}).get("retry_attempts", 2)

    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": ANALYSIS_SYSTEM_PROMPT},
            {"role": "user", "content": context_text[:max_context]},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode("utf-8")

    import urllib.request
    import urllib.error

    for attempt in range(retry_attempts):
        try:
            req = urllib.request.Request(
                api_url,
                data=payload,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout_val) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                content = result["choices"][0]["message"]["content"]
                parsed = _parse_json_response(content)
                if parsed and "observations" in parsed:
                    return parsed["observations"]
                app.logger.warning("LLM response parse failed: %s", content[:100])

        except Exception as e:
            if attempt < retry_attempts - 1:
                wait = 2 ** (attempt + 1)
                app.logger.warning("Analysis attempt %d failed: %s, retry in %ds",
                                   attempt + 1, e, wait)
                time.sleep(wait)
            else:
                app.logger.error("LLM analysis all retries failed: %s", e)

    return []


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
        print("[watchdog-lite] ⚠️  LLM API Key 未配置，离线分析不可用 (实时捕获正常)。")
    else:
        model = os.getenv("WATCHDOG_LLM_MODEL", "gpt-4o-mini")
        print(f"[watchdog-lite] LLM configured: model={model}")

    app.run(host=host, port=port, debug=False)


if __name__ == "__main__":
    main()

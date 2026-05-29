#!/usr/bin/env python3
"""Watchdog-Lite LLM 压缩器：调用任意 OpenAI 兼容 API 进行观察压缩."""

import json
import logging
import os
import re
import time

logger = logging.getLogger("watchdog-lite.compressor")

# ── 默认压缩 Prompt ──────────────────────────────────────

COMPRESSION_SYSTEM_PROMPT = """你是一个观察压缩助手。将工具调用记录压缩为简洁的结构化观察。

## 输出格式（JSON ONLY，不要包含其他文字）
{
  "type": "discovery|insight|bugfix|feature|change|decision|correction",
  "title": "一句话标题（<60字）",
  "summary": "摘要（<200字）",
  "files_read": ["文件路径列表"],
  "files_modified": ["修改的文件列表"]
}

## 规则
1. title 必须简洁，突出核心发现
2. summary 提取关键信息，省略细节
3. type 根据工具和上下文推断
4. 如果输出是错误或无意义，返回: {"type": "skip"}
5. 只输出 JSON，不要包含 markdown 代码块标记"""


def _build_user_prompt(tool_name, tool_input, tool_output, context=None):
    """构建压缩 prompt."""
    input_str = str(tool_input)[:500] if tool_input else "(none)"
    output_str = str(tool_output)[:3000] if tool_output else "(empty)"
    ctx_str = str(context)[:500] if context else "(none)"

    return f"""## 输入
- 工具名: {tool_name}
- 输入参数: {input_str}
- 输出结果: {output_str}
- 上下文: {ctx_str}

请生成观察记录（JSON only）。"""


def count_tokens(text):
    """估算 token 数。中文约 1.5 字符/token，英文约 4 字符/token."""
    if not text:
        return 0
    text = str(text)
    cjk_chars = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
    non_cjk = len(text) - cjk_chars
    return int(cjk_chars / 1.5 + non_cjk / 4)


def compress(tool_name, tool_input, tool_output, context=None, config=None):
    """调用 LLM 压缩工具调用结果.

    返回 dict 或 None（跳过）.
    """
    if config is None:
        try:
            from db import load_config
            config = load_config()
        except ImportError:
            pass

    llm_cfg = config.get("llm", {}) if config else {}

    api_url = llm_cfg.get("api_url") or os.getenv("WATCHDOG_LLM_API_URL")
    api_key = llm_cfg.get("api_key") or os.getenv("WATCHDOG_LLM_API_KEY")
    model = llm_cfg.get("model") or os.getenv("WATCHDOG_LLM_MODEL", "gpt-4o-mini")
    temperature = llm_cfg.get("temperature", 0.3)
    max_tokens = llm_cfg.get("max_tokens", 300)
    timeout_val = llm_cfg.get("timeout", 10)

    if not api_url or not api_key:
        logger.info("No LLM API configured, using fallback compression")
        return _fallback_compress(tool_name, tool_output)

    user_prompt = _build_user_prompt(tool_name, tool_input, tool_output, context)
    retry_delay = llm_cfg.get("retry_delay", 2) if config else 2

    for attempt in range(3):
        try:
            import urllib.request
            import urllib.error

            payload = json.dumps({
                "model": model,
                "messages": [
                    {"role": "system", "content": COMPRESSION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": temperature,
                "max_tokens": max_tokens,
            }).encode("utf-8")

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
            if parsed:
                if parsed.get("type") == "skip":
                    return None
                return parsed
            logger.warning("LLM response JSON parse failed, using fallback")
            return _fallback_compress(tool_name, tool_output)

        except Exception as e:
            wait = retry_delay * (2 ** attempt)  # 指数退避: 2s, 4s, 8s
            if attempt < 2:
                logger.warning("LLM API call failed (attempt %d/3): %s, retrying in %ds",
                              attempt + 1, e, wait)
                time.sleep(wait)
                continue
            logger.error("LLM API call failed all retries: %s", e)
            return _fallback_compress(tool_name, tool_output)

    return None


def _parse_json_response(content):
    """从 LLM 响应中提取 JSON."""
    content = content.strip()
    # 直接解析
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass
    # ```json ... ``` 代码块
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", content, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            pass
    # 提取 { ... } 块
    m = re.search(r"\{[^{}]*\}", content, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    return None


def _fallback_compress(tool_name, tool_output):
    """降级压缩：简单截断。与 capture 的 min_output_length(100) 对齐."""
    text = str(tool_output).strip() if tool_output else ""
    # 统一使用 100 字符阈值，与 min_output_length 保持一致
    if len(text) < 100:
        logger.debug("Fallback skip: output too short (%d chars)", len(text))
        return None
    return {
        "type": "discovery",
        "title": f"{tool_name}: {text[:50].strip()}...",
        "summary": text[:200].strip(),
        "files_read": [],
        "files_modified": [],
    }


def extract_files(tool_input, tool_output, tool_name=None):
    """从工具调用中提取文件路径."""
    files = set()

    all_text = f"{tool_input or ''} {tool_output or ''}"

    if tool_name in ("Read",):
        if tool_input and isinstance(tool_input, dict):
            fp = tool_input.get("file_path") or tool_input.get("filePath")
            if fp:
                files.add(fp)
        else:
            for m in re.finditer(r'file_path["\s:=]+["\']?([^\s"\'}\],]+)', all_text):
                files.add(m.group(1))

    if tool_name in ("Write", "Edit"):
        if tool_input and isinstance(tool_input, dict):
            fp = tool_input.get("file_path") or tool_input.get("filePath")
            if fp:
                files.add(fp)
        else:
            for m in re.finditer(r'file_path["\s:=]+["\']?([^\s"\'}\],]+)', all_text):
                files.add(m.group(1))

    # 通用路径模式
    for m in re.finditer(r'(/[^\s,;]+\.(?:py|js|ts|json|yaml|yml|md|txt|sh|sql|html|css|xml))', all_text):
        files.add(m.group(1))

    return list(files)[:20]

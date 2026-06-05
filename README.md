# Watchdog-Lite

![version](https://img.shields.io/badge/version-4.0-blue)
![python](https://img.shields.io/badge/python-3.9%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)
![openclaw](https://img.shields.io/badge/openclaw-plugin-purple)

**轻量级跨会话记忆插件 for OpenClaw**

两阶段架构: 实时捕获原文 (零延迟) + Session 结束后 LLM 离线分析。让你的 AI 助手记住每一次交互。

---

## Quick Start (5 分钟上手)

```bash
# 1. 安装插件
cd ~/.openclaw/extensions
git clone https://github.com/dlliuy/watchdog-lite.git

# 2. 安装 Python 依赖
pip install -r watchdog-lite/worker/requirements.txt

# 3. 配置 API Key（可选，启用 Phase 2 离线分析）
# 方式 A: 环境变量
export WATCHDOG_LLM_API_KEY="your-api-key"

# 方式 B: 在 OpenClaw 配置中设置
# 编辑 ~/.openclaw/openclaw.json:
# "watchdog-lite": { "enabled": true, "config": { "llmApiKey": "your-api-key" } }

# 4. 重启 OpenClaw Gateway
openclaw gateway restart

# 5. 验证安装
/watchdog stats
```

> **不配 API Key 也能用**: Phase 1 实时捕获正常，只是跳过 Phase 2 LLM 分析。

---

## 架构: 两阶段

```
Phase 1 (实时, 零 LLM 延迟)          Phase 2 (离线, Session 结束后)
─────────────────────────────        ─────────────────────────────
llm_input  → 捕获用户输入原文          agent_end 触发
llm_output → 捕获助手回复原文              ↓
tool_result_persist → 规则引擎       /sessions/analyze
    ↓                                  ↓
POST /observations/capture          LLM 读取完整会话上下文
    ↓                                  ↓
SQLite (原文直存)                   生成结构化洞察 (7 种类型)
                                    → discovery / insight / bugfix
                                    → feature / change / decision
                                    → correction
```

---

## 功能特性

- **两阶段解耦**: 捕获零延迟 + 分析离线进行
- **全量捕获**: 用户输入、助手回复、工具调用原文全部存储
- **规则引擎**: fnmatch 黑白名单 + 关键词正则 + 代码块检测, 过滤噪音
- **内容去重**: SHA256 哈希, per-session 防重复
- **LLM 离线分析**: Session 结束后批量提取结构化洞察 (7 种类型)
- **CJK 全文搜索**: FTS5 + unicode61, 中文逐字索引
- **自动注入**: `before_prompt_build` 将最近观察到注入系统 prompt
- **交互命令**: `/watchdog search|recent|stats|analyze|sessions|clear|config`
- **自动迁移**: DB schema 自动升级, 旧数据无缝兼容

---

## 使用方法

```
/watchdog recent [n]        # 查看最近 n 条观察 (默认 10)
/watchdog search <关键词>    # 搜索 (支持中文)
/watchdog stats             # 统计信息
/watchdog analyze [session] # 手动触发 Phase 2 LLM 分析
/watchdog sessions          # 查看 session 列表
/watchdog config            # 查看当前配置
/watchdog clear --yes       # 清空所有记录
```

### 示例

```
用户: /watchdog search "SQLite"
结果:
## 搜索: "SQLite" (3 条)

- 🐛 **修复 SQLite 超时问题**
  `2026-06-05 14:30` | bugfix | read
  在 busy_timeout=15000 后问题解决...

- 💬 **帮我查一下 SQLite 数据库结构**
  `2026-06-05 14:25` | turn_user |
  帮我查一下 SQLite 数据库结构

用户: /watchdog stats
结果:
## Watchdog-Lite 统计

| 总观察数 | 156 |
| 按类型: |
| - turn_user: 45 |
| - turn_assistant: 38 |
| - tool_exec: 52 |
| - discovery: 12 |
| - insight: 9 |
```

---

## 配置文件

`~/.watchdog-lite/config.json` (首次运行自动生成):

```json
{
  "llm": {
    "api_url": "https://api.openai.com/v1/chat/completions",
    "api_key": "",
    "model": "gpt-4o-mini",
    "max_tokens": 1000
  },
  "analysis": {
    "enabled": true,
    "max_context_chars": 12000,
    "retry_attempts": 2
  },
  "hooks": {
    "before_prompt_build": {
      "enabled": true,
      "max_observations": 20,
      "days_lookback": 7
    },
    "tool_result_persist": {
      "enabled": true,
      "min_output_length": 100,
      "always_include": ["write", "edit", "bash:git?commit*", "bash:git?push*"],
      "always_exclude": ["bash:ls", "bash:cat", "bash:echo", "bash:pwd"],
      "keyword_patterns": "error|exception|fail|traceback|panic"
    }
  },
  "retention": {
    "max_observations": 50000,
    "days_retention": 90,
    "auto_cleanup": true
  }
}
```

---

## 文件结构

```
watchdog-lite/
├── index.js              # OpenClaw 插件入口 (JS)
├── openclaw.plugin.json  # 插件元数据
├── worker/               # Python Worker
│   ├── server.py         # Flask REST API (规则引擎 + Phase 2 LLM 分析)
│   ├── db.py             # SQLite + FTS5 (自动迁移 + CJK 搜索)
│   ├── compressor.py     # [废弃] v3.3 LLM 压缩, v4 不再使用
│   └── requirements.txt  # Python 依赖
└── plugin/skills/        # 前端 skill 资源
```

---

## 更新日志

### v4.0 (2026-06-05)
- 两阶段架构: Phase 1 实时捕获原文 + Phase 2 LLM 离线分析
- 新增 `llm_input`/`llm_output` hook: 捕获用户输入和助手回复
- 规则引擎替代 LLM 压缩机: fnmatch 黑白名单 + 关键词正则
- `agent_end` 触发 LLM 批量分析 (`/sessions/analyze`)
- 内容哈希去重: SHA256 per-session
- SQLite 自动迁移: content/metadata_json/content_hash 列
- `/watchdog analyze` / `/watchdog sessions` 命令

### v3.3 (2026-05-29)
- 修复 FTS 竞态条件
- 添加 SQL 注入防护
- 增强 LLM 调用错误处理

---

## 许可证

MIT License

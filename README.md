# Watchdog-Lite

![version](https://img.shields.io/badge/version-3.3-blue)
![python](https://img.shields.io/badge/python-3.9%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)
![openclaw](https://img.shields.io/badge/openclaw-plugin-purple)

**轻量级跨会话记忆插件 for OpenClaw**

自动捕获工具调用 → LLM 压缩 → SQLite 存储 → 智能注入。让你的 AI 助手"记住"每一次交互。

---

## 🚀 Quick Start（5 分钟上手）

```bash
# 1. 安装插件
cd ~/.openclaw/extensions
git clone https://github.com/dlliuy/watchdog-lite.git

# 2. 安装 Python 依赖
pip install -r watchdog-lite/worker/requirements.txt

# 3. 配置 API Key（任选一种方式）
# 方式 A: 环境变量
export WATCHDOG_LLM_API_KEY="your-api-key"

# 方式 B: 在 OpenClaw 配置中设置（推荐）
# 编辑 ~/.openclaw/openclaw.json，添加：
# "watchdog-lite": { "enabled": true, "config": { "llmApiKey": "your-api-key" } }

# 4. 重启 OpenClaw Gateway
openclaw gateway restart

# 5. 验证安装
/watchdog stats
```

---

## 🎯 适用场景

| 用户类型 | 使用场景 | 价值 |
|----------|----------|------|
| **📊 数据分析师** | 跨多个分析会话的上下文保持 | 自动记住数据探索历程 |
| **🔧 DevOps 工程师** | 部署历史 + 决策记录自动追踪 | 排障时快速回溯历史 |
| **💰 成本敏感用户** | Token 成本优化 | 平均节省 30-60% token |
| **🇨🇳 中文项目** | 中文技术文档/代码项目 | 原生 FTS5 中文搜索支持 |

### 使用前 vs 使用后

| 场景 | 使用前 | 使用后 |
|------|--------|--------|
| 新会话提问 | AI 不知道之前的讨论 | 自动注入相关上下文 |
| 查找历史决策 | 手动翻聊天记录 | `/watchdog search "决策关键词"` |
| Token 消耗 | 长输出直接传给 AI | 压缩后仅保留关键信息 |

---

## ✨ 功能特性

- 🔄 **自动捕获**：监听 `read`、`write`、`edit`、`exec` 工具调用，自动提取关键信息
- 🧠 **智能压缩**：使用 LLM（可选）或截断方式压缩输出，节省 token
- 🔍 **全文搜索**：支持中文 FTS5 全文搜索
- 📊 **统计追踪**：记录 token 节省量、观察数量、类型分布
- 🔌 **无缝集成**：通过 `before_prompt_build` hook 自动注入上下文
- 🖥️ **交互命令**：`/watchdog search|recent|stats|clear|config`

---

## 📦 安装

### 方法 1: 从 GitHub 克隆（推荐）

```bash
cd ~/.openclaw/extensions
git clone https://github.com/dlliuy/watchdog-lite.git
pip install -r watchdog-lite/worker/requirements.txt
openclaw gateway restart
```

### 方法 2: 配置 OpenClaw

在 `~/.openclaw/openclaw.json` 中添加：

```json
{
  "plugins": {
    "entries": {
      "watchdog-lite": {
        "enabled": true,
        "config": {
          "llmApiKey": "your-api-key-here",
          "llmApiUrl": "https://api.openai.com/v1/chat/completions",
          "llmModel": "gpt-4o-mini"
        }
      }
    }
  }
}
```

---

## ⚙️ 配置

配置文件位于 `~/.watchdog-lite/config.json`（首次运行自动生成）：

```json
{
  "llm": {
    "api_url": "https://api.openai.com/v1/chat/completions",
    "api_key": "",
    "model": "gpt-4o-mini",
    "max_tokens": 300
  },
  "hooks": {
    "before_prompt_build": {
      "enabled": true,
      "max_observations": 20,
      "days_lookback": 7
    },
    "tool_result_persist": {
      "enabled": true,
      "tools_include": ["read", "write", "edit", "exec"],
      "min_output_length": 100
    }
  }
}
```

### 配置项说明

| 配置项 | 说明 | 默认值 |
|--------|------|--------|
| `llm.api_url` | LLM API 地址（OpenAI 兼容） | OpenAI API |
| `llm.api_key` | LLM API Key | 从环境变量读取 |
| `llm.model` | 使用的模型 | `gpt-4o-mini` |
| `hooks.before_prompt_build.max_observations` | 每次注入最大条数 | 20 |
| `hooks.before_prompt_build.days_lookback` | 回溯天数 | 7 |
| `hooks.tool_result_persist.min_output_length` | 最小输出长度 | 100 |

### 环境变量

| 变量 | 说明 |
|------|------|
| `WATCHDOG_LLM_API_KEY` | LLM API Key（必填） |
| `WATCHDOG_LLM_API_URL` | LLM API 地址 |
| `WATCHDOG_LLM_MODEL` | 模型名称 |

---

## 🎯 使用方法

### 命令行

```
/watchdog recent [n]      # 查看最近 n 条观察（默认 10）
/watchdog search <关键词>  # 搜索观察记录（支持中文）
/watchdog stats           # 查看统计信息
/watchdog config          # 查看当前配置
/watchdog clear --yes     # 清空所有观察记录
```

### 示例

```
用户: /watchdog search "SQLite"
结果:
## 搜索: "SQLite" (3 条)

- 🐛 **修复 SQLite 超时问题**
  `2026-05-29 14:30` | bugfix | read
  在 busy_timeout=15000 后问题解决...

用户: /watchdog stats
结果:
## Watchdog-Lite 统计

| 指标 | 值 |
|------|-----|
| 总观察数 | 156 |
| 原始 tokens | 45,230 |
| 压缩后 tokens | 12,890 |
| 节省 tokens | 32,340 (72%) |
```

### 自动注入

每次会话启动时，`before_prompt_build` hook 会自动触发，从 SQLite 读取最近 7 天的观察，按类型分组后注入到系统上下文：

```
## 📚 Recent Context (Last 7 days)

### 💡 Insight (6)
- A股历史K线接口优先级
- 备选接口规则：行情获取
...

### 🎯 Decision (5)
- 硬规则：禁止直接 SQL 操作 Venus MySQL
...

### 🔵 Discovery (9)
- 系统概况：数据库路径
...
```

---

## 🏗️ 架构

```
watchdog-lite/
├── index.js              # OpenClaw 插件入口（JS 薄层）
├── openclaw.plugin.json  # 插件元数据
├── package.json          # NPM 包信息
├── worker/               # Python Worker
│   ├── server.py         # Flask REST API
│   ├── db.py             # SQLite + FTS5 中文搜索
│   ├── compressor.py     # LLM/截断压缩
│   └── requirements.txt  # Python 依赖
└── plugin/skills/        # 前端资源
```

### 工作流程

```
┌─────────────────────────────────────────────────────────┐
│  工具调用 (read/write/edit/exec)                         │
│    ↓ tool_result_persist hook                           │
│    ↓ POST /observations/capture                         │
└─────────────────────────────────────────────────────────┘
                          ↓
┌─────────────────────────────────────────────────────────┐
│  Python Worker (Flask)                                  │
│    ↓ LLM 压缩 或 截断压缩                                │
│    ↓ SQLite + FTS5 存储                                 │
└─────────────────────────────────────────────────────────┘
                          ↓
┌─────────────────────────────────────────────────────────┐
│  新会话启动                                              │
│    ↓ before_prompt_build hook                           │
│    ↓ POST /context/inject                               │
│    ↓ 自动注入最近观察到 prompt                          │
└─────────────────────────────────────────────────────────┘
```

---

## 🔧 开发

### 依赖

| 依赖 | 版本要求 |
|------|----------|
| Node.js | >= 18 |
| Python | >= 3.9 |
| Flask | >= 3.0 |

### 本地开发

```bash
# 安装依赖
pip install -r worker/requirements.txt

# 手动启动 Worker（调试用）
cd worker
python3 server.py

# 测试 API
curl http://127.0.0.1:37779/health
curl -X POST http://127.0.0.1:37779/search \
  -H "Content-Type: application/json" \
  -d '{"query": "测试"}'
```

---

## 📝 更新日志

### v3.3 (2026-05-29)
- ✅ 修复 FTS 竞态条件
- ✅ 添加 SQL 注入防护
- ✅ 增强 LLM 调用错误处理

### v3.2 (2026-05-29)
- ✅ 修复 Worker 不自动启动问题
- ✅ `before_prompt_build` 添加等待机制（最多 15 秒）
- ✅ 添加启动锁防止并发启动

### v3.0 (2026-05-29)
- ✅ 重构为 JS + Python Worker 架构
- ✅ 支持 FTS5 中文全文搜索
- ✅ 支持 LLM 压缩和截断压缩

---

## 🤝 贡献

欢迎提交 Issue 和 Pull Request！

详见 [CONTRIBUTING.md](CONTRIBUTING.md)

---

## 📄 许可证

MIT License

---

## 🙏 致谢

- [OpenClaw](https://github.com/openclaw) - 插件框架
- [Claude-Mem](https://github.com/claude-mem) - 架构参考

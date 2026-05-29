# Watchdog-Lite

**跨会话记忆插件 for OpenClaw**

一个轻量级的 OpenClaw 插件，自动捕获工具调用输出，压缩并存储到 SQLite，在后续会话中自动注入上下文。

## ✨ 功能特性

- 🔄 **自动捕获**：监听 `read`、`write`、`edit`、`exec` 工具调用，自动提取关键信息
- 🧠 **智能压缩**：使用 LLM（可选）或截断方式压缩输出，节省 token
- 🔍 **全文搜索**：支持中文 FTS5 全文搜索
- 📊 **统计追踪**：记录 token 节省量、观察数量、类型分布
- 🔌 **无缝集成**：通过 `before_prompt_build` hook 自动注入上下文
- 🖥️ **交互命令**：`/watchdog search|recent|stats|clear|config`

## 📦 安装

### 方法 1: 从本地安装

```bash
# 克隆或下载到 OpenClaw 扩展目录
cd ~/.openclaw/extensions
git clone https://github.com/dlliuy/watchdog-lite.git

# 在 OpenClaw 中启用插件
openclaw plugins enable watchdog-lite

# 重启 Gateway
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
          "llmApiUrl": "https://api.gemini.google.com/v1beta",
          "llmModel": "gemini-2.0-flash-lite"
        }
      }
    }
  }
}
```

## ⚙️ 配置

配置文件位于 `~/.watchdog-lite/config.json`：

```json
{
  "storage": {
    "db_path": "~/.watchdog-lite/memory.db",
    "max_observations": 1000
  },
  "llm": {
    "api_url": "https://api.gemini.google.com/v1beta",
    "api_key": "your-api-key",
    "model": "gemini-2.0-flash-lite",
    "max_tokens": 300
  },
  "hooks": {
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
| `storage.db_path` | SQLite 数据库路径 | `~/.watchdog-lite/memory.db` |
| `storage.max_observations` | 最大观察数量 | 1000 |
| `llm.api_url` | LLM API 地址 | Gemini API |
| `llm.api_key` | LLM API Key | 从环境变量或插件配置读取 |
| `llm.model` | 使用的模型 | `gemini-2.0-flash-lite` |
| `hooks.tool_result_persist.tools_include` | 监听的工具列表 | `["read", "write", "edit", "exec"]` |
| `hooks.tool_result_persist.min_output_length` | 最小输出长度 | 100 |

## 🎯 使用方法

### 命令行

```
/watchdog recent [n]      # 查看最近 n 条观察（默认 10）
/watchdog search <关键词>  # 搜索观察记录
/watchdog stats           # 查看统计信息
/watchdog config          # 查看当前配置
/watchdog clear --yes     # 清空所有观察记录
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

## 🏗️ 架构

```
watchdog-lite/
├── index.js              # OpenClaw 插件入口（JS 薄层）
├── openclaw.plugin.json  # 插件元数据
├── package.json          # NPM 包信息
├── worker/               # Python Worker
│   ├── server.py         # Flask REST API
│   ├── db.py             # SQLite + FTS5 中文搜索
│   └── compressor.py     # LLM/截断压缩
└── plugin/               # 前端资源（可选）
```

### 工作流程

1. **工具调用** → `tool_result_persist` hook 触发
2. **捕获输出** → 检查工具名、输出长度
3. **压缩存储** → 调用 LLM 压缩或截断，写入 SQLite
4. **会话启动** → `before_prompt_build` hook 触发
5. **上下文注入** → 从 SQLite 读取最近观察，注入到 prompt

## 🔧 开发

### 依赖

- Node.js >= 18
- Python >= 3.9
- Flask >= 2.0

### 本地开发

```bash
# 安装依赖
pip install flask

# 手动启动 Worker（调试用）
cd ~/.openclaw/extensions/watchdog-lite/worker
python3 server.py

# 测试 API
curl http://127.0.0.1:37779/health
curl -X POST http://127.0.0.1:37779/search -H "Content-Type: application/json" -d '{"query": "测试"}'
```

## 📝 更新日志

### v3.2 (2026-05-29)
- ✅ 修复 Worker 不自动启动问题
- ✅ `before_prompt_build` 添加等待机制（最多 15 秒）
- ✅ 添加启动锁防止并发启动
- ✅ 增强日志输出

### v3.1 (2026-05-29)
- ✅ 支持热加载（插件加载后 2 秒自动启动 Worker）
- ✅ 修复 hooks 事件名称（`gateway_start` / `gateway_stop`）

### v3.0 (2026-05-29)
- ✅ 重构为 JS + Python Worker 架构
- ✅ 支持 FTS5 中文全文搜索
- ✅ 支持 LLM 压缩和截断压缩

## 📄 许可证

MIT License

## 🙏 致谢

- OpenClaw - 插件框架
- memory-core - 架构参考

# Watchdog-Lite 安装与配置指南

## 1. 安装步骤

### 1.1 克隆仓库

```bash
cd ~/.openclaw/extensions
git clone https://github.com/dlliuy/watchdog-lite.git
```

### 1.2 启用插件

```bash
openclaw plugins enable watchdog-lite
```

### 1.3 配置 API Key（可选但推荐）

如果配置了 LLM API Key，watchdog-lite 会使用 LLM 进行智能压缩，节省更多 tokens。

在 `~/.openclaw/openclaw.json` 中添加：

```json
{
  "plugins": {
    "entries": {
      "watchdog-lite": {
        "enabled": true,
        "config": {
          "llmApiKey": "YOUR_GEMINI_API_KEY",
          "llmApiUrl": "https://api.gemini.google.com/v1beta",
          "llmModel": "gemini-2.0-flash-lite"
        }
      }
    }
  }
}
```

### 1.4 重启 Gateway

```bash
openclaw gateway restart
```

### 1.5 验证安装

```bash
# 检查 Worker 是否运行
curl http://127.0.0.1:37779/health

# 在 OpenClaw 中执行命令
/watchdog stats
```

## 2. 配置文件详解

配置文件位于 `~/.watchdog-lite/config.json`（首次运行自动生成）：

```json
{
  "storage": {
    "db_path": "~/.watchdog-lite/memory.db",
    "max_observations": 1000
  },
  "llm": {
    "api_url": "https://api.gemini.google.com/v1beta",
    "api_key": "",
    "model": "gemini-2.0-flash-lite",
    "max_tokens": 300
  },
  "hooks": {
    "tool_result_persist": {
      "enabled": true,
      "tools_include": ["read", "write", "edit", "exec"],
      "min_output_length": 100,
      "max_output_length": 8000
    },
    "before_prompt_build": {
      "enabled": true,
      "max_inject_chars": 2000
    }
  }
}
```

### 配置项说明

| 配置项 | 类型 | 说明 |
|--------|------|------|
| `storage.db_path` | string | SQLite 数据库路径 |
| `storage.max_observations` | int | 最大观察数量（超出自动清理旧记录） |
| `llm.api_url` | string | LLM API 地址 |
| `llm.api_key` | string | LLM API Key（留空则使用截断压缩） |
| `llm.model` | string | 模型名称 |
| `llm.max_tokens` | int | 压缩后最大 token 数 |
| `hooks.tool_result_persist.enabled` | bool | 是否启用工具捕获 |
| `hooks.tool_result_persist.tools_include` | array | 监听的工具列表 |
| `hooks.tool_result_persist.min_output_length` | int | 最小输出长度（低于此值不捕获） |
| `hooks.before_prompt_build.enabled` | bool | 是否启用上下文注入 |
| `hooks.before_prompt_build.max_inject_chars` | int | 注入上下文最大字符数 |

## 3. 工具列表配置

默认监听以下工具：
- `read` - 文件读取
- `write` - 文件写入
- `edit` - 文件编辑
- `exec` - 命令执行

如需添加更多工具，修改 `config.json` 中的 `tools_include`：

```json
{
  "hooks": {
    "tool_result_persist": {
      "tools_include": ["read", "write", "edit", "exec", "sessions_send"]
    }
  }
}
```

## 4. LLM 压缩 vs 截断压缩

| 方式 | 优点 | 缺点 |
|------|------|------|
| **LLM 压缩** | 保留关键信息，语义完整 | 需要 API Key，有额外成本 |
| **截断压缩** | 无依赖，零成本 | 可能丢失信息，语义不完整 |

建议：配置 Gemini API Key（免费层级即可），使用 LLM 压缩。

## 5. 故障排查

### 5.1 Worker 未启动

```bash
# 检查 Gateway 日志
journalctl --user -u openclaw-gateway -n 50 | grep watchdog

# 手动启动 Worker（调试）
python3 ~/.openclaw/extensions/watchdog-lite/worker/server.py

# 检查端口是否被占用
lsof -i :37779
```

### 5.2 上下文未注入

```bash
# 检查 before_prompt_build 是否触发
journalctl --user -u openclaw-gateway -n 50 | grep "Context injected"

# 手动测试注入
curl -X POST http://127.0.0.1:37779/context/inject -H "Content-Type: application/json" -d '{}'
```

### 5.3 中文搜索不工作

```bash
# 检查 FTS5 表是否存在
sqlite3 ~/.watchdog-lite/memory.db "SELECT * FROM observations_fts WHERE observations_fts MATCH '测试';"

# 重建 FTS5 索引
sqlite3 ~/.watchdog-lite/memory.db "DROP TABLE IF EXISTS observations_fts;"
# 重启 Worker 会自动重建
```

## 6. 数据管理

### 6.1 导出观察

```bash
sqlite3 ~/.watchdog-lite/memory.db "SELECT * FROM observations;" > observations_export.json
```

### 6.2 清空数据

```bash
# 通过命令
/watchdog clear --yes

# 或直接操作数据库
sqlite3 ~/.watchdog-lite/memory.db "DELETE FROM observations;"
```

### 6.3 备份数据库

```bash
cp ~/.watchdog-lite/memory.db ~/.watchdog-lite/memory.db.backup
```

## 7. 卸载

```bash
# 禁用插件
openclaw plugins disable watchdog-lite

# 删除插件目录
rm -rf ~/.openclaw/extensions/watchdog-lite

# 删除数据目录（可选）
rm -rf ~/.watchdog-lite

# 重启 Gateway
openclaw gateway restart
```

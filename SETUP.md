# Watchdog-Lite 安装与配置指南 (v4.0)

## 1. 安装步骤

### 1.1 克隆仓库

```bash
cd ~/.openclaw/extensions
git clone https://github.com/dlliuy/watchdog-lite.git
```

### 1.2 安装 Python 依赖

```bash
pip install -r ~/.openclaw/extensions/watchdog-lite/worker/requirements.txt
```

### 1.3 配置 API Key（可选，启用 Phase 2 离线分析）

如果配置了 LLM API Key，watchdog-lite 会在 session 结束后自动进行 LLM 批量分析（Phase 2），提取结构化洞察。

在 `~/.openclaw/openclaw.json` 中添加：

```json
{
  "plugins": {
    "entries": {
      "watchdog-lite": {
        "enabled": true,
        "config": {
          "llmApiKey": "YOUR_API_KEY",
          "llmApiUrl": "https://api.openai.com/v1/chat/completions",
          "llmModel": "gpt-4o-mini"
        }
      }
    }
  }
}
```

**不配 API Key 也能用**: Phase 1 实时捕获工作正常（全部原文存储），只是没有 LLM 结构化分析。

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

## 2. 环境变量

| 变量 | 说明 |
|------|------|
| `WATCHDOG_LLM_API_KEY` | LLM API Key（Phase 2 离线分析） |
| `WATCHDOG_LLM_API_URL` | LLM API 地址 (OpenAI 兼容) |
| `WATCHDOG_LLM_MODEL` | 模型名称 |
| `WATCHDOG_WORKER_PORT` | Worker 端口 (默认 37779) |
| `WATCHDOG_WORKER_HOST` | Worker 地址 (默认 127.0.0.1) |
| `WATCHDOG_MAX_OBSERVATIONS` | 每次注入最大条数 |
| `WATCHDOG_ENABLED` | 全局开关 (1/true/yes) |

## 3. 配置文件详解

配置文件位于 `~/.watchdog-lite/config.json`（首次运行自动生成）：

```json
{
  "version": "2.0.0",
  "data_dir": "~/.watchdog-lite",
  "db_path": "~/.watchdog-lite/memory.db",
  "llm": {
    "provider": "openai_compatible",
    "api_url": "https://api.openai.com/v1/chat/completions",
    "api_key": "",
    "model": "gpt-4o-mini",
    "temperature": 0.3,
    "max_tokens": 1000,
    "timeout": 30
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
      "max_tokens": 2000,
      "days_lookback": 7
    },
    "tool_result_persist": {
      "enabled": true,
      "min_output_length": 100,
      "always_include": [
        "write", "edit",
        "bash:git?commit*", "bash:git?push*",
        "bash:npm?install*", "bash:pip?install*"
      ],
      "always_exclude": [
        "bash:ls", "bash:cat", "bash:echo", "bash:pwd",
        "bash:cd", "bash:date", "bash:which", "bash:whoami"
      ],
      "keyword_patterns": "error|exception|fail|traceback|panic|denied|permission denied",
      "max_output_snapshot": 10000,
      "max_input_snapshot": 500
    }
  },
  "retention": {
    "max_observations": 50000,
    "days_retention": 90,
    "auto_cleanup": true
  }
}
```

### 配置项说明

| 配置项 | 类型 | 说明 |
|--------|------|------|
| `llm.api_url` | string | LLM API 地址（OpenAI 兼容） |
| `llm.api_key` | string | LLM API Key（留空则跳过 Phase 2） |
| `llm.model` | string | 模型名称 |
| `analysis.enabled` | bool | 是否启用 Phase 2 LLM 离线分析 |
| `analysis.max_context_chars` | int | Phase 2 最大上下文长度 |
| `analysis.retry_attempts` | int | LLM 调用重试次数 |
| `hooks.before_prompt_build.enabled` | bool | 是否启用上下文注入 |
| `hooks.before_prompt_build.max_observations` | int | 每次注入最大条数 |
| `hooks.before_prompt_build.days_lookback` | int | 回溯天数 |
| `hooks.tool_result_persist.enabled` | bool | 是否启用工具捕获 |
| `hooks.tool_result_persist.always_include` | array | 白名单（fnmatch 模式） |
| `hooks.tool_result_persist.always_exclude` | array | 黑名单（fnmatch 模式） |
| `hooks.tool_result_persist.keyword_patterns` | string | 关键词正则（匹配则强制捕获） |
| `retention.max_observations` | int | 最大观察数 |
| `retention.days_retention` | int | 保留天数 |
| `retention.auto_cleanup` | bool | 是否自动清理 |

## 4. 两阶段工作原理

### Phase 1: 实时捕获（零延迟）

每次对话自动捕获用户输入 (`turn_user`)、助手回复 (`turn_assistant`)、工具调用 (`tool_exec`)，规则引擎过滤噪音后原文存入 SQLite。

### Phase 2: LLM 离线分析（session 结束后）

Session 结束时自动调用 LLM 分析完整会话，生成结构化洞察：
- `discovery` — 发现了什么（文件结构、bug 位置）
- `insight` — 有价值的洞见
- `bugfix` — 修复了什么
- `feature` — 新增了什么
- `change` — 变更记录
- `decision` — 决策记录
- `correction` — 纠正了什么

### 手动触发分析

如果自动分析未触发，可手动执行：
```
/watchdog analyze
```

## 5. 故障排查

### 5.1 Worker 未启动

```bash
# 手动启动 Worker（调试）
python3 ~/.openclaw/extensions/watchdog-lite/worker/server.py

# 检查端口是否被占用
lsof -i :37779
```

### 5.2 上下文未注入

```bash
# 手动测试注入
curl -X POST http://127.0.0.1:37779/context/inject \
  -H "Content-Type: application/json" -d '{}'
```

### 5.3 Phase 2 分析未触发

```bash
# 手动触发分析
/watchdog analyze

# 查看 session 列表
/watchdog sessions

# 检查 LLM 配置
/watchdog config
```

### 5.4 中文搜索不工作

```bash
# 重建 FTS5 索引
sqlite3 ~/.watchdog-lite/memory.db \
  "INSERT INTO observations_fts(observations_fts) VALUES ('rebuild');"
```

## 6. 数据管理

### 6.1 导出数据

```bash
sqlite3 ~/.watchdog-lite/memory.db ".mode json" "SELECT * FROM observations;" > export.json
```

### 6.2 清空数据

```bash
# 通过命令
/watchdog clear --yes

# 或直接操作数据库
sqlite3 ~/.watchdog-lite/memory.db "DELETE FROM observations;"
```

### 6.3 备份

```bash
cp ~/.watchdog-lite/memory.db ~/.watchdog-lite/memory.db.backup
```

## 7. 卸载

```bash
openclaw plugins disable watchdog-lite
rm -rf ~/.openclaw/extensions/watchdog-lite
rm -rf ~/.watchdog-lite  # 删除数据（可选）
openclaw gateway restart
```

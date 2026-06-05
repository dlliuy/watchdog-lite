# Watchdog-Lite 架构说明 (v4.0)

## 整体架构

```
┌─────────────────────────────────────────────────────────────┐
│                      OpenClaw Gateway                        │
│                                                              │
│  ┌────────────────────────────────────────────────────────┐ │
│  │              watchdog-lite Plugin (JS)                 │ │
│  │                                                         │ │
│  │  • gateway_start / gateway_stop hooks                  │ │
│  │  • llm_input hook → 捕获用户输入 (Phase 1)             │ │
│  │  • llm_output hook → 捕获助手回复 (Phase 1)            │ │
│  │  • tool_result_persist hook → 规则引擎捕获工具输出     │ │
│  │  • agent_end hook → 触发 Phase 2 LLM 离线分析          │ │
│  │  • before_prompt_build hook → 注入上下文 + 自动分析兜底│ │
│  │  • /watchdog 命令处理                                   │ │
│  └────────────────────────────────────────────────────────┘ │
│                           │                                  │
│                           │ HTTP (127.0.0.1:37779)           │
│                           ▼                                  │
│  ┌────────────────────────────────────────────────────────┐ │
│  │              Python Worker (Flask)                     │ │
│  │                                                         │ │
│  │  • /health              - 健康检查                     │ │
│  │  • /context/inject      - 获取注入上下文               │ │
│  │  • /observations/capture - 统一捕获入口 (新+旧格式)    │ │
│  │  • /observations/dedup  - Session 内去重               │ │
│  │  • /sessions/analyze    - Phase 2 LLM 分析             │ │
│  │  • /sessions/auto-analyze - 自动分析 (agent_end 兜底)  │ │
│  │  • /sessions            - 列出 Session                 │ │
│  │  • /search              - FTS5 搜索                    │ │
│  │  • /recent              - 最近观察                     │ │
│  │  • /stats               - 统计信息                     │ │
│  │  • /clear               - 清空数据                     │ │
│  │  • /config              - 查看配置 (API Key 脱敏)      │ │
│  └────────────────────────────────────────────────────────┘ │
│                           │                                  │
│                           ▼                                  │
│  ┌────────────────────────────────────────────────────────┐ │
│  │              SQLite + FTS5                              │ │
│  │                                                         │ │
│  │  • observations 表 - 存储原始捕获 + LLM 分析结果       │ │
│  │  • observations_fts 表 - FTS5 content 索引             │ │
│  │  • 自动迁移: PRAGMA table_info + ALTER TABLE           │ │
│  └────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘
```

## 两阶段架构

### Phase 1: 实时捕获 (零 LLM 延迟)

```
llm_input hook → 用户输入原文 → POST /observations/capture
llm_output hook → 助手回复原文 → POST /observations/capture
tool_result_persist hook → 规则引擎过滤 → POST /observations/capture
```

- 规则引擎: fnmatch 黑白名单 + 最小长度阈值 + 关键词匹配 + 代码块检测
- 内容哈希去重: SHA256 前 16 字符, per-session Map<Set>
- 零 LLM 延迟, 100% 原文保留

### Phase 2: LLM 离线分析

```
agent_end hook (或 /watchdog analyze / 自动兜底)
    → POST /sessions/analyze
    → 获取该 session 全部原始 observation
    → 拼接完整会话上下文
    → LLM 批量分析 → 7 种结构化洞察
    → 写入 observations 表 (type: discovery/insight/bugfix/feature/change/decision/correction)
```

## 组件说明

### 1. index.js (OpenClaw 插件入口)

**注册的 Hooks:**

| Hook | 触发时机 | 作用 |
|------|----------|------|
| `gateway_start` | Gateway 启动 | 启动 Worker |
| `gateway_stop` | Gateway 停止 | 停止 Worker |
| `llm_input` | 用户输入 | 捕获用户原文 (turn_user) |
| `llm_output` | 助手回复 | 捕获助手原文 (turn_assistant) |
| `tool_result_persist` | 工具调用后 | 规则引擎捕获工具输出 (tool_exec) |
| `agent_end` | Agent 轮次结束 | 存 session_summary + 触发 Phase 2 |
| `before_prompt_build` | 构建 prompt 前 | 注入上下文 + 自动分析兜底 |

**去重机制:**
```javascript
const seenHashes = new Map(); // sessionId → Set<contentHash>
// SHA256 前 16 字符, 容量上限 50 sessions
```

### 2. server.py (Flask Worker)

**API 端点:**

| 端点 | 方法 | 说明 |
|------|------|------|
| `/health` | GET | 健康检查 |
| `/context/inject` | POST | Phase 1 注入上下文 (优先 LLM 分析结果) |
| `/observations/capture` | POST | 统一捕获: 新格式 {type,content,metadata} + 旧格式 {tool_name,tool_output} |
| `/observations/dedup` | POST | Session 内去重 |
| `/observations/summarize` | POST | 兼容旧接口 |
| `/sessions/analyze` | POST | Phase 2: 指定 session 的 LLM 分析 |
| `/sessions/auto-analyze` | POST | 自动找最近未分析 session 并分析 (agent_end 兜底) |
| `/sessions` | POST | 列出最近 session 及分析状态 |
| `/search` | POST | FTS5 搜索 (CJK 支持) |
| `/recent` | POST | 最近观察 |
| `/stats` | POST | 统计信息 |
| `/clear` | POST | 清空数据 |
| `/config` | POST | 当前配置 (API Key 脱敏) |

**规则引擎 (should_capture):**
```python
1. always_exclude (fnmatch) → skip
2. always_include (fnmatch) → capture
3. output length < min_output_length → skip
4. keyword_patterns match → capture
5. code block heuristic → capture/skip
```

### 3. db.py (数据库层)

**v4 表结构:**

```sql
CREATE TABLE observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    project TEXT,
    type TEXT,       -- turn_user/turn_assistant/tool_exec/session_summary
                     -- discovery/insight/bugfix/feature/change/decision/correction
    title TEXT,
    summary TEXT,
    details TEXT,
    content TEXT DEFAULT '',         -- v4 新增: 原始内容
    metadata_json TEXT DEFAULT '{}', -- v4 新增: JSON 元数据
    content_hash TEXT DEFAULT '',    -- v4 新增: 去重哈希
    tool_name TEXT,
    files_read TEXT,
    files_modified TEXT,
    tokens_original INTEGER DEFAULT 0,
    tokens_compressed INTEGER DEFAULT 0,
    created_at TEXT,
    created_at_epoch INTEGER
);

CREATE VIRTUAL TABLE observations_fts USING fts5(
    title, summary, details, content,  -- v4: content 纳入索引
    content_rowid='id',
    tokenize='unicode61'
);
```

**自动迁移:** `_migrate_columns()` 通过 `PRAGMA table_info` 检测缺失列, `ALTER TABLE ADD COLUMN` 补全。

**CJK 搜索:**
```python
cjk_query("数据库")  →  '"数" AND "据" AND "库"'
cjk_query("fix bug") →  '"fix" AND "bug"'
```

### 4. 废弃文件

`worker/compressor.py` — v3.3 的 LLM 压缩层, 已被 Phase 2 `/sessions/analyze` 替代。v4 不再导入。

## 数据流

### Phase 1: 实时捕获

```
用户输入
    → llm_input hook (去重检查)
    → POST /observations/capture {type:"turn_user", content, content_hash}
    → SQLite (title/summary 从 content 兜底生成)

助手回复
    → llm_output hook (去重检查)
    → POST /observations/capture {type:"turn_assistant", content, content_hash}
    → SQLite

工具调用
    → tool_result_persist hook
    → 规则引擎 should_capture()
    → POST /observations/capture {tool_name, tool_output, ...}
    → SQLite (type:"tool_exec")
```

### Phase 2: LLM 离线分析

```
agent_end hook / before_prompt_build 兜底 / /watchdog analyze
    → POST /sessions/analyze {session_id}
    → db.get_by_session(session_id) → 全部原始 observation
    → _build_analysis_context() → 拼成会话记录
    → LLM API (OpenAI-compatible, 2 retries, 30s timeout)
    → 解析 JSON response → 结构化洞察
    → db.add_observation() × N → type: discovery/insight/...
```

### 上下文注入

```
before_prompt_build hook
    → POST /context/inject
    → 优先取 LLM 分析结果 (discovery/insight/...)
    → 不足时补 raw summaries (session_summary)
    → 格式化注入 prompt
    → 后台: POST /sessions/auto-analyze (agent_end 兜底)
```

## agent_end 注册时序竞争

OpenClaw Issue #5513: `initializeGlobalHookRunner()` 在插件 `api.on()` 之前快照 hook 注册表, 导致 `agent_end` 注册可能被漏掉。

**兜底方案:**
- `before_prompt_build` (稳定触发) 每次注入后后台调 `/sessions/auto-analyze`
- `/sessions/auto-analyze` 幂等: 已分析 session 自动跳过
- `/watchdog analyze` 手动触发

## 热加载机制

同上, 插件可能错过 `gateway_start`:

1. 监听 `gateway_start` 事件
2. 2 秒后自检: 若未收到 `gateway_start` 则热启动 Worker
3. `before_prompt_build` 也检查 Worker 状态, 自动拉起

## 性能

| 操作 | Phase | 耗时 | 说明 |
|------|-------|------|------|
| `/observations/capture` | 1 | ~10ms | 纯 SQLite INSERT, 无 LLM |
| `/context/inject` | 1 | ~50ms | SQLite 查询 + 格式化 |
| `/sessions/analyze` | 2 | ~2-10s | LLM API 调用 |
| `/sessions/auto-analyze` | 2 | ~2-10s | 后台触发, 不阻塞用户 |
| `/search` | 1 | ~20ms | FTS5 索引查询 |

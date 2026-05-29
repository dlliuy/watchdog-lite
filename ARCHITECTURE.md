# Watchdog-Lite 架构说明

## 整体架构

```
┌─────────────────────────────────────────────────────────────┐
│                      OpenClaw Gateway                        │
│                                                              │
│  ┌────────────────────────────────────────────────────────┐ │
│  │              watchdog-lite Plugin (JS)                 │ │
│  │                                                         │ │
│  │  • gateway_start / gateway_stop hooks                  │ │
│  │  • before_prompt_build hook → 注入上下文               │ │
│  │  • tool_result_persist hook → 捕获工具输出             │ │
│  │  • /watchdog 命令处理                                   │ │
│  └────────────────────────────────────────────────────────┘ │
│                           │                                  │
│                           │ HTTP (127.0.0.1:37779)           │
│                           ▼                                  │
│  ┌────────────────────────────────────────────────────────┐ │
│  │              Python Worker (Flask)                     │ │
│  │                                                         │ │
│  │  • /health         - 健康检查                          │ │
│  │  • /context/inject - 获取注入上下文                    │ │
│  │  • /observations/capture - 存储观察                    │ │
│  │  • /search         - FTS5 搜索                         │ │
│  │  • /recent         - 最近观察                          │ │
│  │  • /stats          - 统计信息                          │ │
│  │  • /clear          - 清空数据                          │ │
│  └────────────────────────────────────────────────────────┘ │
│                           │                                  │
│                           ▼                                  │
│  ┌────────────────────────────────────────────────────────┐ │
│  │              SQLite + FTS5                              │ │
│  │                                                         │ │
│  │  • observations 表 - 存储观察记录                       │ │
│  │  • observations_fts 表 - 全文搜索索引                   │ │
│  └────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘
```

## 组件说明

### 1. index.js (OpenClaw 插件入口)

**职责**：
- 注册 OpenClaw hooks
- 管理 Worker 生命周期
- 转发命令和请求

**关键函数**：

```javascript
// Worker 启动（带锁，防止并发）
async function ensureWorkerRunning(timeoutMs = 30000)

// 健康检查
async function checkWorkerHealth(host, port)

// HTTP POST 请求
async function workerPost(host, port, path, body, logger)
```

**Hooks**：

| Hook | 触发时机 | 作用 |
|------|----------|------|
| `gateway_start` | Gateway 启动 | 启动 Worker |
| `gateway_stop` | Gateway 停止 | 停止 Worker |
| `before_prompt_build` | 构建 prompt 前 | 注入上下文 |
| `tool_result_persist` | 工具调用后 | 捕获输出 |

### 2. server.py (Flask Worker)

**职责**：
- 提供 REST API
- 处理压缩和存储逻辑
- 管理数据库连接

**API 端点**：

| 端点 | 方法 | 说明 |
|------|------|------|
| `/health` | GET | 健康检查 |
| `/context/inject` | POST | 获取注入上下文 |
| `/observations/capture` | POST | 存储观察 |
| `/search` | POST | FTS5 搜索 |
| `/recent` | POST | 最近观察 |
| `/stats` | POST | 统计信息 |
| `/clear` | POST | 清空数据 |
| `/config` | POST | 获取配置 |

### 3. db.py (数据库层)

**职责**：
- SQLite 连接管理
- FTS5 中文分词
- CRUD 操作

**表结构**：

```sql
CREATE TABLE observations (
    id INTEGER PRIMARY KEY,
    session_id TEXT,
    project TEXT,
    type TEXT,          -- discovery/insight/bugfix/feature/change/decision/correction
    title TEXT,
    summary TEXT,
    details TEXT,
    tool_name TEXT,
    tokens_original INTEGER,
    tokens_compressed INTEGER,
    created_at TEXT,
    created_at_epoch INTEGER
);

CREATE VIRTUAL TABLE observations_fts USING fts5(
    title, summary, details,
    content=observations,
    tokenize='unicode61'  -- 支持中文
);
```

**中文搜索**：

```python
def cjk_tokenize(text):
    """CJK 分词：每个字符作为独立 token"""
    return ' '.join(char for char in text if is_cjk(char))

def cjk_query(query):
    """构建 FTS5 查询语句"""
    tokens = cjk_tokenize(query).split()
    return ' OR '.join(f'"{t}"' for t in tokens)
```

### 4. compressor.py (压缩层)

**职责**：
- LLM 压缩（调用 Gemini API）
- 截断压缩（无 LLM 时的兜底）

**压缩流程**：

```
原始输出 (可能数千字符)
    │
    ├─ 有 LLM API Key ──► Gemini API ──► 压缩摘要 (~300 tokens)
    │
    └─ 无 LLM API Key ──► 截断前 500 字符
    │
    ▼
存储到 SQLite
```

## 数据流

### 1. 工具输出捕获流程

```
用户执行工具 (read/exec/...)
    │
    ▼
OpenClax 执行工具，返回结果
    │
    ▼
tool_result_persist hook 触发
    │
    ▼
index.js 提取工具输出
    │
    ▼
POST /observations/capture
    │
    ▼
compressor.py 压缩输出
    │
    ▼
db.py 存储到 SQLite + FTS5 索引
```

### 2. 上下文注入流程

```
用户发送消息
    │
    ▼
OpenClaw 构建 prompt
    │
    ▼
before_prompt_build hook 触发
    │
    ▼
index.js 检查 Worker 是否就绪
    │ (如未就绪，等待最多 15 秒)
    ▼
POST /context/inject
    │
    ▼
server.py 查询最近 7 天观察
    │
    ▼
按类型分组 (Insight/Decision/Discovery/...)
    │
    ▼
返回格式化上下文
    │
    ▼
OpenClaw 注入到 system prompt
```

## 热加载机制

由于 OpenClaw 可能动态加载插件（Gateway 启动后才加载），插件可能错过 `gateway_start` 事件。

**解决方案**：

```javascript
// 1. 监听 gateway_start
api.on("gateway_start", async () => {
  gatewayStarted = true;
  await ensureWorkerRunning();
});

// 2. 热加载兜底：2 秒后检查
setTimeout(() => {
  if (!gatewayStarted && !workerReady && !workerStarting) {
    logger.info("No gateway_start within 2s — hot-load, starting Worker");
    ensureWorkerRunning();
  }
}, 2000);

// 3. before_prompt_build 也检查
api.on("before_prompt_build", async () => {
  if (!workerReady) {
    await ensureWorkerRunning(15000);  // 等待最多 15 秒
  }
  // ... 注入上下文
});
```

## 性能考虑

| 操作 | 耗时 | 说明 |
|------|------|------|
| `/health` | ~10ms | 简单查询 |
| `/context/inject` | ~50ms | 查询 + 分组 + 格式化 |
| `/observations/capture` | ~100ms (截断) / ~1s (LLM) | 取决于压缩方式 |
| `/search` | ~20ms | FTS5 索引查询 |

## 扩展点

### 添加新的观察类型

在 `compressor.py` 中添加分类逻辑：

```python
def classify_observation(title, summary):
    if "新增" in title or "创建" in title:
        return "feature"
    if "修复" in title or "解决" in title:
        return "bugfix"
    # ... 添加更多规则
```

### 添加新的工具监听

在 `config.json` 中添加：

```json
{
  "hooks": {
    "tool_result_persist": {
      "tools_include": ["read", "write", "edit", "exec", "sessions_send"]
    }
  }
}
```

### 自定义注入格式

修改 `server.py` 中的 `inject_context()` 函数：

```python
def inject_context():
    observations = get_recent_observations()
    # 自定义格式化逻辑
    context = format_custom(observations)
    return {"context": context}
```

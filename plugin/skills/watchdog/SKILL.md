# Watchdog-Lite

轻量级跨会话记忆系统。自动捕获工具调用 → LLM 压缩 → SQLite 存储 → 智能注入。

## 工作原理

- **自动捕获**: 每次工具调用后 (Read/Write/Edit/Exec)，自动提取关键信息
- **LLM 压缩**: 调用配置的 LLM API 将工具输出压缩为一句话观察
- **智能注入**: 新会话构建 prompt 时，自动注入最近 7 天的相关观察
- **中文搜索**: FTS5 + CJK 分词，支持中英文混合搜索

## 命令

### /watchdog search <关键词>
搜索历史观察。支持中英文混合: `/watchdog search SQLite超时`

### /watchdog recent [N]
显示最近 N 条观察 (默认 10): `/watchdog recent 20`

### /watchdog stats
显示记忆统计: 总观察数、按类型分布、Token 节省

### /watchdog clear [--yes]
清空所有观察记录 (需 --yes 确认)

### /watchdog config
查看当前配置 (API Key 自动隐藏)

## 配置

在 OpenClaw 设置界面配置 watchdog-lite:

| 配置项 | 说明 | 默认值 |
|--------|------|--------|
| llmApiUrl | LLM API 地址 | `https://api.openai.com/v1/chat/completions` |
| llmApiKey | LLM API Key | — (必填) |
| llmModel | 模型名称 | gpt-4o-mini |
| maxObservations | 每次注入条数 | 20 |

也可用环境变量: `WATCHDOG_LLM_API_KEY`, `WATCHDOG_LLM_MODEL`

## 无 LLM Key 时

如果未配置 LLM API Key，系统自动降级为截断压缩 (取输出前 200 字)。
功能正常但压缩质量较低，建议配置便宜的模型 (如 gpt-4o-mini)。

---
name: watchdog
description: 轻量级跨会话记忆 — 实时捕获原文 + LLM 离线分析
---

# Watchdog-Lite

轻量级跨会话记忆系统。两阶段架构: 实时捕获原文 + Session 结束后 LLM 离线分析。

## 工作原理

- **Phase 1 实时捕获**: 用户输入、助手回复、工具调用全部原文存入 SQLite，规则引擎过滤噪音
- **Phase 2 LLM 离线分析**: Session 结束后 LLM 批量分析，提取结构化洞察 (7 种类型)
- **自动注入**: 新会话构建 prompt 时，自动注入最近的观察和分析结果
- **中文搜索**: FTS5 + CJK 逐字索引，支持中英文混合搜索

## 命令

### /watchdog search <关键词>
搜索历史观察。支持中英文: `/watchdog search SQLite超时`

### /watchdog recent [N]
显示最近 N 条观察 (默认 10): `/watchdog recent 20`

### /watchdog stats
显示统计: 总观察数、按类型分布、Token 数据

### /watchdog analyze [session_id]
手动触发 Phase 2 LLM 离线分析。不传 session_id 时列出可选 session

### /watchdog sessions
列出最近 session 及其观测数、分析状态

### /watchdog clear [--yes]
清空所有观察记录 (需 --yes 确认)

### /watchdog config
查看当前配置 (API Key 自动隐藏)

## 配置

在 OpenClaw 设置界面配置 watchdog-lite:

| 配置项 | 说明 | 默认值 |
|--------|------|--------|
| llmApiUrl | LLM API 地址 | `https://api.openai.com/v1/chat/completions` |
| llmApiKey | LLM API Key | — (Phase 2 离线分析需要) |
| llmModel | 模型名称 | gpt-4o-mini |
| maxObservations | 每次注入条数 | 20 |

也可用环境变量: `WATCHDOG_LLM_API_KEY`, `WATCHDOG_LLM_MODEL`

## 无 LLM Key 时

Phase 1 实时捕获工作正常 (全量原文存储)。Phase 2 LLM 离线分析跳过，可通过 `/watchdog analyze` 手动触发。

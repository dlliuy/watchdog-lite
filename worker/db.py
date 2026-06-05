#!/usr/bin/env python3
"""Watchdog-Lite SQLite 数据库工具：CRUD + FTS5 全文搜索 (CJK 支持)."""

import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger("watchdog-lite.db")

# ── CJK 工具函数 ──────────────────────────────────────

def _has_cjk(text):
    for ch in text:
        cp = ord(ch)
        if (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or
                0xF900 <= cp <= 0xFAFF or 0x3040 <= cp <= 0x309F or
                0x30A0 <= cp <= 0x30FF or 0xAC00 <= cp <= 0xD7AF):
            return True
    return False


def cjk_tokenize(text):
    """CJK 字符前后插入空格，使 unicode61 逐字索引."""
    if not text or not _has_cjk(text):
        return text
    result = []
    for ch in text:
        cp = ord(ch)
        if (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or
                0xF900 <= cp <= 0xFAFF or 0x3040 <= cp <= 0x309F or
                0x30A0 <= cp <= 0x30FF or 0xAC00 <= cp <= 0xD7AF):
            result.append(f' {ch} ')
        else:
            result.append(ch)
    return ''.join(result)


def cjk_query(query):
    """中文搜索词拆为单字，AND 连接以支持 FTS5 MATCH。
    修复: 转义 FTS5 特殊字符防止注入。
    """
    if not query:
        return query
    
    # 转义 FTS5 特殊字符
    def escape_fts5(text):
        """转义 FTS5 保留字符: " * - :"""
        return re.sub(r'(["\*\-:])', r'\\\1', text)
    
    if not _has_cjk(query):
        # 非 CJK 文本也需要转义特殊字符
        return escape_fts5(query)
    
    parts = []
    for ch in query:
        cp = ord(ch)
        if (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or
                0xF900 <= cp <= 0xFAFF or 0x3040 <= cp <= 0x309F or
                0x30A0 <= cp <= 0x30FF or 0xAC00 <= cp <= 0xD7AF):
            # CJK 字符用引号包围
            parts.append(f'"{ch}"')
        elif ch.strip():
            # 其他字符转义特殊符号
            parts.append(escape_fts5(ch))
    
    return ' AND '.join(filter(None, parts)) if parts else query


# ── Schema ─────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    project TEXT,
    type TEXT,
    title TEXT,
    summary TEXT,
    details TEXT,
    content TEXT DEFAULT '',
    metadata_json TEXT DEFAULT '{}',
    content_hash TEXT DEFAULT '',
    tool_name TEXT,
    files_read TEXT,
    files_modified TEXT,
    tokens_original INTEGER DEFAULT 0,
    tokens_compressed INTEGER DEFAULT 0,
    created_at TEXT,
    created_at_epoch INTEGER
);

CREATE VIRTUAL TABLE IF NOT EXISTS observations_fts USING fts5(
    title,
    summary,
    details,
    content,
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS observations_ai AFTER INSERT ON observations BEGIN
    INSERT INTO observations_fts(rowid, title, summary, details, content)
    VALUES (new.id, new.title, new.summary, new.details, new.content);
END;

CREATE TRIGGER IF NOT EXISTS observations_ad AFTER DELETE ON observations BEGIN
    INSERT INTO observations_fts(observations_fts, rowid, title, summary, details, content)
    VALUES ('delete', old.id, old.title, old.summary, old.details, old.content);
END;

CREATE TRIGGER IF NOT EXISTS observations_au AFTER UPDATE ON observations BEGIN
    INSERT INTO observations_fts(observations_fts, rowid, title, summary, details, content)
    VALUES ('delete', old.id, old.title, old.summary, old.details, old.content);
    INSERT INTO observations_fts(rowid, title, summary, details, content)
    VALUES (new.id, new.title, new.summary, new.details, new.content);
END;

CREATE INDEX IF NOT EXISTS idx_observations_created
    ON observations(created_at_epoch DESC);
CREATE INDEX IF NOT EXISTS idx_observations_type ON observations(type);
CREATE INDEX IF NOT EXISTS idx_observations_session ON observations(session_id);
CREATE INDEX IF NOT EXISTS idx_observations_hash ON observations(session_id, content_hash);
"""


class MemoryDB:
    """轻量级记忆数据库."""

    def __init__(self, db_path="~/.watchdog-lite/memory.db"):
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA journal_mode=WAL")  # 确保 WAL 模式
        return conn

    def _init_db(self):
        conn = self._connect()
        conn.executescript(SCHEMA)
        conn.commit()
        # 迁移: 为旧表添加可能缺失的新列
        self._migrate_columns(conn)
        conn.close()
        logger.info("Database initialized: %s", self.db_path)

    def _migrate_columns(self, conn):
        """为 v3 → v4 迁移添加新列 (SQLite 不支持 ALTER TABLE 多列)."""
        cursor = conn.execute("PRAGMA table_info(observations)")
        columns = [row[1] for row in cursor.fetchall()]
        for col_name, col_def in [
            ("content", "TEXT DEFAULT ''"),
            ("metadata_json", "TEXT DEFAULT '{}'"),
            ("content_hash", "TEXT DEFAULT ''"),
        ]:
            if col_name not in columns:
                conn.execute(f"ALTER TABLE observations ADD COLUMN {col_name} {col_def}")
                logger.info("Added column: %s", col_name)
        # 重建 FTS 以包含 content 列 (如果 FTS 表结构是旧的)
        conn.commit()

    # ── 写入 ──────────────────────────────────────────────

    def add_observation(self, *, session_id=None, project=None, type_=None,
                        title="", summary="", details=None,
                        content="", metadata_json="{}", content_hash="",
                        tool_name=None, files_read=None, files_modified=None,
                        tokens_original=0, tokens_compressed=0):
        now = datetime.now()

        conn = self._connect()
        try:
            cursor = conn.execute("""
                INSERT INTO observations
                    (session_id, project, type, title, summary, details,
                     content, metadata_json, content_hash,
                     tool_name, files_read, files_modified,
                     tokens_original, tokens_compressed,
                     created_at, created_at_epoch)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session_id, project, type_,
                title, summary, details,
                content or "",
                metadata_json if isinstance(metadata_json, str) else json.dumps(metadata_json, ensure_ascii=False),
                content_hash or "",
                tool_name,
                json.dumps(files_read or [], ensure_ascii=False),
                json.dumps(files_modified or [], ensure_ascii=False),
                tokens_original, tokens_compressed,
                now.isoformat(), int(now.timestamp()),
            ))
            rowid = cursor.lastrowid
            conn.commit()
            return rowid
        finally:
            conn.close()

    # ── 查询 ──────────────────────────────────────────────

    def get_recent(self, limit=20, types=None, types_exclude=None, project=None,
                   days_lookback=7):
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        sql_ = "SELECT * FROM observations WHERE 1=1"
        params = []

        if types:
            placeholders = ",".join("?" * len(types))
            sql_ += f" AND type IN ({placeholders})"
            params.extend(types)

        if types_exclude:
            placeholders = ",".join("?" * len(types_exclude))
            sql_ += f" AND type NOT IN ({placeholders})"
            params.extend(types_exclude)

        if project:
            sql_ += " AND project = ?"
            params.append(project)

        if days_lookback:
            cutoff = int((datetime.now() - timedelta(days=days_lookback)).timestamp())
            sql_ += " AND created_at_epoch >= ?"
            params.append(cutoff)

        sql_ += " ORDER BY created_at_epoch DESC LIMIT ?"
        params.append(limit)

        try:
            rows = conn.execute(sql_, params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_by_session(self, session_id):
        """取一个 session 的全部 observation (用于 LLM 分析)."""
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM observations WHERE session_id = ? ORDER BY id",
                (session_id,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def dedup_session(self, session_id):
        """删除同一 session 内 content 重复的记录 (保留最早的一条)."""
        conn = self._connect()
        try:
            cursor = conn.execute("""
                DELETE FROM observations
                WHERE id NOT IN (
                    SELECT MIN(id) FROM observations
                    WHERE session_id = ? AND content != ''
                    GROUP BY content
                )
                AND session_id = ? AND content != ''
            """, (session_id, session_id))
            removed = cursor.rowcount
            conn.commit()
            logger.info("Dedup session %s: removed %d duplicates",
                        session_id[-8:] if session_id else "?", removed)
            return removed
        finally:
            conn.close()

    def search(self, query, limit=10):
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        fts_query = cjk_query(query)
        try:
            try:
                cursor = conn.execute("""
                    SELECT o.* FROM observations o
                    JOIN observations_fts fts ON o.id = fts.rowid
                    WHERE observations_fts MATCH ?
                    ORDER BY o.created_at_epoch DESC
                    LIMIT ?
                """, (fts_query, limit))
                rows = cursor.fetchall()
            except sqlite3.OperationalError:
                # FTS 查询失败，降级到 LIKE 搜索
                like_q = f"%{query}%"
                cursor = conn.execute("""
                    SELECT * FROM observations
                    WHERE title LIKE ? OR summary LIKE ? OR details LIKE ?
                    ORDER BY created_at_epoch DESC LIMIT ?
                """, (like_q, like_q, like_q, limit))
                rows = cursor.fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ── 统计 ──────────────────────────────────────────────

    def stats(self):
        conn = self._connect()
        conn.row_factory = sqlite3.Row
        try:
            total = conn.execute("SELECT COUNT(*) AS n FROM observations").fetchone()["n"]
            by_type = conn.execute(
                "SELECT type, COUNT(*) AS n FROM observations GROUP BY type ORDER BY n DESC"
            ).fetchall()
            tokens = conn.execute(
                "SELECT SUM(tokens_original) AS orig, SUM(tokens_compressed) AS comp FROM observations"
            ).fetchone()
            return {
                "total": total,
                "by_type": [dict(r) for r in by_type],
                "tokens_original": tokens["orig"] or 0,
                "tokens_compressed": tokens["comp"] or 0,
            }
        finally:
            conn.close()

    # ── 维护 ──────────────────────────────────────────────

    def delete_all(self):
        conn = self._connect()
        try:
            conn.execute("DELETE FROM observations")
            conn.commit()
        finally:
            conn.close()

    def cleanup_old(self, days_retention=90):
        cutoff = int((datetime.now() - timedelta(days=days_retention)).timestamp())
        conn = self._connect()
        try:
            cursor = conn.execute(
                "DELETE FROM observations WHERE created_at_epoch < ?", (cutoff,))
            deleted = cursor.rowcount
            conn.commit()
            return deleted
        finally:
            conn.close()

    def rebuild_fts(self):
        conn = self._connect()
        try:
            conn.execute("INSERT INTO observations_fts(observations_fts) VALUES ('rebuild')")
            conn.commit()
        finally:
            conn.close()

    def optimize(self):
        conn = self._connect()
        try:
            conn.execute("INSERT INTO observations_fts(observations_fts) VALUES ('optimize')")
            conn.commit()
        finally:
            conn.close()


def load_config(plugin_config=None):
    """加载配置，优先级: 环境变量 > plugin_config(configSchema) > config.json > 默认值."""
    config_path = Path("~/.watchdog-lite/config.json").expanduser()
    config = {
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
            "timeout": 30,
        },
        "analysis": {
            "enabled": True,
            "max_context_chars": 12000,
            "retry_attempts": 2,
        },
        "hooks": {
            "before_prompt_build": {
                "enabled": True,
                "max_observations": 20,
                "max_tokens": 2000,
                "days_lookback": 7,
            },
            "tool_result_persist": {
                "enabled": True,
                "min_output_length": 100,
                "always_include": [
                    "write", "edit",
                    "bash:git?commit*", "bash:git?push*",
                    "bash:npm?install*", "bash:pip?install*",
                ],
                "always_exclude": [
                    "bash:ls", "bash:cat", "bash:echo", "bash:pwd",
                    "bash:cd", "bash:date", "bash:which", "bash:whoami",
                ],
                "keyword_patterns": "error|exception|fail|traceback|panic|denied|permission denied",
                "max_output_snapshot": 10000,
                "max_input_snapshot": 500,
            },
        },
        "retention": {
            "max_observations": 50000,
            "days_retention": 90,
            "auto_cleanup": True,
        },
    }

    if config_path.exists():
        try:
            with open(config_path) as f:
                _deep_merge(config, json.load(f))
        except (json.JSONDecodeError, IOError) as e:
            logger.warning("Failed to load config.json: %s", e)

    # plugin_config (configSchema) 覆盖
    if plugin_config:
        _apply_plugin_config(config, plugin_config)

    # 环境变量 (最高优先级) 覆盖
    import os
    for env_key, cfg_path in [
        ("WATCHDOG_LLM_API_URL", ("llm", "api_url")),
        ("WATCHDOG_LLM_API_KEY", ("llm", "api_key")),
        ("WATCHDOG_LLM_MODEL", ("llm", "model")),
        ("WATCHDOG_DATA_DIR", ("data_dir",)),
        ("WATCHDOG_DB_PATH", ("db_path",)),
    ]:
        val = os.getenv(env_key)
        if val:
            if len(cfg_path) == 2:
                config[cfg_path[0]][cfg_path[1]] = val
            else:
                config[cfg_path[0]] = val

    if os.getenv("WATCHDOG_MAX_OBSERVATIONS"):
        config["hooks"]["before_prompt_build"]["max_observations"] = int(
            os.getenv("WATCHDOG_MAX_OBSERVATIONS"))

    if os.getenv("WATCHDOG_ENABLED"):
        enabled = os.getenv("WATCHDOG_ENABLED").lower() in ("1", "true", "yes")
        config["hooks"]["before_prompt_build"]["enabled"] = enabled
        config["hooks"]["tool_result_persist"]["enabled"] = enabled

    return config


def _deep_merge(base, override):
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _apply_plugin_config(config, plugin_config):
    """将 configSchema 键映射到内部配置结构."""
    if not plugin_config:
        return
    mapping = {
        "llmApiUrl": ("llm", "api_url"),
        "llmApiKey": ("llm", "api_key"),
        "llmModel": ("llm", "model"),
    }
    for cfg_key, (section, key) in mapping.items():
        if plugin_config.get(cfg_key):
            config[section][key] = plugin_config[cfg_key]

    if plugin_config.get("maxObservations"):
        config["hooks"]["before_prompt_build"]["max_observations"] = int(
            plugin_config["maxObservations"])

    if "enabled" in plugin_config:
        enabled = bool(plugin_config["enabled"])
        config["hooks"]["before_prompt_build"]["enabled"] = enabled
        config["hooks"]["tool_result_persist"]["enabled"] = enabled

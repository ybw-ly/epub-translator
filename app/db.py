# -*- coding: utf-8 -*-
"""SQLite 状态库：每项目一库 state.db。WAL + synchronous=NORMAL。"""
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT UNIQUE NOT NULL,      -- zip 条目路径
    kind        TEXT NOT NULL DEFAULT 'xhtml',  -- xhtml | image | css | font | other
    size        INTEGER NOT NULL DEFAULT 0,
    sha256      TEXT NOT NULL DEFAULT '',
    block_count INTEGER NOT NULL DEFAULT 0,
    done_count  INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'ok', -- ok | error | empty
    error       TEXT
);
CREATE TABLE IF NOT EXISTS blocks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id     INTEGER NOT NULL REFERENCES files(id),
    path        TEXT NOT NULL,             -- 元素路径 body/div[2]/p[3]（或 ::tn[i] 段）
    kind        TEXT NOT NULL DEFAULT 'elem',  -- elem | tn | img（v2：img=图片块）
    tag         TEXT NOT NULL DEFAULT 'p',
    text        TEXT NOT NULL,             -- 原文（img 块=OCR 识别文字）
    text_hash   TEXT NOT NULL DEFAULT '',
    translation TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',
    error       TEXT,
    seq         INTEGER NOT NULL DEFAULT 0,
    version     INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT,
    img_path    TEXT NOT NULL DEFAULT '',  -- v2：图片相对 source/ 的路径
    page_no     INTEGER NOT NULL DEFAULT 0, -- v2：PDF 页码
    pos_y       REAL NOT NULL DEFAULT 0    -- v2.1：相对页高位置（0-1）
);
CREATE INDEX IF NOT EXISTS idx_blocks_file_seq ON blocks(file_id, seq);
CREATE INDEX IF NOT EXISTS idx_blocks_status  ON blocks(status);
CREATE INDEX IF NOT EXISTS idx_blocks_file_status ON blocks(file_id, status);
CREATE TABLE IF NOT EXISTS glossary (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    term       TEXT NOT NULL,
    trans      TEXT NOT NULL,
    direction  TEXT NOT NULL DEFAULT 'both',  -- en2zh | zh2en | both
    note       TEXT,
    created_at TEXT
);
"""

# 状态常量
ST_PENDING = "pending"
ST_TRANSLATING = "translating"
ST_DONE = "done"
ST_FAILED = "failed"
ST_CONFIRMED = "confirmed"
# 合成/统计视为"已翻译"的状态
DONE_STATES = (ST_DONE, ST_CONFIRMED)

READONLY = object()


def connect(db_path, mode="rw"):
    """mode: 'rw' 读写 | READONLY 只读（URI）"""
    db_path = str(db_path)
    if mode is READONLY:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(db_path: Path):
    """建库并执行 DDL + 迁移（幂等）。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        migrate_db(conn)
        conn.commit()
    finally:
        conn.close()


# v2.0 新增列（ALTER TABLE ADD COLUMN，幂等补列）
_BLOCK_EXTRA_COLUMNS = {
    "img_path": "TEXT NOT NULL DEFAULT ''",
    "page_no": "INTEGER NOT NULL DEFAULT 0",
    # v2.1：相对页高位置（0-1），PDF 重建排版还原用
    "pos_y": "REAL NOT NULL DEFAULT 0",
}


def migrate_db(conn):
    """幂等迁移：DDL（新表随版本补建）+ blocks 补列。对存量项目零破坏。"""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS nav (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        parent_id INTEGER NOT NULL DEFAULT 0,
        level INTEGER NOT NULL DEFAULT 1,
        title TEXT NOT NULL DEFAULT '',
        block_id INTEGER NOT NULL DEFAULT 0,
        file_id INTEGER NOT NULL DEFAULT 0,
        page_no INTEGER NOT NULL DEFAULT 0,
        seq INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT 'ai'
    );
    CREATE INDEX IF NOT EXISTS idx_nav_file ON nav(file_id);
    """)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(blocks)").fetchall()}
    for name, ddl in _BLOCK_EXTRA_COLUMNS.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE blocks ADD COLUMN {name} {ddl}")


def set_meta(conn, key: str, value):
    conn.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def get_meta(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def get_all_meta(conn) -> dict:
    return {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM meta").fetchall()}

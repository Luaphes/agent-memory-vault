"""vault 持久层（SQLite）。"""
import sqlite3
from pathlib import Path

from .config import settings

SCHEMA_SQL = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"

# (表名, 类型标签, 正文字段)
VAULT_TABLES = (
    ("vault_facts", "fact", "content"),
    ("vault_decisions", "decision", "decision"),
    ("vault_knowledge", "knowledge", "content"),
)


def db_path():
    return settings().path("db")


def connect(readonly=False):
    path = db_path()
    if readonly:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(path))


def init_db():
    conn = connect()
    try:
        conn.executescript(SCHEMA_SQL.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()
    return db_path()

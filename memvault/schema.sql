-- vault 持久层（L1）：三类知识条目 + 提取运行记录
-- 每条条目都带 trace_id / agent / scope / project，可追溯到 logs 里的原始事件。

CREATE TABLE IF NOT EXISTS vault_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    category TEXT DEFAULT 'general',
    confidence TEXT DEFAULT 'medium',
    source_session_id TEXT,
    source_profile TEXT DEFAULT 'default',
    extracted_at REAL NOT NULL,
    tags TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    trace_id TEXT,
    agent TEXT,
    scope TEXT,
    project TEXT
);

CREATE TABLE IF NOT EXISTS vault_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    decision TEXT NOT NULL,
    rationale TEXT,
    alternatives TEXT,
    decider TEXT,
    source_session_id TEXT,
    source_profile TEXT DEFAULT 'default',
    extracted_at REAL NOT NULL,
    tags TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    trace_id TEXT,
    agent TEXT,
    scope TEXT,
    project TEXT
);

CREATE TABLE IF NOT EXISTS vault_knowledge (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    content TEXT NOT NULL,
    domain TEXT DEFAULT 'general',
    source_session_id TEXT,
    source_profile TEXT DEFAULT 'default',
    extracted_at REAL NOT NULL,
    tags TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    trace_id TEXT,
    agent TEXT,
    scope TEXT,
    project TEXT
);

-- 每个数据日期只允许成功提交一次；输入或提取器版本变化时拒绝静默重放。
CREATE TABLE IF NOT EXISTS vault_extract_runs (
    target_date TEXT PRIMARY KEY,
    input_sha256 TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    event_count INTEGER NOT NULL,
    batch_count INTEGER NOT NULL,
    item_count INTEGER NOT NULL,
    completed_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vault_facts_session ON vault_facts(source_session_id);
CREATE INDEX IF NOT EXISTS idx_vault_decisions_session ON vault_decisions(source_session_id);
CREATE INDEX IF NOT EXISTS idx_vault_knowledge_session ON vault_knowledge(source_session_id);

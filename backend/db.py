from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_activity TEXT NOT NULL,
    layout_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    format TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    uploaded_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'uploading',
    indexed_records INTEGER NOT NULL DEFAULT 0,
    epoch_fields_json TEXT NOT NULL DEFAULT '[]',
    epoch_text_fields_json TEXT NOT NULL DEFAULT '[]',
    message_types_json TEXT NOT NULL DEFAULT '{}',
    ubx_clock_json TEXT,
    estimated_lines INTEGER NOT NULL DEFAULT 0,
    bytes_read INTEGER NOT NULL DEFAULT 0,
    progress REAL NOT NULL DEFAULT 0,
    duration_ms REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_files_session ON files(session_id);

CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    line_no INTEGER NOT NULL,
    text TEXT NOT NULL,
    source_offset INTEGER,
    source_size INTEGER,
    capture_ns TEXT,
    dlt_clock TEXT
);
CREATE INDEX IF NOT EXISTS idx_records_file_line ON records(file_id, line_no);

CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    file_id TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL DEFAULT '{}',
    regex TEXT NOT NULL DEFAULT '',
    flags TEXT NOT NULL DEFAULT '',
    fields_json TEXT NOT NULL DEFAULT '[]',
    numeric_fields_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    match_count INTEGER NOT NULL DEFAULT 0,
    scanned_count INTEGER NOT NULL DEFAULT 0,
    progress REAL NOT NULL DEFAULT 0,
    duration_ms REAL NOT NULL DEFAULT 0,
    memory_kb INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_profiles_session ON profiles(session_id);

CREATE TABLE IF NOT EXISTS extracted (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    record_id INTEGER,
    line_no INTEGER NOT NULL,
    time_val REAL,
    packet_no INTEGER,
    track TEXT,
    text TEXT NOT NULL,
    data_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_extracted_profile_id ON extracted(profile_id, id);
CREATE INDEX IF NOT EXISTS idx_extracted_profile_time ON extracted(profile_id, time_val);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    duration_ms REAL NOT NULL DEFAULT 0,
    memory_kb INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_session ON jobs(session_id);

CREATE TABLE IF NOT EXISTS bookmarks (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    profile_id TEXT NOT NULL DEFAULT '',
    line_no INTEGER,
    time_val REAL,
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL,
    pin_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_session ON bookmarks(session_id);

CREATE TABLE IF NOT EXISTS shares (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL,
    permission TEXT NOT NULL DEFAULT 'view',
    created_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_shares_token ON shares(token_hash);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_session ON audit(session_id);

CREATE TABLE IF NOT EXISTS someip_layouts (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    fields_json TEXT NOT NULL,
    PRIMARY KEY (session_id, id)
);
CREATE INDEX IF NOT EXISTS idx_someip_layouts_session ON someip_layouts(session_id);

-- A saved workspace configuration is a portable copy of the export JSON
-- (layout + patterns), not a reference to a session. It survives deletion of
-- the session it was saved from and can be applied to any session; window
-- file/profile references are remapped against the target session on load.
CREATE TABLE IF NOT EXISTS config_snapshots (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_session_id TEXT,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_config_snapshots_updated ON config_snapshots(updated_at DESC);

-- LLM endpoints are shared by the team; API keys stay in each user's browser.
CREATE TABLE IF NOT EXISTS llm_endpoints (
    id TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- One AI Insight result per session; a newer request replaces it.
CREATE TABLE IF NOT EXISTS ai_insights (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    requested_at TEXT NOT NULL,
    data_json TEXT NOT NULL
);
"""

PATTERNS_TABLE = """
CREATE TABLE IF NOT EXISTS patterns (
    id TEXT PRIMARY KEY,
    session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'custom',
    config_json TEXT NOT NULL DEFAULT '{}',
    regex TEXT NOT NULL DEFAULT '',
    flags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
)
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=60, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA temp_store=FILE")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA cache_size=-16000")
    return con


def nmea_epochs(con: sqlite3.Connection, file_id: str) -> Iterator[float]:
    """Read the original epoch clock in index order, independent of any window's filters."""
    rows = con.execute("SELECT json_extract(text, '$.timestamp') FROM records WHERE file_id=? ORDER BY line_no",
                       (file_id,))
    for timestamp, in rows:
        yield timestamp


def init_db(db_path: Path | None = None) -> None:
    with connect(db_path) as con:
        con.executescript(SCHEMA)
        # The source session is provenance for config exports, not the pattern's owner.
        # SQLite requires a table rebuild to change the foreign key's delete action.
        con.execute("BEGIN IMMEDIATE")
        if not any(c['name'] == 'pin_json' for c in con.execute('PRAGMA table_info(bookmarks)')):
            con.execute('ALTER TABLE bookmarks ADD COLUMN pin_json TEXT')
        file_columns = {c["name"] for c in con.execute("PRAGMA table_info(files)")}
        if 'epoch_fields_json' not in file_columns:
            con.execute("ALTER TABLE files ADD COLUMN epoch_fields_json TEXT NOT NULL DEFAULT '[]'")
        if 'epoch_text_fields_json' not in file_columns:
            con.execute("ALTER TABLE files ADD COLUMN epoch_text_fields_json TEXT NOT NULL DEFAULT '[]'")
        if 'message_types_json' not in file_columns:
            con.execute("ALTER TABLE files ADD COLUMN message_types_json TEXT NOT NULL DEFAULT '{}'")
        if 'ubx_clock_json' not in file_columns:
            con.execute('ALTER TABLE files ADD COLUMN ubx_clock_json TEXT')
        columns = {c["name"] for c in con.execute("PRAGMA table_info(records)")}
        if "source_offset" not in columns:
            con.execute("ALTER TABLE records ADD COLUMN source_offset INTEGER")
            con.execute("ALTER TABLE records ADD COLUMN source_size INTEGER")
        if "capture_ns" not in columns:
            # PCAPNG clocks can exceed SQLite's signed 64-bit integer range.
            con.execute("ALTER TABLE records ADD COLUMN capture_ns TEXT")
        if "dlt_clock" not in columns:
            con.execute("ALTER TABLE records ADD COLUMN dlt_clock TEXT")
        extracted = {c['name'] for c in con.execute('PRAGMA table_info(extracted)')}
        if 'record_id' not in extracted:
            con.execute("ALTER TABLE extracted ADD COLUMN record_id INTEGER")
        if 'packet_no' not in extracted:
            con.execute('ALTER TABLE extracted ADD COLUMN packet_no INTEGER')
            con.execute('ALTER TABLE extracted ADD COLUMN track TEXT')
        job_columns = {c["name"] for c in con.execute("PRAGMA table_info(jobs)")}
        if "cancel_requested" not in job_columns:
            con.execute("ALTER TABLE jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
        migrate = any(fk["on_delete"] == "CASCADE" for fk in con.execute("PRAGMA foreign_key_list(patterns)"))
        if migrate:
            con.execute("ALTER TABLE patterns RENAME TO session_patterns")
        con.execute(PATTERNS_TABLE)
        if migrate:
            con.execute("INSERT INTO patterns SELECT * FROM session_patterns")
            con.execute("DROP TABLE session_patterns")
        con.execute("CREATE INDEX IF NOT EXISTS idx_patterns_session ON patterns(session_id)")


def touch_session(con: sqlite3.Connection, session_id: str) -> None:
    ts = utc_now()
    con.execute(
        "UPDATE sessions SET updated_at=?, last_activity=? WHERE id=?",
        (ts, ts, session_id),
    )

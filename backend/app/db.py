import sqlite3
from .config import DB_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS sessions(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '', created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, last_activity TEXT NOT NULL, layout_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS files(
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 name TEXT NOT NULL, path TEXT NOT NULL, format TEXT NOT NULL, size_bytes INTEGER NOT NULL,
 uploaded_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'uploading', indexed_records INTEGER DEFAULT 0,
 estimated_lines INTEGER, error TEXT DEFAULT '', progress REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_files_session ON files(session_id);
CREATE TABLE IF NOT EXISTS records(
 id INTEGER PRIMARY KEY AUTOINCREMENT, file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
 line_no INTEGER NOT NULL, text TEXT NOT NULL, timestamp TEXT, meta_json TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_records_file ON records(file_id,line_no);
CREATE TABLE IF NOT EXISTS profiles(
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 name TEXT NOT NULL, regex TEXT NOT NULL, flags TEXT DEFAULT '', file_ids_json TEXT DEFAULT '[]',
 timestamp_field TEXT DEFAULT '', fields_json TEXT DEFAULT '[]', status TEXT NOT NULL DEFAULT 'pending',
 match_count INTEGER DEFAULT 0, error TEXT DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_profiles_session ON profiles(session_id);
CREATE TABLE IF NOT EXISTS extracted(
 id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
 record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
 file_id TEXT NOT NULL, line_no INTEGER NOT NULL, data_json TEXT NOT NULL, event INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_extracted_profile ON extracted(profile_id,id);
CREATE TABLE IF NOT EXISTS patterns(
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 name TEXT NOT NULL, regex TEXT NOT NULL, flags TEXT DEFAULT '', config_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS annotations(
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 timestamp TEXT DEFAULT '', profile_id TEXT DEFAULT '', record_id INTEGER, note TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shares(
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 token_hash TEXT NOT NULL, permission TEXT NOT NULL DEFAULT 'view', created_at TEXT NOT NULL, revoked INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit(
 id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 action TEXT NOT NULL, details_json TEXT DEFAULT '{}', created_at TEXT NOT NULL
);
"""

def connect():
    con=sqlite3.connect(DB_PATH, timeout=60)
    con.row_factory=sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA temp_store=FILE")
    con.execute("PRAGMA cache_size=-16000")
    return con

def init_db():
    with connect() as con:
        con.executescript(SCHEMA)
        # Backward-compatible migration for workspaces created before the
        # guided matcher: preserve the builder settings for reusable patterns.
        columns = {row[1] for row in con.execute("PRAGMA table_info(patterns)")}
        if "config_json" not in columns:
            con.execute("ALTER TABLE patterns ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'")

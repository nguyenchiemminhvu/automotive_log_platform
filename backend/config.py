from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).resolve()
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "platform.sqlite3"))).resolve()
STATIC_DIR = Path(os.getenv("STATIC_DIR", str(BASE_DIR / "frontend" / "dist"))).resolve()

RETENTION_DAYS = max(14, int(os.getenv("RETENTION_DAYS", "14")))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "2000"))
SORT_CHUNK_SIZE = int(os.getenv("SORT_CHUNK_SIZE", "25000"))
UPLOAD_CHUNK_SIZE = int(os.getenv("UPLOAD_CHUNK_SIZE", str(4 * 1024 * 1024)))
MAX_LINE_BYTES = int(os.getenv("MAX_LINE_BYTES", str(1024 * 1024)))
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", str(100 * 1024**3)))
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000,http://localhost:8080",
    ).split(",")
    if origin.strip()
]

DATA_DIR.mkdir(parents=True, exist_ok=True)
(DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)
(DATA_DIR / "tmp").mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

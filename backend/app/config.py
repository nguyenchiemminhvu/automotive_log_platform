from pathlib import Path
import os

DATA_DIR = Path(os.getenv("DATA_DIR", "./data")).resolve()
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "platform.sqlite3"))).resolve()
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "7"))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "2000"))
MAX_LINE_BYTES = int(os.getenv("MAX_LINE_BYTES", str(1024 * 1024)))
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", str(100 * 1024**3)))
CORS_ORIGINS = [x.strip() for x in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:8080").split(",") if x.strip()]
DATA_DIR.mkdir(parents=True, exist_ok=True)
(DB_PATH.parent).mkdir(parents=True, exist_ok=True)

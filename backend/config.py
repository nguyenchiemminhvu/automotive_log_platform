from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data"))).resolve()
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "platform.sqlite3"))).resolve()
STATIC_DIR = Path(os.getenv("STATIC_DIR", str(BASE_DIR / "frontend" / "dist"))).resolve()

MIN_RETENTION_DAYS = 14
RETENTION_DAYS = max(MIN_RETENTION_DAYS, int(os.getenv("RETENTION_DAYS", str(MIN_RETENTION_DAYS))))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "2000"))
JOB_WORKERS = max(1, int(os.getenv("JOB_WORKERS", "4")))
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
# AI Insight outbound requests. An empty host list allows any non-blocked address.
AI_ALLOWED_HOSTS = [host.strip().lower() for host in os.getenv("AI_ALLOWED_HOSTS", "").split(",") if host.strip()]
AI_ALLOW_LOOPBACK = os.getenv("AI_ALLOW_LOOPBACK", "").lower() in ("1", "true", "yes")

# Report delivery. Microsoft Graph acts as the signed-in user, so there is no client secret.
GRAPH_TENANT_ID = os.getenv("GRAPH_TENANT_ID", "").strip()
GRAPH_CLIENT_ID = os.getenv("GRAPH_CLIENT_ID", "").strip()
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT") or 587)
SMTP_SECURITY = (os.getenv("SMTP_SECURITY") or "starttls").strip().lower()
if SMTP_SECURITY not in ("starttls", "ssl", "none"):
    raise ValueError("SMTP_SECURITY must be starttls, ssl or none")
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", "").strip()
# Recipient domains. Empty means any for Graph and the sender's domain for SMTP; "*" means any.
EMAIL_ALLOWED_DOMAINS = [d.strip().lower() for d in os.getenv("EMAIL_ALLOWED_DOMAINS", "").split(",") if d.strip()]
TEAMS_DESTINATIONS_FILE = Path(os.getenv("TEAMS_DESTINATIONS_FILE") or DATA_DIR / "teams_destinations.json")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
REPORT_LINK_DAYS = max(1, int(os.getenv("REPORT_LINK_DAYS") or 7))
# Keep below the Nginx client_max_body_size.
MAX_REPORT_BYTES = 50 * 1024 * 1024

DATA_DIR.mkdir(parents=True, exist_ok=True)
(DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)
(DATA_DIR / "tmp").mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

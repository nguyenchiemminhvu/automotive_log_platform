"""Expiring download links, for a Teams webhook that cannot carry a file.

Reports are kept inside the session's upload folder, so deleting the session removes them.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import shutil
import time
from pathlib import Path

from .. import config

_SESSION_ID = re.compile(r"[0-9a-f-]{36}")


def _folder(session_id: str, token: str) -> Path:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return config.DATA_DIR / "uploads" / session_id / "report_links" / digest


def _expired(path: Path) -> bool:
    return time.time() - path.stat().st_mtime > config.REPORT_LINK_DAYS * 86400


def create(session_id: str, name: str, report: bytes) -> str:
    token = secrets.token_urlsafe(24)
    folder = _folder(session_id, token)
    folder.mkdir(parents=True)
    (folder / name).write_bytes(report)
    return token


def find(session_id: str, token: str) -> Path | None:
    if not _SESSION_ID.fullmatch(session_id):
        return None
    folder = _folder(session_id, token)
    if not folder.is_dir():
        return None
    return next((path for path in folder.iterdir() if path.is_file() and not _expired(path)), None)


def purge_expired() -> None:
    for folder in (config.DATA_DIR / "uploads").glob("*/report_links/*"):
        if all(_expired(path) for path in folder.iterdir()):
            shutil.rmtree(folder, ignore_errors=True)

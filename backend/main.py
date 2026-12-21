"""FastAPI server for the Automotive Log Analysis & Visualization Platform."""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import uuid
from contextlib import ExitStack, asynccontextmanager
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import Any, Iterator, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, HTTPException, Query, Request
from starlette.datastructures import UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, FiniteFloat

from . import config, db, extsort, jobs, log_text, parsers, someip_layouts, templates

_BATCH_ID_RX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_MAX_LAYOUT_UPLOAD_BYTES = 512 * 1024 * 1024
_MAX_LAYOUT_UPLOAD_FILES = 5000


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class SessionIn(BaseModel):
    name: str = "New analysis session"
    description: str = ""


class SessionPatch(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    layout: Optional[dict[str, Any]] = None


class UploadStartIn(BaseModel):
    name: str
    size_bytes: int = Field(default=0, ge=0)
    format: Optional[str] = None


class UploadCompleteIn(BaseModel):
    format_override: Optional[str] = None
    sync: bool = False


class FilePatchIn(BaseModel):
    format: str
    sync: bool = False


class MatcherCompileIn(BaseModel):
    config: dict[str, Any]


class CandidatesIn(BaseModel):
    file_id: str = ""
    criteria: list[dict[str, Any]] = Field(default_factory=list)
    criteria_mode: str = "all"
    case_sensitive: bool = False
    limit: int = Field(default=200, ge=1, le=2000)


class PreviewIn(BaseModel):
    file_id: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=100, ge=1, le=1000)
    scan_limit: int = Field(default=3000, ge=1, le=20000)


class ProfileIn(BaseModel):
    name: str = "Analysis Profile"
    file_id: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    sync: bool = False


class LogSelectionIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=10000)
    time_zone: str = Field(default="", max_length=100)
    utc_offset_minutes: int = Field(default=0, ge=-840, le=840)


class AnalyzeIn(BaseModel):
    kind: str = "statistics"  # statistics | jitter | sketch
    field: str = ""
    x: str = "time"
    period: float = 1000.0
    tolerance: float = 25.0
    debounce: float = 0.0
    counter: str = ""
    modulus: int = 65536
    window: int = 30
    alpha: float = 0.2
    bins: int = 25
    k: int = 10
    probe: str = ""
    low: Optional[float] = None
    high: Optional[float] = None


class CompareIn(BaseModel):
    profile_ids: list[str]
    timeline: bool = False
    x: str = "time"
    field: str = ""
    period: float = 1000.0
    tolerance: float = 25.0
    limit: int = Field(default=1500, ge=50, le=5000)


class PatternIn(BaseModel):
    name: str
    category: str = "custom"
    config: dict[str, Any] = Field(default_factory=dict)
    regex: str = ""
    flags: str = ""


class PatternRenameIn(BaseModel):
    name: str


class ChartPin(BaseModel):
    window_id: str = Field(min_length=1)
    plot: str = Field(min_length=1)
    series: str
    row_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    x: FiniteFloat
    y: FiniteFloat


class BookmarkEdit(BaseModel):
    note: str


class BookmarkIn(BaseModel):
    profile_id: str = ""
    line_no: Optional[int] = None
    time_val: Optional[float] = None
    label: str = ""
    note: str
    pin: ChartPin | None = None


class ShareIn(BaseModel):
    permission: str = "view"  # view | collaborate


class ConfigImportIn(BaseModel):
    layout: Optional[dict[str, Any]] = None
    patterns: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Lifecycle & retention cleanup
# ---------------------------------------------------------------------------

def cleanup_expired_sessions(retention_days: int | None = None) -> int:
    """Delete sessions inactive for longer than retention_days (>=14)."""
    days = max(14, retention_days if retention_days is not None else config.RETENTION_DAYS)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    removed = 0
    with db.connect() as con:
        rows = con.execute(
            "SELECT id FROM sessions WHERE last_activity < ?",
            (cutoff,),
        ).fetchall()
        for row in rows:
            sid = row["id"]
            _delete_session_files(sid)
            con.execute("DELETE FROM sessions WHERE id=?", (sid,))
            removed += 1
    return removed


def _delete_session_files(session_id: str) -> None:
    session_dir = config.DATA_DIR / "uploads" / session_id
    if session_dir.exists():
        shutil.rmtree(session_dir, ignore_errors=True)


async def _cleanup_loop() -> None:
    while True:
        try:
            cleanup_expired_sessions()
        except Exception:
            pass
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    cleanup_expired_sessions()
    task = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Tracebay · Automotive Log Analysis Platform", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _audit(session_id: str, action: str, details: dict[str, Any] | None = None) -> None:
    with db.connect() as con:
        con.execute(
            "INSERT INTO audit(session_id, action, details_json, created_at) VALUES(?,?,?,?)",
            (session_id, action, json.dumps(details or {}, ensure_ascii=False), db.utc_now()),
        )


def _session_or_404(sid: str) -> dict[str, Any]:
    with db.connect() as con:
        row = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Session not found")
    item = dict(row)
    item["layout"] = json.loads(item.pop("layout_json") or "{}")
    return item


def _file_info(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["epoch_fields"] = json.loads(item.pop("epoch_fields_json"))
    item['epoch_text_fields'] = json.loads(item.pop('epoch_text_fields_json'))
    item['message_types'] = json.loads(item.pop('message_types_json'))
    clock = item.pop('ubx_clock_json')
    if clock:
        item['ubx_clock'] = json.loads(clock)
    return item


def _file_or_404(fid: str) -> dict[str, Any]:
    with db.connect() as con:
        row = con.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    return _file_info(row)


def _profile_or_404(pid: str) -> dict[str, Any]:
    with db.connect() as con:
        row = con.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Profile not found")
    item = dict(row)
    item["config"] = json.loads(item.pop("config_json") or "{}")
    item["fields"] = json.loads(item.pop("fields_json") or "[]")
    item["numeric_fields"] = json.loads(item.pop("numeric_fields_json") or "[]")
    return item


def _sanitize_filename(name: str) -> str:
    clean = Path(name).name.strip().replace("\x00", "")
    return clean or "upload.log"


def _row_from_extracted(rec: sqlite3.Row, with_ids: bool = False) -> dict[str, Any]:
    data = json.loads(rec["data_json"] or "{}")
    out: dict[str, Any] = {
        "line": int(rec["line_no"]),
        "time": float(rec["time_val"]) if rec["time_val"] is not None else None,
        "text": rec["text"],
    }
    for k, v in data.items():
        if k not in ("line", "text"):
            out[k] = v
    if with_ids:
        # '@' cannot collide with a user-defined capture name. Line numbers can repeat across files.
        out["@id"] = rec["id"]
    return out


def _iter_profile_rows(
    profile_id: str,
    *,
    with_ids: bool = False,
    contains: str = "",
    time_min: float | None = None,
    time_max: float | None = None,
) -> Iterator[dict[str, Any]]:
    con = db.connect()
    try:
        clauses = ["profile_id=?"]
        params: list[Any] = [profile_id]
        if contains:
            clauses.append("(text LIKE ? OR data_json LIKE ?)")
            like = f"%{contains}%"
            params.extend([like, like])
        if time_min is not None:
            clauses.append("time_val IS NOT NULL AND time_val >= ?")
            params.append(float(time_min))
        if time_max is not None:
            clauses.append("time_val IS NOT NULL AND time_val <= ?")
            params.append(float(time_max))
        columns = "id, line_no, time_val, text, data_json" if with_ids else "line_no, time_val, text, data_json"
        sql = f"SELECT {columns} FROM extracted WHERE {' AND '.join(clauses)} ORDER BY id ASC"
        cur = con.execute(sql, params)
        while True:
            batch = cur.fetchmany(config.BATCH_SIZE)
            if not batch:
                break
            for rec in batch:
                yield _row_from_extracted(rec, with_ids)
    finally:
        con.close()


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _merge_candidates(lines: list[str]) -> list[dict[str, Any]]:
    from . import matcher as matcher_mod

    merged: dict[tuple, dict[str, Any]] = {}
    order: list[tuple] = []
    for line in lines:
        try:
            items = matcher_mod.candidates(line)
        except Exception:
            continue
        for cand in items:
            key = (
                cand.get("field_name", ""),
                cand.get("source_label", ""),
                cand.get("value_type", ""),
                cand.get("position"),
                cand.get("occurrence"),
            )
            if key not in merged:
                entry = dict(cand)
                entry["hits"] = 1
                merged[key] = entry
                order.append(key)
            else:
                merged[key]["hits"] += 1
    out = [merged[k] for k in order]
    out.sort(key=lambda item: (-item["hits"], 0 if item.get("value_type") == "timestamp" else 1, item.get("field_name", "")))
    return out[:80]


# ---------------------------------------------------------------------------
# Health & admin
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health() -> dict[str, Any]:
    with db.connect() as con:
        active_jobs = con.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
        session_count = con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    return {
        "status": "ok",
        "service": "tracebay",
        "retention_days": config.RETENTION_DAYS,
        "memory_kb": jobs.current_rss_kb(),
        "active_jobs": active_jobs,
        "sessions": session_count,
    }


@app.post("/api/admin/cleanup")
def admin_cleanup(retention_days: Optional[int] = Query(default=None, ge=14)) -> dict[str, Any]:
    removed = cleanup_expired_sessions(retention_days)
    return {"removed_sessions": removed, "retention_days": retention_days or config.RETENTION_DAYS}


@app.get("/api/templates")
def list_templates() -> list[dict[str, Any]]:
    return templates.BUILTIN_TEMPLATES


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

@app.get("/api/sessions")
def list_sessions(names_only: bool = False) -> list[dict[str, Any]]:
    with db.connect() as con:
        if names_only:
            return [dict(row) for row in con.execute("SELECT id, name FROM sessions ORDER BY last_activity DESC")]
        rows = con.execute(
            "SELECT s.*, "
            "(SELECT COUNT(*) FROM files f WHERE f.session_id=s.id) AS file_count, "
            "(SELECT COUNT(*) FROM profiles p WHERE p.session_id=s.id) AS profile_count, "
            "(SELECT COALESCE(SUM(size_bytes),0) FROM files f WHERE f.session_id=s.id) AS total_bytes "
            "FROM sessions s ORDER BY s.last_activity DESC"
        ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        item["layout"] = json.loads(item.pop("layout_json") or "{}")
        result.append(item)
    return result


@app.post("/api/sessions")
def create_session(body: SessionIn) -> dict[str, Any]:
    sid = str(uuid.uuid4())
    ts = db.utc_now()
    name = body.name.strip() or "New analysis session"
    with db.connect() as con:
        con.execute(
            "INSERT INTO sessions(id, name, description, created_at, updated_at, last_activity, layout_json) "
            "VALUES(?,?,?,?,?,?,?)",
            (sid, name, body.description, ts, ts, ts, "{}"),
        )
    _audit(sid, "session.create", {"name": name})
    return get_session(sid)


@app.get("/api/sessions/{sid}")
def get_session(sid: str) -> dict[str, Any]:
    session = _session_or_404(sid)
    with db.connect() as con:
        db.touch_session(con, sid)
        files = [
            _file_info(r)
            for r in con.execute("SELECT * FROM files WHERE session_id=? ORDER BY uploaded_at DESC", (sid,)).fetchall()
        ]
        profiles_raw = con.execute(
            "SELECT * FROM profiles WHERE session_id=? ORDER BY created_at DESC", (sid,)
        ).fetchall()
        profiles = []
        for r in profiles_raw:
            p = dict(r)
            p["config"] = json.loads(p.pop("config_json") or "{}")
            p["fields"] = json.loads(p.pop("fields_json") or "[]")
            p["numeric_fields"] = json.loads(p.pop("numeric_fields_json") or "[]")
            profiles.append(p)
        patterns = []
        for r in con.execute("SELECT * FROM patterns ORDER BY created_at DESC"):
            pat = dict(r)
            pat["config"] = json.loads(pat.pop("config_json") or "{}")
            patterns.append(pat)
        bookmarks = []
        for r in con.execute("SELECT * FROM bookmarks WHERE session_id=? ORDER BY created_at DESC", (sid,)):
            bookmark = dict(r)
            pin = bookmark.pop('pin_json')
            bookmark['pin'] = json.loads(pin) if pin else None
            bookmarks.append(bookmark)
        shares = [
            dict(r)
            for r in con.execute(
                "SELECT id, session_id, permission, created_at, revoked FROM shares WHERE session_id=? ORDER BY created_at DESC",
                (sid,),
            ).fetchall()
        ]
        recent_jobs = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM jobs WHERE session_id=? ORDER BY updated_at DESC LIMIT 20", (sid,)
            ).fetchall()
        ]
    session["files"] = files
    session["profiles"] = profiles
    session["patterns"] = patterns
    session["bookmarks"] = bookmarks
    session["shares"] = shares
    session["jobs"] = recent_jobs
    session["someip_sources"] = someip_layouts.list_sources(sid)
    session["retention_days"] = config.RETENTION_DAYS
    return session


@app.patch("/api/sessions/{sid}")
def patch_session(sid: str, body: SessionPatch) -> dict[str, Any]:
    _session_or_404(sid)
    sets: list[str] = ["updated_at=?", "last_activity=?"]
    ts = db.utc_now()
    vals: list[Any] = [ts, ts]
    changed: dict[str, Any] = {}
    if body.name is not None:
        clean_name = body.name.strip()
        if not clean_name:
            raise HTTPException(status_code=400, detail="Session name cannot be empty")
        sets.append("name=?")
        vals.append(clean_name)
        changed["name"] = clean_name
    if body.description is not None:
        sets.append("description=?")
        vals.append(body.description)
        changed["description"] = True
    if body.layout is not None:
        sets.append("layout_json=?")
        vals.append(json.dumps(body.layout, ensure_ascii=False))
        changed["layout"] = True
    vals.append(sid)
    with db.connect() as con:
        con.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id=?", vals)
    if changed:
        _audit(sid, "session.update", changed)
    return get_session(sid)


@app.delete("/api/sessions/{sid}")
def delete_session(sid: str) -> dict[str, Any]:
    _session_or_404(sid)
    with db.connect() as con:
        file_rows = con.execute("SELECT path FROM files WHERE session_id=?", (sid,)).fetchall()
        con.execute("DELETE FROM sessions WHERE id=?", (sid,))
    for row in file_rows:
        try:
            Path(row["path"]).unlink(missing_ok=True)
        except OSError:
            pass
    _delete_session_files(sid)
    return {"deleted": True, "session_id": sid}


@app.get("/api/sessions/{sid}/export-config")
def export_session_config(sid: str) -> dict[str, Any]:
    session = get_session(sid)
    return {
        "version": 1,
        "exported_at": db.utc_now(),
        "name": session["name"],
        "description": session["description"],
        "layout": session["layout"],
        "patterns": [
            {
                "name": p["name"],
                "category": p["category"],
                "config": p["config"],
                "regex": p["regex"],
                "flags": p["flags"],
            }
            for p in session["patterns"]
            if p["session_id"] == sid
        ],
    }


@app.post("/api/sessions/{sid}/import-config")
def import_session_config(sid: str, body: ConfigImportIn) -> dict[str, Any]:
    _session_or_404(sid)
    ts = db.utc_now()
    with db.connect() as con:
        if body.layout is not None:
            con.execute(
                "UPDATE sessions SET layout_json=?, updated_at=?, last_activity=? WHERE id=?",
                (json.dumps(body.layout, ensure_ascii=False), ts, ts, sid),
            )
        for pat in body.patterns:
            pid = str(uuid.uuid4())
            con.execute(
                "INSERT INTO patterns(id, session_id, name, category, config_json, regex, flags, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    pid,
                    sid,
                    str(pat.get("name") or "Imported Pattern"),
                    str(pat.get("category") or "imported"),
                    json.dumps(pat.get("config") or {}, ensure_ascii=False),
                    str(pat.get("regex") or ""),
                    str(pat.get("flags") or ""),
                    ts,
                ),
            )
    _audit(sid, "session.import_config", {"patterns": len(body.patterns)})
    return get_session(sid)


# ---------------------------------------------------------------------------
# Uploads & files
# ---------------------------------------------------------------------------

def _check_extension(name: str, fmt: str) -> None:
    if fmt == "NMEA" and Path(name).suffix.lower() != ".nmea":
        raise HTTPException(status_code=400, detail="NMEA requires a .nmea file")


@app.post("/api/sessions/{sid}/uploads/start")
def start_upload(sid: str, body: UploadStartIn) -> dict[str, Any]:
    _session_or_404(sid)
    if body.size_bytes > config.MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds maximum supported size")
    uid = str(uuid.uuid4())
    clean_name = _sanitize_filename(body.name)
    fmt = (body.format or "AUTO").upper()
    _check_extension(clean_name, fmt)
    upload_dir = config.DATA_DIR / "uploads" / sid
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / f"{uid}_{clean_name}"
    dest.touch()
    with db.connect() as con:
        con.execute(
            "INSERT INTO files(id, session_id, name, path, format, size_bytes, uploaded_at, status) "
            "VALUES(?,?,?,?,?,?,?, 'uploading')",
            (uid, sid, clean_name, str(dest), fmt, body.size_bytes, db.utc_now()),
        )
        db.touch_session(con, sid)
    return {"upload_id": uid, "file_id": uid, "chunk_size": config.UPLOAD_CHUNK_SIZE}


@app.put("/api/uploads/{uid}/chunk")
async def upload_chunk(uid: str, request: Request, offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
    row = _file_or_404(uid)
    path = Path(row["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with path.open("r+b" if path.exists() else "wb") as fh:
        fh.seek(offset)
        async for part in request.stream():
            if part:
                fh.write(part)
                written += len(part)
    total_size = path.stat().st_size
    with db.connect() as con:
        con.execute("UPDATE files SET size_bytes=? WHERE id=?", (max(row["size_bytes"], total_size), uid))
    return {"received": written, "next_offset": offset + written, "size_bytes": total_size}


@app.post("/api/uploads/{uid}/complete")
def complete_upload(uid: str, body: UploadCompleteIn | None = None) -> dict[str, Any]:
    row = _file_or_404(uid)
    path = Path(row["path"])
    if not path.exists():
        raise HTTPException(status_code=400, detail="Uploaded file data not found on disk")
    size = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(4096)

    override = ((body.format_override if body else None) or row["format"]).upper()
    _check_extension(row["name"], override)
    fmt = override if override in parsers.FORMATS else parsers.detect_format(row["name"], head)

    with db.connect() as con:
        con.execute(
            "UPDATE files SET format=?, size_bytes=?, status='queued', progress=0, error='' WHERE id=?",
            (fmt, size, uid),
        )
        db.touch_session(con, row["session_id"])

    _audit(row["session_id"], "file.upload", {"file_id": uid, "name": row["name"], "format": fmt, "size_bytes": size})

    if body and body.sync:
        jid = jobs.create_job(row["session_id"], "index", uid)
        jobs.run_index_file(uid, jid)
        updated = _file_or_404(uid)
        return {"file": updated, "file_id": uid, "job_id": jid, "format": fmt, "status": updated["status"]}

    jid = jobs.submit_index_file(row["session_id"], uid)
    return {"file_id": uid, "job_id": jid, "format": fmt, "status": "queued"}


@app.post("/api/sessions/{sid}/upload")
async def direct_upload(
    sid: str,
    request: Request,
    name: str = Query(...),
    format: Optional[str] = Query(default=None),
    sync: bool = Query(default=False),
) -> dict[str, Any]:
    """Stream raw file bytes directly into a session file and trigger indexing."""
    _session_or_404(sid)
    uid = str(uuid.uuid4())
    clean_name = _sanitize_filename(name)
    override = (format or "").upper()
    _check_extension(clean_name, override)
    upload_dir = config.DATA_DIR / "uploads" / sid
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / f"{uid}_{clean_name}"

    size = 0
    head = bytearray()
    with dest.open("wb") as fh:
        async for chunk in request.stream():
            if not chunk:
                continue
            if len(head) < 4096:
                head.extend(chunk[: 4096 - len(head)])
            fh.write(chunk)
            size += len(chunk)

    fmt = override if override in parsers.FORMATS else parsers.detect_format(clean_name, bytes(head))
    with db.connect() as con:
        con.execute(
            "INSERT INTO files(id, session_id, name, path, format, size_bytes, uploaded_at, status) "
            "VALUES(?,?,?,?,?,?,?, 'queued')",
            (uid, sid, clean_name, str(dest), fmt, size, db.utc_now()),
        )
        db.touch_session(con, sid)

    _audit(sid, "file.upload", {"file_id": uid, "name": clean_name, "format": fmt, "size_bytes": size})

    if sync:
        jid = jobs.create_job(sid, "index", uid)
        jobs.run_index_file(uid, jid)
        updated = _file_or_404(uid)
        return {"file": updated, "file_id": uid, "job_id": jid, "format": fmt, "status": updated["status"]}

    jid = jobs.submit_index_file(sid, uid)
    return {"file_id": uid, "job_id": jid, "format": fmt, "status": "queued"}


@app.get("/api/files/{fid}")
def get_file(fid: str) -> dict[str, Any]:
    return _file_or_404(fid)


@app.patch("/api/files/{fid}")
def patch_file_format(fid: str, body: FilePatchIn) -> dict[str, Any]:
    row = _file_or_404(fid)
    fmt = body.format.upper()
    if fmt not in parsers.FORMATS:
        raise HTTPException(status_code=400, detail=f"Unsupported format; use {', '.join(parsers.FORMATS)}")
    _check_extension(row["name"], fmt)
    with db.connect() as con:
        con.execute("UPDATE files SET format=?, status='queued', progress=0, error='' WHERE id=?", (fmt, fid))
    _audit(row["session_id"], "file.override_format", {"file_id": fid, "format": fmt})
    if body.sync:
        jid = jobs.create_job(row["session_id"], "index", fid)
        jobs.run_index_file(fid, jid)
        return {"file": _file_or_404(fid), "job_id": jid}
    jid = jobs.submit_index_file(row["session_id"], fid)
    return {"file": _file_or_404(fid), "job_id": jid}


@app.delete("/api/files/{fid}")
def delete_file(fid: str) -> dict[str, Any]:
    row = _file_or_404(fid)
    with db.connect() as con:
        con.execute("DELETE FROM files WHERE id=?", (fid,))
    try:
        Path(row["path"]).unlink(missing_ok=True)
    except OSError:
        pass
    _audit(row["session_id"], "file.delete", {"file_id": fid, "name": row["name"]})
    return {"deleted": True, "file_id": fid}


@app.get("/api/files/{fid}/sample")
def sample_file(fid: str, limit: int = Query(default=40, ge=1, le=500)) -> dict[str, Any]:
    row = _file_or_404(fid)
    with db.connect() as con:
        recs = con.execute(
            "SELECT line_no, text FROM records WHERE file_id=? ORDER BY id ASC LIMIT ?",
            (fid, limit),
        ).fetchall()
    lines = [r["text"] for r in recs]
    cands = _merge_candidates(lines)
    return {
        "file": row,
        "lines": [{"line": int(r["line_no"]), "text": r["text"]} for r in recs],
        "candidates": cands,
    }


@app.get("/api/files/{fid}/someip-messages")
def list_file_someip_messages(fid: str, limit: int = Query(default=25000, ge=1, le=200000)) -> dict[str, Any]:
    row = _file_or_404(fid)
    if row["format"] != "PCAP":
        return {"file_id": fid, "messages": []}
    return {"file_id": fid, "messages": someip_layouts.scan_pcap_messages(fid, limit=limit)}


# ---------------------------------------------------------------------------
# SOME/IP payload layout catalogs (ARXML folder, Wireshark DB, CSV offset table)
# ---------------------------------------------------------------------------

def _stage_dir(sid: str, batch_id: str) -> Path:
    if not _BATCH_ID_RX.fullmatch(batch_id):
        raise HTTPException(status_code=400, detail="Invalid upload batch_id")
    return config.DATA_DIR / "tmp" / f"someip_{sid}_{batch_id}"


def _append_staged_files(stage_dir: Path, uploads: list[tuple[str, UploadFile]]) -> int:
    stage_dir.mkdir(parents=True, exist_ok=True)
    manifest = stage_dir / "manifest.jsonl"
    existing_count = 0
    total_bytes = 0
    if manifest.exists():
        with manifest.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    existing_count += 1
        for child in stage_dir.iterdir():
            if child.suffix == ".bin":
                total_bytes += child.stat().st_size
    if existing_count + len(uploads) > _MAX_LAYOUT_UPLOAD_FILES:
        raise HTTPException(status_code=400, detail=f"Too many files (max {_MAX_LAYOUT_UPLOAD_FILES}).")
    seq = existing_count
    with manifest.open("a", encoding="utf-8") as mfh:
        for rel_path, upload in uploads:
            seq += 1
            dest = stage_dir / f"{seq:06d}.bin"
            upload.file.seek(0)
            written = 0
            with dest.open("wb") as out:
                while True:
                    chunk = upload.file.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    total_bytes += len(chunk)
                    if total_bytes > _MAX_LAYOUT_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail="Uploaded definitions exceed the 512 MB limit.")
                    out.write(chunk)
            mfh.write(json.dumps({"seq": seq, "path": rel_path}, ensure_ascii=False) + "\n")
    return seq


@app.post("/api/sessions/{sid}/someip-layouts/import")
async def import_someip_layouts(
    sid: str,
    request: Request,
    kind: str = Query(..., pattern="^(arxml|wireshark|csv)$"),
    batch_id: Optional[str] = Query(default=None),
    final: bool = Query(default=True),
) -> dict[str, Any]:
    _session_or_404(sid)
    form = await request.form(
        max_files=_MAX_LAYOUT_UPLOAD_FILES,
        max_fields=_MAX_LAYOUT_UPLOAD_FILES * 2 + 16,
        max_part_size=64 * 1024 * 1024,
    )
    raw_files = [item for item in form.getlist("files") if isinstance(item, UploadFile)]
    raw_paths = [str(item) for item in form.getlist("paths")]
    uploads: list[tuple[str, UploadFile]] = []
    for idx, up in enumerate(raw_files):
        rel = raw_paths[idx] if idx < len(raw_paths) and raw_paths[idx].strip() else (up.filename or "upload")
        uploads.append((rel, up))

    stage_dir: Path | None = None
    try:
        if batch_id or not final:
            bid = batch_id or str(uuid.uuid4())
            stage_dir = _stage_dir(sid, bid)
            staged_count = _append_staged_files(stage_dir, uploads)
            if not final:
                return {"batch_id": bid, "received": len(uploads), "staged_files": staged_count}
            manifest = stage_dir / "manifest.jsonl"
            if not manifest.exists():
                raise HTTPException(status_code=400, detail="No files were uploaded for this import.")
            entries = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
            with ExitStack() as stack:
                items = [
                    (entry["path"], stack.enter_context((stage_dir / f"{entry['seq']:06d}.bin").open("rb")))
                    for entry in entries
                ]
                layouts = someip_layouts.import_layouts(sid, kind, items)
        else:
            if not uploads:
                raise HTTPException(status_code=400, detail="Select at least one definition file.")
            items = []
            total_bytes = 0
            for rel, up in uploads:
                up.file.seek(0, os.SEEK_END)
                total_bytes += up.file.tell()
                if total_bytes > _MAX_LAYOUT_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Uploaded definitions exceed the 512 MB limit.")
                up.file.seek(0)
                items.append((rel, up.file))
            layouts = someip_layouts.import_layouts(sid, kind, items)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        for _, up in uploads:
            await up.close()
        if stage_dir is not None and final:
            shutil.rmtree(stage_dir, ignore_errors=True)

    _audit(sid, "someip_layouts.import", {"kind": kind, "imported": len(layouts)})
    return {
        "imported": len(layouts),
        "layouts": layouts,
        "sources": someip_layouts.list_sources(sid),
    }


@app.get("/api/sessions/{sid}/someip-layouts")
def list_someip_layouts(
    sid: str,
    service_id: Optional[str] = Query(default=None),
    method_id: Optional[str] = Query(default=None),
    kind: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    _session_or_404(sid)
    layouts = someip_layouts.list_layouts(
        sid,
        service_id=service_id,
        method_id=method_id,
        kind=kind,
        source=source,
        q=q,
    )
    return {
        "layouts": layouts,
        "sources": someip_layouts.list_sources(sid),
    }


@app.get("/api/sessions/{sid}/someip-layouts/{layout_id}")
def get_someip_layout(sid: str, layout_id: str) -> dict[str, Any]:
    _session_or_404(sid)
    item = someip_layouts.get_layout(sid, layout_id)
    if not item:
        raise HTTPException(status_code=404, detail="SOME/IP layout not found")
    return item


@app.delete("/api/sessions/{sid}/someip-layouts")
def delete_someip_layouts(
    sid: str,
    layout_id: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    kind: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    _session_or_404(sid)
    deleted = someip_layouts.delete_layouts(sid, layout_id=layout_id, source=source, kind=kind)
    _audit(sid, "someip_layouts.delete", {"deleted": deleted, "layout_id": layout_id, "source": source, "kind": kind})
    return {"deleted": deleted, "sources": someip_layouts.list_sources(sid)}


# ---------------------------------------------------------------------------
# Matcher compile & candidate discovery
# ---------------------------------------------------------------------------

@app.post("/api/matcher/compile")
def compile_matcher(body: MatcherCompileIn) -> dict[str, Any]:
    from . import matcher as matcher_mod

    try:
        m = matcher_mod.Matcher(body.config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"regex": m.pattern, "flags": m.flags}


@app.post("/api/sessions/{sid}/candidates")
def discover_candidates(sid: str, body: CandidatesIn) -> dict[str, Any]:
    from . import matcher as matcher_mod

    _session_or_404(sid)
    with db.connect() as con:
        if body.file_id:
            recs = con.execute(
                "SELECT text FROM records WHERE file_id=? ORDER BY id ASC LIMIT ?",
                (body.file_id, body.limit * 5),
            ).fetchall()
        else:
            recs = con.execute(
                "SELECT r.text FROM records r JOIN files f ON f.id=r.file_id "
                "WHERE f.session_id=? ORDER BY r.id ASC LIMIT ?",
                (sid, body.limit * 5),
            ).fetchall()

    criteria_matcher = None
    if body.criteria:
        try:
            criteria_matcher = matcher_mod.Matcher(
                {
                    "mode": "guided",
                    "criteria_mode": body.criteria_mode,
                    "case_sensitive": body.case_sensitive,
                    "criteria": body.criteria,
                    "field_rules": [],
                }
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    matched_lines: list[str] = []
    for rec in recs:
        text = rec["text"]
        if criteria_matcher is None or criteria_matcher(text) is not None:
            matched_lines.append(text)
            if len(matched_lines) >= body.limit:
                break

    cands = _merge_candidates(matched_lines)
    return {"scanned": len(recs), "matched": len(matched_lines), "candidates": cands}


# ---------------------------------------------------------------------------
# Profiles: preview, extract, query (with external sort), series, export
# ---------------------------------------------------------------------------

def _profile_extractor(sid: str, body: PreviewIn | ProfileIn):
    from . import matcher as matcher_mod

    source = _file_or_404(body.file_id) if body.file_id else None
    if source and source["session_id"] != sid:
        raise HTTPException(status_code=400, detail="Selected file does not belong to this session")
    if source and source["format"] in parsers.GNSS_FORMATS:
        if source["status"] != "ready":
            raise HTTPException(status_code=409, detail="Wait for file indexing to finish before extracting")
        model = body.config.get('gnss_message')
        if model is not None and (not isinstance(model, str) or model not in source['message_types']):
            raise HTTPException(status_code=400, detail='Choose a decoded message available in this file')
        available = source['message_types'][model]['fields'] if model else source['epoch_fields']
        columns = body.config.get("epoch_fields", available)
        if (not isinstance(columns, list) or not columns or len(columns) > len(available)
                or any(not isinstance(k, str) or k not in available for k in columns)
                or len(set(columns)) != len(columns)):
            raise HTTPException(status_code=400, detail="Select distinct positioning fields available in this file")
        # Persist the actual projection, never a line matcher or a sample-dependent default.
        rules = body.config.get('field_rules', [])
        body.config = {'epoch_fields': columns}
        if model:
            # Do not reuse older profiles that used raw iTOW or seconds since midnight.
            body.config.update(gnss_message=model, clock='positioning')
            if 'block' in available:
                body.config['subpackets'] = True
        if source['format'] == 'UBX':
            if 'ubx_clock' not in source:
                raise HTTPException(status_code=409, detail='Re-index this UBX file to use the iTOW clock.')
            body.config.update(clock='itow', ubx_clock=source['ubx_clock'])
        if rules != []:
            texts = source['message_types'][model].get('text_fields') if model else source['epoch_text_fields']
            if isinstance(rules, list):
                for rule in rules:
                    if not isinstance(rule, dict):
                        continue
                    name = rule.get('field_name')
                    if name == 'time':
                        rule.setdefault('value_type', 'timestamp')
                    elif texts is not None and name in texts:
                        rule.setdefault('value_type', 'text')
                        if rule['value_type'] != 'text':
                            raise HTTPException(status_code=400, detail=f'{name} requires a text condition')
            body.config['field_rules'] = rules
        try:
            return matcher_mod.EpochColumns(body.config)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "epoch_fields" in body.config or 'gnss_message' in body.config:
        raise HTTPException(status_code=400, detail="Select a UBX or NMEA file for positioning fields")
    # Older clients sent layout metadata as extra packet filters.
    body.config.pop("someip", None)
    try:
        return matcher_mod.Matcher(body.config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{sid}/profiles/preview")
def preview_profile(sid: str, body: PreviewIn) -> dict[str, Any]:
    _session_or_404(sid)
    t0 = time.perf_counter()
    m = _profile_extractor(sid, body)
    model = body.config.get('gnss_message')

    with db.connect() as con:
        if model:
            source = _file_or_404(body.file_id)
            messages = parsers.message_records(Path(source['path']), source['format'], model, jobs.make_check(None),
                                               db.nmea_epochs(con, body.file_id))
            recs = list(islice(messages, body.scan_limit))
        elif body.file_id:
            recs = con.execute(
                "SELECT line_no, text, dlt_clock FROM records WHERE file_id=? ORDER BY id ASC LIMIT ?",
                (body.file_id, body.scan_limit),
            ).fetchall()
        else:
            recs = con.execute(
                "SELECT r.line_no, r.text, r.dlt_clock FROM records r JOIN files f ON f.id=r.file_id "
                "WHERE f.session_id=? ORDER BY r.id ASC LIMIT ?",
                (sid, body.scan_limit),
            ).fetchall()

    rows: list[dict[str, Any]] = []
    fields_seen: list[str] = []
    fields_set: set[str] = set()
    numeric_set: set[str] = set()
    matched_texts: list[str] = []
    total_matched = 0

    for rec in recs:
        text = rec["text"]
        extracted = m.project(rec['values']) if model else m(text, dlt_clock=rec["dlt_clock"])
        if extracted is None:
            continue
        total_matched += 1
        if len(matched_texts) < 120:
            matched_texts.append(text)
        if len(rows) < body.limit:
            flat: dict[str, Any] = {"line": int(rec["line_no"]), "time": extracted.get("time"), "text": text}
            for k, v in extracted.items():
                if k in ("line", "text"):
                    continue
                flat[k] = v
                if k not in fields_set:
                    fields_set.add(k)
                    fields_seen.append(k)
                if _is_finite_number(v):
                    numeric_set.add(k)
            rows.append(flat)

    cands = [] if "epoch_fields" in body.config else _merge_candidates(matched_texts)
    return {
        "regex": m.pattern,
        "flags": m.flags,
        "scanned": len(recs),
        "matched": total_matched,
        "fields": fields_seen,
        "numeric_fields": [f for f in fields_seen if f in numeric_set],
        "candidates": cands,
        "rows": rows,
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _matching_profile(con: sqlite3.Connection, sid: str, body: ProfileIn, matcher):
    from . import matcher as matcher_mod

    fid = body.file_id
    if fid:
        source = con.execute("SELECT session_id, status, indexed_records, message_types_json FROM files WHERE id=?", (fid,)).fetchone()
        if not source:
            raise HTTPException(status_code=404, detail="File not found")
        if source["session_id"] != sid:
            raise HTTPException(status_code=400, detail="Selected file does not belong to this session")
        files = [source]
    else:
        files = con.execute("SELECT status, indexed_records FROM files WHERE session_id=?", (sid,)).fetchall()
    if any(f["status"] != "ready" for f in files):
        raise HTTPException(status_code=409, detail="Wait for file indexing to finish before extracting")

    # A reindex replaces record IDs even if the file size and row count stay unchanged.
    indexed = con.execute(
        "SELECT MAX(created_at) FROM jobs WHERE session_id=? AND kind='index' AND (?='' OR target_id=?)",
        (sid, fid, fid),
    ).fetchone()[0] or ""
    if not fid:
        deleted = con.execute(
            "SELECT MAX(created_at) FROM audit WHERE session_id=? AND action='file.delete'", (sid,)
        ).fetchone()[0] or ""
        indexed = max(indexed, deleted)

    options = matcher_mod.extraction_options(body.config)
    model = body.config.get('gnss_message')
    if model:
        models = json.loads(source['message_types_json'])
        if model not in models:
            raise HTTPException(status_code=409, detail='The receiver file changed. Select the message again.')
        count = models[model]['samples']
    else:
        count = sum(f["indexed_records"] for f in files)
    candidates = con.execute(
        "SELECT p.id, p.config_json, p.status, p.scanned_count, j.id AS job_id FROM profiles p "
        "JOIN jobs j ON j.target_id=p.id AND j.kind='extract' AND j.session_id=? "
        "WHERE p.session_id=? AND p.file_id=? AND p.created_at>=? AND p.regex=? AND p.flags=? "
        "AND p.status IN ('ready','pending','running') AND j.status IN ('done','queued','running') "
        "ORDER BY p.created_at DESC",
        (sid, sid, fid, indexed, matcher.pattern, matcher.flags),
    )
    for row in candidates:
        saved = json.loads(row["config_json"])
        # Results produced with the old layout filter can be missing matching packets.
        if saved.get("someip") or matcher_mod.extraction_options(saved) != options:
            continue
        if row["status"] == "ready":
            if row["scanned_count"] == count:
                return row["id"], row["job_id"], None
        else:
            done = jobs.extraction_done(row["job_id"])
            if done is not None:
                return row["id"], row["job_id"], done
    return None


@app.post("/api/sessions/{sid}/profiles")
def create_profile(sid: str, body: ProfileIn) -> dict[str, Any]:
    _session_or_404(sid)
    m = _profile_extractor(sid, body)

    # Reserve the profile and job together. Never hold the writer lock while scanning or waiting.
    with db.connect() as con:
        con.execute("BEGIN IMMEDIATE")
        match = _matching_profile(con, sid, body, m)
        if match:
            pid, jid, done = match
        else:
            pid = str(uuid.uuid4())
            con.execute(
                "INSERT INTO profiles(id, session_id, name, file_id, config_json, regex, flags, status, created_at) "
                "VALUES(?,?,?,?,?,?,?, 'pending', ?)",
                (pid, sid, body.name.strip() or "Analysis Profile", body.file_id,
                 json.dumps(body.config, ensure_ascii=False), m.pattern, m.flags, db.utc_now()),
            )
            jid = jobs.create_job(sid, "extract", pid, connection=con)
        db.touch_session(con, sid)

    if match:
        if body.sync and done is not None:
            done.wait()
    else:
        _audit(sid, "profile.create", {"profile_id": pid, "file_id": body.file_id, "name": body.name})
        if body.sync:
            jobs.run_extract_profile(pid, jid)
        else:
            jobs.submit_extract_profile(pid, jid)
    prof = _profile_or_404(pid)
    return {"profile": prof, "id": pid, "job_id": jid, "status": prof["status"], "reused": match is not None}


@app.get("/api/profiles/{pid}")
def get_profile(pid: str) -> dict[str, Any]:
    return _profile_or_404(pid)


@app.delete("/api/profiles/{pid}")
def delete_profile(pid: str) -> dict[str, Any]:
    prof = _profile_or_404(pid)
    with db.connect() as con:
        con.execute("DELETE FROM profiles WHERE id=?", (pid,))
    _audit(prof["session_id"], "profile.delete", {"profile_id": pid})
    return {"deleted": True, "profile_id": pid}


@app.get("/api/profiles/{pid}/records")
def get_profile_records(
    pid: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=2000),
    sort_field: str = "",
    direction: str = "asc",
    contains: str = "",
    time_min: Optional[float] = None,
    time_max: Optional[float] = None,
) -> dict[str, Any]:
    prof = _profile_or_404(pid)
    if prof["status"] != "ready":
        return {"status": prof["status"], "total": 0, "offset": offset, "limit": limit, "records": []}

    desc = direction.lower() == "desc"
    clauses = ["profile_id=?"]
    params: list[Any] = [pid]
    if contains:
        clauses.append("(text LIKE ? OR data_json LIKE ?)")
        like = f"%{contains}%"
        params.extend([like, like])
    if time_min is not None:
        clauses.append("time_val IS NOT NULL AND time_val >= ?")
        params.append(float(time_min))
    if time_max is not None:
        clauses.append("time_val IS NOT NULL AND time_val <= ?")
        params.append(float(time_max))
    where_sql = " AND ".join(clauses)

    with db.connect() as con:
        total = prof["match_count"]
        if len(clauses) > 1:
            total = int(con.execute(f"SELECT COUNT(*) FROM extracted WHERE {where_sql}", params).fetchone()[0])

        # Fast indexed SQLite paths for natural order, line number, or timestamp.
        if sort_field in ("", "line", "line_no"):
            order = "DESC" if desc else "ASC"
            recs = con.execute(
                f"SELECT id, line_no, time_val, text, data_json FROM extracted "
                f"WHERE {where_sql} ORDER BY id {order} LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
            return {
                "status": "ready",
                "total": total,
                "offset": offset,
                "limit": limit,
                "sort_method": "indexed",
                "records": [_row_from_extracted(r, with_ids=True) for r in recs],
            }

        if sort_field == "time":
            order = "DESC" if desc else "ASC"
            recs = con.execute(
                f"SELECT id, line_no, time_val, text, data_json FROM extracted "
                f"WHERE {where_sql} ORDER BY (time_val IS NULL) ASC, time_val {order}, id ASC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
            return {
                "status": "ready",
                "total": total,
                "offset": offset,
                "limit": limit,
                "sort_method": "indexed",
                "records": [_row_from_extracted(r, with_ids=True) for r in recs],
            }

    # Arbitrary extracted field: out-of-core external merge sort.
    rows_iter = _iter_profile_rows(pid, with_ids=True, contains=contains, time_min=time_min, time_max=time_max)
    sorted_iter = extsort.external_merge_sort(rows_iter, sort_field=sort_field, descending=desc)
    page: list[dict[str, Any]] = []
    for idx, row in enumerate(sorted_iter):
        if idx < offset:
            continue
        if len(page) >= limit:
            break
        page.append(row)

    return {
        "status": "ready",
        "total": total,
        "offset": offset,
        "limit": limit,
        "sort_method": "external_merge_sort",
        "records": page,
    }


@app.post("/api/profiles/{pid}/log-text", response_class=PlainTextResponse)
def selected_log_text(pid: str, body: LogSelectionIn) -> str:
    """Resolve selected table or plot entries in the requesting viewer's time zone."""
    zone = timezone(timedelta(minutes=body.utc_offset_minutes))
    if body.time_zone:
        try:
            zone = ZoneInfo(body.time_zone)
        except (ZoneInfoNotFoundError, ValueError):
            pass  # The browser's offset also works on servers without an IANA time zone database.
    try:
        with db.connect() as con:
            return log_text.selected_text(con, pid, body.ids, zone)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Selected log entry not found in this profile.") from exc
    except OverflowError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except (log_text.SourceUnavailable, OSError) as exc:
        raise HTTPException(status_code=409, detail="Original log unavailable. Check the source file and extract again.") from exc


def _subpacket_series(con: sqlite3.Connection, where: str, params: list, x: str,
                      ys: list[str], limit: int) -> dict[str, Any]:
    """Bound the plot by whole epochs, not every Nth row of a repeating satellite list."""
    axis = 'time_val' if x == 'time' else 'packet_no'
    where += f' AND {axis} IS NOT NULL AND track IS NOT NULL'
    groups = f'SELECT {axis} AS tick, COUNT(*) AS n FROM extracted WHERE {where} GROUP BY {axis}'
    count, total, widest = con.execute(
        f'SELECT COUNT(*), COALESCE(SUM(n), 0), MAX(n) FROM ({groups})', params
    ).fetchone()
    if total > limit:
        # Even spacing includes both endpoints and keeps every track at each chosen timestamp.
        if widest > limit:
            raise HTTPException(status_code=400, detail='One observation group exceeds the chart limit. Narrow it with Conditions.')
        slots = limit // widest
        ticks = []
        for i, (tick, _) in enumerate(con.execute(groups + ' ORDER BY tick', params)):
            if i * max(1, slots - 1) >= len(ticks) * (count - 1):
                ticks.append(tick)
                if len(ticks) == slots:
                    break
        where += f' AND {axis} IN (SELECT value FROM json_each(?))'
        params = [*params, json.dumps(ticks)]

    rows = []
    order = 'time_val, id' if axis == 'time_val' else 'id'
    for rec in con.execute(f'SELECT id, line_no, time_val, packet_no, track, data_json FROM extracted '
                           f'WHERE {where} ORDER BY {order}', params):
        values = json.loads(rec['data_json'])
        row = {key: values.get(key) for key in ys}
        row.update({'@id': rec['id'], '@track': rec['track'], 'line': rec['line_no'], 'time': rec['time_val']})
        if x == 'packet':
            row[x] = rec['packet_no']
        elif x not in row:
            row[x] = values.get(x)
        rows.append(row)
    return {'chart': 'line', 'x': x, 'ys': ys, 'total': total, 'returned': len(rows),
            'sampled': len(rows) < total, 'rows': rows}


def _sample_series(rows: Iterator[dict], keep: set[str], total: int, limit: int, timeline: dict | None) -> list[dict]:
    events = None
    if timeline:
        from . import matcher
        events = matcher.timeline_events(timeline['config'], timeline['regex'], timeline['flags'])
    stride = max(1, math.ceil(total / limit))
    if events:
        labels, classify = events
        counts = [0] * len(labels)
        # A global stride can repeatedly pick the same branch of an alternating log.
        # Reserve one slot per lane before sampling within each lane.
        if total > limit:
            stride = math.ceil(total / max(1, limit - len(labels)))
    sampled = []
    for idx, row in enumerate(rows):
        if events:
            try:
                lane = classify(row['text'])
            except TimeoutError as exc:
                raise HTTPException(status_code=400, detail='Timeline regex matching timed out') from exc
            idx_in_lane = counts[lane]
            counts[lane] += 1
        else:
            idx_in_lane = idx
        if idx_in_lane % stride and idx != total - 1:
            continue
        slim = {k: row[k] for k in keep if k in row}
        if timeline:
            slim['text'] = row['text'][:160]
            if events:
                slim['@lane'] = lane
                slim['@event'] = labels[lane][:160]
        sampled.append(slim)
    return sampled


@app.get("/api/profiles/{pid}/series")
def get_profile_series(
    pid: str,
    chart: str = "line",
    x: str = "time",
    ys: str = "",
    limit: int = Query(default=2500, ge=50, le=10000),
    contains: str = "",
    time_min: Optional[float] = None,
    time_max: Optional[float] = None,
    bins: int = Query(default=25, ge=2, le=200),
    split: bool = True,
) -> dict[str, Any]:
    """Return validated, bounded plot-ready rows for any chart type."""
    prof = _profile_or_404(pid)
    if prof["status"] != "ready":
        raise HTTPException(status_code=409, detail=f"Profile status is '{prof['status']}'")

    y_list = [col.strip() for col in ys.split(",") if col.strip()]
    numeric_fields = set(prof["numeric_fields"]) | {"line", "time"}
    chart_type = chart.lower().strip()

    # Validate column compatibility per chart type.
    if chart_type == "map":
        if len(y_list) < 2:
            raise HTTPException(status_code=400, detail="Map chart requires latitude and longitude numeric columns (ys=lat,lon[,alt])")
        for col in y_list[:2]:
            if col not in numeric_fields:
                raise HTTPException(status_code=400, detail=f"Map coordinate column '{col}' must be numeric")
    elif chart_type in ("line", "area", "step", "bar", "scatter", "box", "density", "heatmap"):
        if not y_list:
            raise HTTPException(status_code=400, detail=f"Chart type '{chart_type}' requires at least one numeric Y field")
        bad = [col for col in y_list if col not in numeric_fields]
        if bad:
            raise HTTPException(status_code=400, detail=f"Non-numeric column(s) for '{chart_type}': {', '.join(bad)}")
    elif chart_type == "histogram":
        if not y_list:
            raise HTTPException(status_code=400, detail="Histogram requires a numeric field")
        if y_list[0] not in numeric_fields:
            raise HTTPException(status_code=400, detail=f"Histogram field '{y_list[0]}' must be numeric")
    elif chart_type == "pie":
        target = y_list[0] if y_list else x
        if not target:
            raise HTTPException(status_code=400, detail="Pie chart requires a category field")

    # Full-scan exact aggregation for histogram and pie so large files stay exact!
    if chart_type == "histogram":
        col = y_list[0]
        x_key = "center" if col == "count" else col
        v_min = math.inf
        v_max = -math.inf
        count = 0
        for row in _iter_profile_rows(pid, contains=contains, time_min=time_min, time_max=time_max):
            v = row.get(col)
            if _is_finite_number(v):
                fv = float(v)
                count += 1
                if fv < v_min:
                    v_min = fv
                if fv > v_max:
                    v_max = fv
        if count == 0:
            return {"chart": chart_type, "x": x_key, "ys": ["count"], "total": 0, "sampled": False, "rows": []}
        if v_min == v_max:
            return {
                "chart": chart_type,
                "x": x_key,
                "ys": ["count"],
                "total": count,
                "sampled": False,
                "rows": [{x_key: v_min, "count": count}],
            }
        step = (v_max - v_min) / bins
        counts = [0] * bins
        for row in _iter_profile_rows(pid, contains=contains, time_min=time_min, time_max=time_max):
            v = row.get(col)
            if _is_finite_number(v):
                idx = int((float(v) - v_min) / step)
                if idx >= bins:
                    idx = bins - 1
                counts[idx] += 1
        out_rows = [
            {x_key: round(v_min + (i + 0.5) * step, 6), "count": counts[i]}
            for i in range(bins)
        ]
        return {"chart": chart_type, "x": x_key, "ys": ["count"], "total": count, "sampled": False, "rows": out_rows}

    if chart_type == "pie":
        col = y_list[0] if y_list else x
        x_key = "category" if col == "count" else col
        freq: dict[str, int] = {}
        total = 0
        for row in _iter_profile_rows(pid, contains=contains, time_min=time_min, time_max=time_max):
            v = row.get(col)
            if v is None or v == "":
                continue
            key = str(v)
            freq[key] = freq.get(key, 0) + 1
            total += 1
        ordered = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))
        top = ordered[:25]
        remainder = sum(c for _k, c in ordered[25:])
        out_rows = [{x_key: k, "count": c} for k, c in top]
        if remainder > 0:
            out_rows.append({x_key: f"Other ({len(ordered) - 25} more)", "count": remainder})
        return {"chart": chart_type, "x": x_key, "ys": ["count"], "total": total, "sampled": False, "rows": out_rows}

    # Bounded order-preserving stride sampling for series/map/timeline/scatter/box/density/heatmap.
    keep_cols = {"@id", "line", "time", x} | set(y_list)
    if chart_type == "map" and "epoch_fields" in prof["config"]:
        keep_cols.update(("speed_mps", "heading_deg", "satellites_used", "h_acc_m", "pdop", "hdop"))
    with db.connect() as con:
        clauses = ["profile_id=?"]
        params: list[Any] = [pid]
        if contains:
            clauses.append("(text LIKE ? OR data_json LIKE ?)")
            like = f"%{contains}%"
            params.extend([like, like])
        if time_min is not None:
            clauses.append("time_val IS NOT NULL AND time_val >= ?")
            params.append(float(time_min))
        if time_max is not None:
            clauses.append("time_val IS NOT NULL AND time_val <= ?")
            params.append(float(time_max))
        if chart_type == 'line' and split and prof['config'].get('subpackets'):
            if x == 'time' and 'time' not in prof['numeric_fields']:
                x = 'packet'
            return _subpacket_series(con, ' AND '.join(clauses), params, x, y_list, limit)
        total = int(con.execute(f"SELECT COUNT(*) FROM extracted WHERE {' AND '.join(clauses)}", params).fetchone()[0])

    rows = _iter_profile_rows(pid, with_ids=True, contains=contains, time_min=time_min, time_max=time_max)
    rows_out = _sample_series(rows, keep_cols, total, limit, prof if chart_type == 'timeline' else None)

    return {
        "chart": chart_type,
        "x": x,
        "ys": y_list,
        "total": total,
        "returned": len(rows_out),
        "sampled": len(rows_out) < total,
        "rows": rows_out,
    }


@app.get("/api/profiles/{pid}/export")
def export_profile(
    pid: str,
    format: str = Query(default="csv"),
    sort_field: str = "",
    direction: str = "asc",
    contains: str = "",
) -> StreamingResponse:
    prof = _profile_or_404(pid)
    fmt = format.lower()
    if fmt not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="Export format must be 'csv' or 'json'")

    desc = direction.lower() == "desc"
    rows_iter = _iter_profile_rows(pid, contains=contains)
    if sort_field and sort_field not in ("line", "line_no"):
        rows_iter = extsort.external_merge_sort(rows_iter, sort_field=sort_field, descending=desc)

    epochs = "epoch_fields" in prof["config"]
    cols = ["line", "time"] + [f for f in prof["fields"] if f not in ("line", "time", "text")]
    if not epochs:
        cols.append("text")

    if fmt == "json":
        def stream_json() -> Iterator[bytes]:
            yield b"["
            first = True
            for row in rows_iter:
                if not first:
                    yield b",\n"
                first = False
                if epochs:
                    del row["text"]
                yield json.dumps(row, ensure_ascii=False).encode("utf-8")
            yield b"]"

        return StreamingResponse(
            stream_json(),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="profile-{pid}.json"'},
        )

    def stream_csv() -> Iterator[bytes]:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        yield buf.getvalue().encode("utf-8")
        buf.seek(0)
        buf.truncate(0)
        for row in rows_iter:
            writer.writerow(row)
            yield buf.getvalue().encode("utf-8")
            buf.seek(0)
            buf.truncate(0)

    return StreamingResponse(
        stream_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="profile-{pid}.csv"'},
    )


# ---------------------------------------------------------------------------
# Analytics and comparison
# ---------------------------------------------------------------------------

def _open_temp_analysis_db() -> tuple[sqlite3.Connection, Path]:
    tmp_dir = config.DATA_DIR / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="analysis_", suffix=".sqlite3", dir=str(tmp_dir))
    os.close(fd)
    con = sqlite3.connect(tmp_path)
    con.execute("PRAGMA temp_store=FILE")
    con.execute("PRAGMA synchronous=OFF")
    con.execute("PRAGMA journal_mode=OFF")
    return con, Path(tmp_path)


def _close_temp_analysis_db(con: sqlite3.Connection, path: Path) -> None:
    try:
        con.close()
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


@app.post("/api/profiles/{pid}/analyze")
def analyze_profile(pid: str, body: AnalyzeIn, job_id: Optional[str] = Query(default=None)) -> dict[str, Any]:
    from . import analysis as analysis_mod

    prof = _profile_or_404(pid)
    if prof["status"] != "ready":
        raise HTTPException(status_code=409, detail=f"Profile status is '{prof['status']}'")

    t0 = time.perf_counter()
    with db.connect() as con:
        count = int(con.execute("SELECT COUNT(*) FROM extracted WHERE profile_id=?", (pid,)).fetchone()[0])

    tmp_con, tmp_path = _open_temp_analysis_db()
    check = jobs.make_check(job_id)
    cfg = body.model_dump()
    try:
        rows = _iter_profile_rows(pid, with_ids=body.kind != "sketch")
        result = analysis_mod.analyze(rows, count, cfg, tmp_con, check)
    except jobs.JobCancelled as exc:
        raise HTTPException(status_code=499, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        _close_temp_analysis_db(tmp_con, tmp_path)

    result["kind"] = body.kind
    result["count"] = count
    result["duration_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    result["memory_kb"] = jobs.current_rss_kb()
    return result


@app.post("/api/sessions/{sid}/compare")
def compare_profiles(sid: str, body: CompareIn) -> dict[str, Any]:
    """Overlay and compare metrics across 2+ profiles (within or across sessions)."""
    from . import analysis as analysis_mod

    _session_or_404(sid)
    if len(body.profile_ids) < 2:
        raise HTTPException(status_code=400, detail="Select at least two profiles to compare")

    sets_out: list[dict[str, Any]] = []
    summary_rows: list[dict[str, Any]] = []
    jitter_rows: list[dict[str, Any]] = []

    for pid in body.profile_ids[:6]:
        prof = _profile_or_404(pid)
        if prof["status"] != "ready":
            continue
        target_field = body.field
        if not target_field:
            non_time = [f for f in prof["numeric_fields"] if f not in ("time", "line")]
            target_field = non_time[0] if non_time else (prof["numeric_fields"][0] if prof["numeric_fields"] else "")

        with db.connect() as con:
            count = int(con.execute("SELECT COUNT(*) FROM extracted WHERE profile_id=?", (pid,)).fetchone()[0])

        keep = {"@id", "line", "time", body.x}
        if target_field:
            keep.add(target_field)
        sampled = _sample_series(_iter_profile_rows(pid, with_ids=True), keep, count, body.limit,
                                 prof if body.timeline else None)

        sets_out.append(
            {
                "profile_id": pid,
                "session_id": prof["session_id"],
                "name": prof["name"],
                "x": body.x,
                "ys": [target_field] if target_field else [],
                "total": count,
                "rows": sampled,
            }
        )

        # Compute summary stats and jitter comparison using file-backed temp SQLite DB.
        tmp_con, tmp_path = _open_temp_analysis_db()
        try:
            if target_field:
                try:
                    stat_res = analysis_mod.analyze(
                        _iter_profile_rows(pid),
                        count,
                        {"kind": "statistics", "field": target_field, "x": body.x},
                        tmp_con,
                        lambda: None,
                    )
                    m = stat_res.get("metrics", {})
                    summary_rows.append({"profile": prof["name"], "field": target_field, "rows": count, **m})
                except ValueError:
                    summary_rows.append({"profile": prof["name"], "field": target_field, "rows": count})

            try:
                jit_res = analysis_mod.analyze(
                    _iter_profile_rows(pid),
                    count,
                    {"kind": "jitter", "field": "time", "period": body.period, "tolerance": body.tolerance},
                    tmp_con,
                    lambda: None,
                )
                jm = jit_res.get("metrics", {})
                jitter_rows.append({"profile": prof["name"], "rows": count, **jm})
            except ValueError:
                pass
        finally:
            _close_temp_analysis_db(tmp_con, tmp_path)

    return {
        "sets": sets_out,
        "statistics_comparison": summary_rows,
        "jitter_comparison": jitter_rows,
    }


# ---------------------------------------------------------------------------
# Jobs, Patterns, Bookmarks, Shares, Audit
# ---------------------------------------------------------------------------

@app.get("/api/jobs/{jid}")
def get_job(jid: str) -> dict[str, Any]:
    with db.connect() as con:
        row = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    return dict(row)


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str) -> dict[str, Any]:
    ok = jobs.cancel_job(jid)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"cancelled": True, "job_id": jid}


@app.post("/api/sessions/{sid}/patterns")
def create_pattern(sid: str, body: PatternIn) -> dict[str, Any]:
    _session_or_404(sid)
    pid = str(uuid.uuid4())
    with db.connect() as con:
        con.execute(
            "INSERT INTO patterns(id, session_id, name, category, config_json, regex, flags, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                pid,
                sid,
                body.name.strip() or "Saved Pattern",
                body.category,
                json.dumps(body.config, ensure_ascii=False),
                body.regex,
                body.flags,
                db.utc_now(),
            ),
        )
        db.touch_session(con, sid)
    _audit(sid, "pattern.save", {"pattern_id": pid, "name": body.name})
    return {"id": pid, "name": body.name}


@app.patch("/api/patterns/{pat_id}")
def rename_pattern(pat_id: str, body: PatternRenameIn) -> dict[str, str]:
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Pattern name cannot be empty")
    with db.connect() as con:
        updated = con.execute("UPDATE patterns SET name=? WHERE id=?", (name, pat_id))
        if not updated.rowcount:
            raise HTTPException(status_code=404, detail="Pattern not found")
    return {"id": pat_id, "name": name}


@app.delete("/api/patterns/{pat_id}")
def delete_pattern(pat_id: str) -> dict[str, Any]:
    with db.connect() as con:
        con.execute("DELETE FROM patterns WHERE id=?", (pat_id,))
    return {"deleted": True}


@app.post("/api/sessions/{sid}/bookmarks")
def create_bookmark(sid: str, body: BookmarkIn) -> dict[str, Any]:
    _session_or_404(sid)
    bid = str(uuid.uuid4())
    with db.connect() as con:
        pin = body.pin
        if pin:
            note = body.note.strip()
            if not note:
                raise HTTPException(status_code=400, detail="Note cannot be empty")
            body.note = note
            if not con.execute("SELECT 1 FROM profiles WHERE id=? AND session_id=?", (body.profile_id, sid)).fetchone():
                raise HTTPException(status_code=404, detail="Profile not found in this session")
            if pin.row_id is not None:
                row = con.execute("SELECT line_no FROM extracted WHERE id=? AND profile_id=?",
                                  (pin.row_id, body.profile_id)).fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Point not found in this profile")
                body.line_no = row['line_no']
        con.execute(
            "INSERT INTO bookmarks(id, session_id, profile_id, line_no, time_val, label, note, pin_json, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (bid, sid, body.profile_id, body.line_no, body.time_val, body.label, body.note,
             pin.model_dump_json() if pin else None, db.utc_now()),
        )
        db.touch_session(con, sid)
    _audit(sid, "bookmark.create", {"bookmark_id": bid, "time_val": body.time_val, "line_no": body.line_no})
    return {"id": bid}


@app.patch("/api/bookmarks/{bid}")
def edit_bookmark(bid: str, body: BookmarkEdit) -> dict[str, str]:
    note = body.note.strip()
    if not note:
        raise HTTPException(status_code=400, detail="Note cannot be empty")
    with db.connect() as con:
        row = con.execute("SELECT session_id FROM bookmarks WHERE id=?", (bid,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Bookmark not found")
        con.execute("UPDATE bookmarks SET note=? WHERE id=?", (note, bid))
        db.touch_session(con, row['session_id'])
    return {"id": bid}


@app.delete("/api/bookmarks/{bid}")
def delete_bookmark(bid: str) -> dict[str, Any]:
    with db.connect() as con:
        con.execute("DELETE FROM bookmarks WHERE id=?", (bid,))
    return {"deleted": True}


@app.post("/api/sessions/{sid}/shares")
def create_share(sid: str, body: ShareIn | None = None) -> dict[str, Any]:
    _session_or_404(sid)
    perm = (body.permission if body else "view").lower()
    if perm not in ("view", "collaborate"):
        raise HTTPException(status_code=400, detail="Permission must be 'view' or 'collaborate'")
    hid = str(uuid.uuid4())
    token = secrets.token_urlsafe(24)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with db.connect() as con:
        con.execute(
            "INSERT INTO shares(id, session_id, token_hash, permission, created_at, revoked) VALUES(?,?,?,?,?,0)",
            (hid, sid, digest, perm, db.utc_now()),
        )
    _audit(sid, "share.create", {"share_id": hid, "permission": perm})
    return {"id": hid, "token": token, "permission": perm}


@app.get("/api/share/{token}")
def resolve_share(token: str) -> dict[str, Any]:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with db.connect() as con:
        row = con.execute(
            "SELECT session_id, permission FROM shares WHERE token_hash=? AND revoked=0",
            (digest,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Share link invalid or revoked")
    data = get_session(row["session_id"])
    data["share_permission"] = row["permission"]
    return data


@app.delete("/api/shares/{share_id}")
def revoke_share(share_id: str) -> dict[str, Any]:
    with db.connect() as con:
        con.execute("UPDATE shares SET revoked=1 WHERE id=?", (share_id,))
    return {"revoked": True}


@app.get("/api/sessions/{sid}/audit")
def get_audit(sid: str, limit: int = Query(default=200, ge=1, le=1000)) -> list[dict[str, Any]]:
    _session_or_404(sid)
    with db.connect() as con:
        rows = con.execute(
            "SELECT * FROM audit WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (sid, limit),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["details"] = json.loads(item.pop("details_json") or "{}")
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Frontend SPA static serving (when frontend/dist exists)
# ---------------------------------------------------------------------------

if (config.STATIC_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(config.STATIC_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
def spa_fallback(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    index_file = config.STATIC_DIR / "index.html"
    if index_file.is_file():
        candidate = (config.STATIC_DIR / full_path).resolve()
        if full_path and str(candidate).startswith(str(config.STATIC_DIR)) and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="Frontend not built; run Vite dev or npm run build")

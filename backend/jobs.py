"""Background job runner with progress updates, cancellation, and memory metrics.

Indexing and extraction run in worker *processes* (``ProcessPoolExecutor``
with the ``spawn`` start method), not threads: parsing is CPU-bound, so a
thread pool only serializes on the GIL and lets one slow file starve the rest.
Job state lives in SQLite, which is the single source of truth across the
process boundary. Cancellation is a DB-polled flag (``jobs.cancel_requested``)
plus process termination for jobs that ignore it; the worker's ``check()``
raises :class:`JobCancelled` as soon as it observes the flag.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import sqlite3
import sys
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from itertools import islice
from pathlib import Path
from typing import Any, Callable

from . import config, db
from .numbers import is_finite_number

try:
    import resource
except ImportError:  # Windows
    resource = None

# Spawn (not fork) so workers never inherit the server's SQLite connections,
# locks, or asyncio state. The pool is created lazily on first submission so
# importing this module (e.g. in tests) never spawns processes.
_EXECUTOR: ProcessPoolExecutor | None = None
_TERMINATE_GRACE_S = 5.0
_TERMINATE_POLL_S = 0.1
_CANCEL_POLL_S = 0.25
_PROGRESS_REPORT_S = 0.25
_EXTRACT_REPORT_S = 0.2
_CHECK_EVERY_MASK = 0xFF
_BATCH_MAX_BYTES = 8 * 1024 * 1024
_ACTIVE_STATUSES = ("queued", "running")
_CANCELLED_MESSAGE = "Cancelled by user"
_FUTURES: dict[str, Any] = {}


class JobCancelled(Exception):
    """Raised when a running job is cancelled by the user."""


def _windows_rss_kb() -> int:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
            )
        ]

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    counters = Counters(cb=ctypes.sizeof(Counters))
    if not kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        return 0
    return counters.WorkingSetSize // 1024


def current_rss_kb() -> int:
    """Return current process resident memory in KB (best-effort)."""
    if resource is None:
        return _windows_rss_kb()
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(usage // 1024) if sys.platform == "darwin" else int(usage)


def create_job(session_id: str, kind: str, target_id: str = "", *, connection: sqlite3.Connection | None = None) -> str:
    jid = str(uuid.uuid4())
    ts = db.utc_now()
    with nullcontext(connection) if connection is not None else db.connect() as con:
        con.execute(
            "INSERT INTO jobs(id, session_id, kind, target_id, status, progress, message, created_at, updated_at) "
            "VALUES(?,?,?,?, 'queued', 0, '', ?, ?)",
            (jid, session_id, kind, target_id, ts, ts),
        )
    return jid


def _executor() -> ProcessPoolExecutor:
    global _EXECUTOR
    if _EXECUTOR is None:
        _EXECUTOR = ProcessPoolExecutor(
            max_workers=max(1, config.JOB_WORKERS),
            mp_context=mp.get_context("spawn"),
        )
    return _EXECUTOR


def shutdown_executor() -> None:
    """Drain and terminate the worker pool (called from the app lifespan)."""
    global _EXECUTOR
    if _EXECUTOR is not None:
        _EXECUTOR.shutdown(wait=True, cancel_futures=True)
        _EXECUTOR = None


def _cancel_requested(db_path: Path, job_id: str) -> bool:
    """Poll the DB cancel flag. Workers re-check at most every 0.25 s."""
    try:
        with db.connect(db_path) as con:
            row = con.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job_id,)).fetchone()
        return bool(row and row["cancel_requested"])
    except sqlite3.Error:
        return False


def make_check(job_id: str | None, db_path: Path | None = None) -> Callable[[], None]:
    """Cancellation check for a worker process.

    The flag is read from SQLite at most every :data:`_CANCEL_POLL_S` seconds
    (the flag is only set once, so a cached ``True`` is sticky). ``db_path`` is
    the explicit path passed to the worker; without it the check is a no-op,
    preserving the in-process ``sync`` path.
    """
    if not job_id or db_path is None:
        return lambda: None
    state = {"cancelled": False, "last_poll": 0.0}

    def check() -> None:
        if state["cancelled"]:
            raise JobCancelled("Job cancelled by user")
        now = time.monotonic()
        if now - state["last_poll"] >= _CANCEL_POLL_S:
            state["last_poll"] = now
            if _cancel_requested(db_path, job_id):
                state["cancelled"] = True
                raise JobCancelled("Job cancelled by user")

    return check


def cancel_job(job_id: str) -> bool:
    """Request cancellation and terminate the worker if it does not stop.

    The DB flag is set first so a cooperative worker stops at its next
    ``check()``; the future is then terminated after a grace period so a
    worker stuck in a long parse cannot hang the API.
    """
    with db.connect() as con:
        row = con.execute("SELECT id, status, kind, target_id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            return False
        if row["status"] not in _ACTIVE_STATUSES:
            return True
        con.execute("UPDATE jobs SET cancel_requested=1, updated_at=? WHERE id=?", (db.utc_now(), job_id))
        # A send may already be under way, so only its task can say whether it was stopped.
        if row["kind"] == "delivery":
            return True
    future = _FUTURES.pop(job_id, None)
    if future is not None and not future.done():
        deadline = time.monotonic() + _TERMINATE_GRACE_S
        while not future.done() and time.monotonic() < deadline:
            time.sleep(_TERMINATE_POLL_S)
        if not future.done():
            future.cancel()
    with db.connect() as con:
        row = con.execute("SELECT status, kind, target_id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row and row["status"] in _ACTIVE_STATUSES:
            con.execute(
                "UPDATE jobs SET status='cancelled', message=?, updated_at=? WHERE id=?",
                (_CANCELLED_MESSAGE, db.utc_now(), job_id),
            )
            if row["kind"] == "index":
                con.execute("UPDATE files SET status='cancelled', error=? WHERE id=?", (_CANCELLED_MESSAGE, row["target_id"]))
            elif row["kind"] == "extract":
                con.execute("UPDATE profiles SET status='cancelled', error=? WHERE id=?", (_CANCELLED_MESSAGE, row["target_id"]))
    return True


def wait_for_job(job_id: str, *, poll_s: float = 0.1) -> None:
    """Block until a job reaches a terminal state (sync reuse path)."""
    while True:
        with db.connect() as con:
            row = con.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row or row["status"] not in _ACTIVE_STATUSES:
            return
        time.sleep(poll_s)


def _update_job(
    job_id: str,
    *,
    db_path: Path | None = None,
    status: str | None = None,
    progress: float | None = None,
    message: str | None = None,
    duration_ms: float | None = None,
    memory_kb: int | None = None,
) -> None:
    sets = ["updated_at=?"]
    vals: list[Any] = [db.utc_now()]
    if status is not None:
        sets.append("status=?")
        vals.append(status)
    if progress is not None:
        sets.append("progress=?")
        vals.append(max(0.0, min(1.0, float(progress))))
    if message is not None:
        sets.append("message=?")
        vals.append(message)
    if duration_ms is not None:
        sets.append("duration_ms=?")
        vals.append(float(duration_ms))
    if memory_kb is not None:
        sets.append("memory_kb=?")
        vals.append(int(memory_kb))
    vals.append(job_id)
    with db.connect(db_path) as con:
        con.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", vals)


def _finalize_worker(
    db_path: Path | None,
    *,
    table: str,
    record_id: str,
    job_id: str | None,
    t0: float,
    status: str,
    message: str,
    reset_progress: bool = False,
) -> None:
    """Record a cancelled/error worker outcome on both the target row and job."""
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    progress_sql = ", progress=0" if reset_progress else ""
    with db.connect(db_path) as con:
        con.execute(
            f"UPDATE {table} SET status=?, duration_ms=?, error=?{progress_sql} WHERE id=?",
            (status, elapsed_ms, message, record_id),
        )
    if job_id:
        _update_job(job_id, db_path=db_path, status=status, message=message, duration_ms=elapsed_ms)


def run_index_file(file_id: str, job_id: str | None = None, db_path: Path | None = None) -> None:
    from . import parsers

    check = make_check(job_id, db_path)
    t0 = time.perf_counter()
    with db.connect(db_path) as con:
        row = con.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
        if not row:
            return
        session_id = row["session_id"]
        path = Path(row["path"])
        size = max(1, int(row["size_bytes"] or (path.stat().st_size if path.exists() else 1)))
        fmt = row["format"]
        con.execute("DELETE FROM records WHERE file_id=?", (file_id,))
        con.execute(
            "UPDATE files SET status='indexing', indexed_records=0, epoch_fields_json='[]', message_types_json='{}', "
            "epoch_text_fields_json='[]', ubx_clock_json=NULL, bytes_read=0, progress=0, error='' WHERE id=?",
            (file_id,),
        )
    if job_id:
        _update_job(job_id, db_path=db_path, status="running", progress=0.0, message=f"Indexing {path.name}")

    batch: list[tuple[str, int, str, int | None, int | None, str | None, str | None]] = []
    insert = "INSERT INTO records(file_id, line_no, text, source_offset, source_size, capture_ns, dlt_clock) VALUES(?,?,?,?,?,?,?)"
    position = parsers.SourcePosition()

    batch_bytes = 0
    count = 0
    bytes_done = 0
    last_report = time.monotonic()

    def on_progress(consumed: int) -> None:
        nonlocal bytes_done, last_report
        check()
        bytes_done = max(bytes_done, int(consumed))
        now_m = time.monotonic()
        if now_m - last_report >= _PROGRESS_REPORT_S:
            last_report = now_m
            prog = min(0.99, bytes_done / size)
            est = int(count / prog) if prog > 0.01 and count > 0 else count
            with db.connect(db_path) as con:
                con.execute(
                    "UPDATE files SET indexed_records=?, estimated_lines=?, bytes_read=?, progress=? WHERE id=?",
                    (count, est, bytes_done, prog, file_id),
                )
            if job_id:
                _update_job(job_id, db_path=db_path, progress=prog, message=f"Indexed {count:,} records")

    try:
        for record_text in parsers.iter_records(path, fmt, on_progress, position=position):
            if (count & _CHECK_EVERY_MASK) == 0:
                check()
            count += 1
            clock = str(position.capture_ns) if position.capture_ns is not None else None
            batch.append((file_id, position.line_no or count, record_text, position.offset, position.size, clock, position.dlt_clock))
            batch_bytes += len(record_text)
            if len(batch) >= config.BATCH_SIZE or batch_bytes >= _BATCH_MAX_BYTES:
                with db.connect(db_path) as con:
                    con.executemany(insert, batch)
                batch = []
                batch_bytes = 0
                prog = min(0.99, bytes_done / size) if bytes_done else min(0.95, 0.1)
                with db.connect(db_path) as con:
                    con.execute(
                        "UPDATE files SET indexed_records=?, bytes_read=?, progress=? WHERE id=?",
                        (count, bytes_done, prog, file_id),
                    )
                if job_id:
                    _update_job(job_id, db_path=db_path, progress=prog, message=f"Indexed {count:,} records")

        if batch:
            with db.connect(db_path) as con:
                con.executemany(insert, batch)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        mem_kb = current_rss_kb()
        # Discover sparse attributes over the whole stream, not just the preview.
        fields = position.epoch_fields
        fields.pop('timestamp', None)
        primary = ("lat", "lon", "altitude_m", "speed_mps", "heading_deg", "fix_valid", "satellites_used")
        ordered = [key for key in primary if key in fields] + sorted(fields.keys() - primary)
        text_fields = [key for key in ordered if fields[key] is str]
        models = {name: model.summary() for name, model in position.message_types.items()}
        receiver = position.ubx_clock
        clock_json = None
        if receiver:
            clock_json = json.dumps({'week': receiver.week, 'utc': receiver.utc})
            if count:
                ordered.append('gps_time_ms')
            for model in models.values():
                if model['timed']:
                    model['fields'].append('gps_time_ms')
        with db.connect(db_path) as con:
            con.execute(
                "UPDATE files SET status='ready', indexed_records=?, estimated_lines=?, epoch_fields_json=?, "
                "message_types_json=?, epoch_text_fields_json=?, ubx_clock_json=?, bytes_read=?, progress=1.0, duration_ms=?, error='' WHERE id=?",
                (count, count, json.dumps(ordered), json.dumps(models), json.dumps(text_fields), clock_json, size, elapsed_ms, file_id),
            )
            db.touch_session(con, session_id)
        if job_id:
            _update_job(
                job_id,
                db_path=db_path,
                status="done",
                progress=1.0,
                message=f"Indexed {count:,} records",
                duration_ms=elapsed_ms,
                memory_kb=mem_kb,
            )
    except JobCancelled:
        _finalize_worker(
            db_path, table="files", record_id=file_id, job_id=job_id, t0=t0,
            status="cancelled", message=_CANCELLED_MESSAGE,
        )
    except Exception as exc:
        _finalize_worker(
            db_path, table="files", record_id=file_id, job_id=job_id, t0=t0,
            status="error", message=str(exc), reset_progress=True,
        )


def run_extract_profile(profile_id: str, job_id: str | None = None, db_path: Path | None = None) -> None:
    _extract_profile(profile_id, job_id, db_path)


def _extract_profile(profile_id: str, job_id: str | None, db_path: Path | None = None) -> None:
    from . import gnss, matcher as matcher_mod, parsers

    check = make_check(job_id, db_path)
    t0 = time.perf_counter()
    with db.connect(db_path) as con:
        prof = con.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if not prof:
            return
        session_id = prof["session_id"]
        file_id = prof["file_id"] or ""
        cfg = json.loads(prof["config_json"] or "{}")
        con.execute("DELETE FROM extracted WHERE profile_id=?", (profile_id,))
        con.execute(
            "UPDATE profiles SET status='running', progress=0, error='', match_count=0, scanned_count=0 WHERE id=?",
            (profile_id,),
        )
        model = cfg.get('gnss_message')
        if model:
            source = con.execute('SELECT path, format, message_types_json FROM files WHERE id=?', (file_id,)).fetchone()
            models = json.loads(source['message_types_json']) if source else {}
            total_records = models.get(model, {}).get('samples', 0)
        elif file_id:
            total_records = con.execute("SELECT COUNT(*) FROM records WHERE file_id=?", (file_id,)).fetchone()[0]
        else:
            total_records = con.execute(
                "SELECT COUNT(*) FROM records r JOIN files f ON f.id=r.file_id WHERE f.session_id=?",
                (session_id,),
            ).fetchone()[0]

    if job_id:
        _update_job(job_id, db_path=db_path, status="running", progress=0.0, message="Preparing extraction")

    try:
        columns = cfg.get("epoch_fields")
        m = matcher_mod.EpochColumns(cfg) if columns is not None else matcher_mod.Matcher(cfg)
        with db.connect(db_path) as con:
            con.execute(
                "UPDATE profiles SET regex=?, flags=? WHERE id=?",
                (m.pattern, m.flags, profile_id),
            )

        fields_seen = ['time', *columns] if columns else []
        fields_set = set(fields_seen)
        numeric_set: set[str] = set()
        matched = 0
        scanned = 0
        packet_no = 0
        repeated = model and cfg.get('subpackets', False)
        batch: list[tuple[str, int | None, int, float | None, str, str, int | None, str | None]] = []
        insert = ('INSERT INTO extracted(profile_id, record_id, line_no, time_val, text, data_json, packet_no, track) '
                  'VALUES(?,?,?,?,?,?,?,?)')
        batch_bytes = 0
        last_report = time.monotonic()

        read_con = db.connect(db_path)
        try:
            if model:
                if not source or not total_records:
                    raise ValueError('The receiver file changed. Re-index it before extracting.')
                cur = parsers.message_records(Path(source['path']), source['format'], model, check,
                                             db.nmea_epochs(read_con, file_id))
            elif file_id:
                cur = read_con.execute(
                    "SELECT id, line_no, text, dlt_clock FROM records WHERE file_id=? ORDER BY id",
                    (file_id,),
                )
            else:
                cur = read_con.execute(
                    "SELECT r.id, r.line_no, r.text, r.dlt_clock FROM records r JOIN files f ON f.id=r.file_id "
                    "WHERE f.session_id=? ORDER BY r.id",
                    (session_id,),
                )

            while True:
                check()
                rows = list(islice(cur, config.BATCH_SIZE)) if model else cur.fetchmany(config.BATCH_SIZE)
                if not rows:
                    break
                for rec in rows:
                    scanned += 1
                    if (scanned & _CHECK_EVERY_MASK) == 0:
                        check()
                    text = rec["text"]
                    # Count original frames before conditions drop any of their blocks.
                    if repeated and rec['values'].get('block', 1) == 1:
                        packet_no += 1
                    extracted = m.project(rec['values']) if model else m(text, dlt_clock=rec["dlt_clock"])
                    if extracted is None:
                        continue
                    matched += 1
                    time_val = extracted.get("time")
                    if not is_finite_number(time_val):
                        time_val = None
                    else:
                        time_val = float(time_val)

                    for k, v in extracted.items():
                        if k not in fields_set:
                            fields_set.add(k)
                            fields_seen.append(k)
                        if is_finite_number(v):
                            numeric_set.add(k)

                    if columns is not None:
                        # The full epoch is already available by record_id for clipboard requests.
                        text = ""
                        payload_json = json.dumps(extracted, ensure_ascii=False, separators=(",", ":"))
                    else:
                        payload_json = json.dumps(extracted, ensure_ascii=False)
                    batch.append(
                        (
                            profile_id,
                            rec["id"],
                            int(rec["line_no"]),
                            time_val,
                            text,
                            payload_json,
                            packet_no if repeated else None,
                            gnss.track_label(rec['values']) if repeated else None,
                        )
                    )
                    batch_bytes += len(text) + len(payload_json)
                    if len(batch) >= config.BATCH_SIZE or batch_bytes >= _BATCH_MAX_BYTES:
                        with db.connect(db_path) as wcon:
                            wcon.executemany(insert, batch)
                        batch = []
                        batch_bytes = 0

                now_m = time.monotonic()
                if now_m - last_report >= _EXTRACT_REPORT_S:
                    last_report = now_m
                    prog = min(0.99, scanned / max(1, total_records))
                    with db.connect(db_path) as wcon:
                        wcon.execute(
                            "UPDATE profiles SET scanned_count=?, match_count=?, progress=? WHERE id=?",
                            (scanned, matched, prog, profile_id),
                        )
                    if job_id:
                        _update_job(
                            job_id,
                            db_path=db_path,
                            progress=prog,
                            message=f"Scanned {scanned:,}/{total_records:,} ({matched:,} matches)",
                        )
        finally:
            read_con.close()

        if batch:
            with db.connect(db_path) as wcon:
                wcon.executemany(insert, batch)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        mem_kb = current_rss_kb()
        numeric_ordered = [f for f in fields_seen if f in numeric_set]
        with db.connect(db_path) as con:
            con.execute(
                "UPDATE profiles SET status='ready', match_count=?, scanned_count=?, progress=1.0, "
                "fields_json=?, numeric_fields_json=?, duration_ms=?, memory_kb=?, error='' WHERE id=?",
                (
                    matched,
                    scanned,
                    json.dumps(fields_seen),
                    json.dumps(numeric_ordered),
                    elapsed_ms,
                    mem_kb,
                    profile_id,
                ),
            )
            db.touch_session(con, session_id)
        if job_id:
            _update_job(
                job_id,
                db_path=db_path,
                status="done",
                progress=1.0,
                message=f"Matched {matched:,} of {scanned:,} records",
                duration_ms=elapsed_ms,
                memory_kb=mem_kb,
            )
    except JobCancelled:
        _finalize_worker(
            db_path, table="profiles", record_id=profile_id, job_id=job_id, t0=t0,
            status="cancelled", message=_CANCELLED_MESSAGE,
        )
    except Exception as exc:
        _finalize_worker(
            db_path, table="profiles", record_id=profile_id, job_id=job_id, t0=t0,
            status="error", message=str(exc),
        )


def submit_index_file(session_id: str, file_id: str) -> str:
    jid = create_job(session_id, "index", file_id)
    _FUTURES[jid] = _executor().submit(run_index_file, file_id, jid, config.DB_PATH)
    return jid


def submit_extract_profile(profile_id: str, job_id: str) -> None:
    _FUTURES[job_id] = _executor().submit(run_extract_profile, profile_id, job_id, config.DB_PATH)

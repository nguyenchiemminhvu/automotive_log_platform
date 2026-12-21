"""Background job runner with progress updates, cancellation, and memory metrics."""
from __future__ import annotations

import json
import math
import resource
import sqlite3
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from itertools import islice
from pathlib import Path
from typing import Any, Callable

from . import config, db

_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="logjob")
_CANCEL_LOCK = threading.Lock()
_CANCEL_EVENTS: dict[str, threading.Event] = {}
_EXTRACTION_DONE: dict[str, threading.Event] = {}


class JobCancelled(Exception):
    """Raised when a running job is cancelled by the user."""


def current_rss_kb() -> int:
    """Return current process resident memory in KB (best-effort)."""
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
        with _CANCEL_LOCK:
            _CANCEL_EVENTS[jid] = threading.Event()
            if kind == "extract":
                _EXTRACTION_DONE[jid] = threading.Event()
    return jid


def extraction_done(job_id: str) -> threading.Event | None:
    """Only join live jobs, not unfinished database entries left by a restart."""
    with _CANCEL_LOCK:
        return _EXTRACTION_DONE.get(job_id)


def cancel_job(job_id: str) -> bool:
    with _CANCEL_LOCK:
        ev = _CANCEL_EVENTS.get(job_id)
        if ev is not None:
            ev.set()
    with db.connect() as con:
        row = con.execute("SELECT id, status, kind, target_id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            return False
        if row["status"] in ("queued", "running"):
            con.execute(
                "UPDATE jobs SET status='cancelled', message='Cancelled by user', updated_at=? WHERE id=?",
                (db.utc_now(), job_id),
            )
            if row["kind"] == "index":
                con.execute("UPDATE files SET status='cancelled', error='Cancelled by user' WHERE id=?", (row["target_id"],))
            elif row["kind"] == "extract":
                con.execute("UPDATE profiles SET status='cancelled', error='Cancelled by user' WHERE id=?", (row["target_id"],))
    return True


def make_check(job_id: str | None) -> Callable[[], None]:
    if not job_id:
        return lambda: None
    with _CANCEL_LOCK:
        ev = _CANCEL_EVENTS.get(job_id)

    def check() -> None:
        if ev is not None and ev.is_set():
            raise JobCancelled("Job cancelled by user")

    return check


def _finish_cancel_registry(job_id: str) -> None:
    with _CANCEL_LOCK:
        _CANCEL_EVENTS.pop(job_id, None)
        done = _EXTRACTION_DONE.pop(job_id, None)
        if done is not None:
            done.set()


def _update_job(
    job_id: str,
    *,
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
    with db.connect() as con:
        con.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", vals)


def run_index_file(file_id: str, job_id: str | None = None) -> None:
    from . import parsers

    check = make_check(job_id)
    t0 = time.perf_counter()
    with db.connect() as con:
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
        _update_job(job_id, status="running", progress=0.0, message=f"Indexing {path.name}")

    batch: list[tuple[str, int, str, int | None, int | None, str | None, str | None]] = []
    insert = "INSERT INTO records(file_id, line_no, text, source_offset, source_size, capture_ns, dlt_clock) VALUES(?,?,?,?,?,?,?)"
    position = parsers.SourcePosition()

    batch_bytes = 0
    max_batch_bytes = 8 * 1024 * 1024
    count = 0
    bytes_done = 0
    last_report = time.monotonic()

    def on_progress(consumed: int) -> None:
        nonlocal bytes_done, last_report
        check()
        bytes_done = max(bytes_done, int(consumed))
        now_m = time.monotonic()
        if now_m - last_report >= 0.25:
            last_report = now_m
            prog = min(0.99, bytes_done / size)
            est = int(count / prog) if prog > 0.01 and count > 0 else count
            with db.connect() as con:
                con.execute(
                    "UPDATE files SET indexed_records=?, estimated_lines=?, bytes_read=?, progress=? WHERE id=?",
                    (count, est, bytes_done, prog, file_id),
                )
            if job_id:
                _update_job(job_id, progress=prog, message=f"Indexed {count:,} records")

    try:
        for record_text in parsers.iter_records(path, fmt, on_progress, position=position):
            if (count & 0xFF) == 0:
                check()
            count += 1
            clock = str(position.capture_ns) if position.capture_ns is not None else None
            batch.append((file_id, position.line_no or count, record_text, position.offset, position.size, clock, position.dlt_clock))
            batch_bytes += len(record_text)
            if len(batch) >= config.BATCH_SIZE or batch_bytes >= max_batch_bytes:
                with db.connect() as con:
                    con.executemany(insert, batch)
                batch = []
                batch_bytes = 0
                prog = min(0.99, bytes_done / size) if bytes_done else min(0.95, 0.1)
                with db.connect() as con:
                    con.execute(
                        "UPDATE files SET indexed_records=?, bytes_read=?, progress=? WHERE id=?",
                        (count, bytes_done, prog, file_id),
                    )
                if job_id:
                    _update_job(job_id, progress=prog, message=f"Indexed {count:,} records")

        if batch:
            with db.connect() as con:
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
        with db.connect() as con:
            con.execute(
                "UPDATE files SET status='ready', indexed_records=?, estimated_lines=?, epoch_fields_json=?, "
                "message_types_json=?, epoch_text_fields_json=?, ubx_clock_json=?, bytes_read=?, progress=1.0, duration_ms=?, error='' WHERE id=?",
                (count, count, json.dumps(ordered), json.dumps(models), json.dumps(text_fields), clock_json, size, elapsed_ms, file_id),
            )
            db.touch_session(con, session_id)
        if job_id:
            _update_job(
                job_id,
                status="done",
                progress=1.0,
                message=f"Indexed {count:,} records",
                duration_ms=elapsed_ms,
                memory_kb=mem_kb,
            )
    except JobCancelled:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with db.connect() as con:
            con.execute(
                "UPDATE files SET status='cancelled', duration_ms=?, error='Cancelled by user' WHERE id=?",
                (elapsed_ms, file_id),
            )
        if job_id:
            _update_job(job_id, status="cancelled", message="Cancelled by user", duration_ms=elapsed_ms)
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with db.connect() as con:
            con.execute(
                "UPDATE files SET status='error', duration_ms=?, error=?, progress=0 WHERE id=?",
                (elapsed_ms, str(exc), file_id),
            )
        if job_id:
            _update_job(job_id, status="error", message=str(exc), duration_ms=elapsed_ms)
    finally:
        if job_id:
            _finish_cancel_registry(job_id)


def _is_numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def run_extract_profile(profile_id: str, job_id: str | None = None) -> None:
    try:
        _extract_profile(profile_id, job_id)
    finally:
        if job_id:
            _finish_cancel_registry(job_id)


def _extract_profile(profile_id: str, job_id: str | None) -> None:
    from . import gnss, matcher as matcher_mod, parsers

    check = make_check(job_id)
    t0 = time.perf_counter()
    with db.connect() as con:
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
        _update_job(job_id, status="running", progress=0.0, message="Preparing extraction")

    try:
        columns = cfg.get("epoch_fields")
        m = matcher_mod.EpochColumns(cfg) if columns is not None else matcher_mod.Matcher(cfg)
        with db.connect() as con:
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
        max_batch_bytes = 8 * 1024 * 1024
        last_report = time.monotonic()

        read_con = db.connect()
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
                    if (scanned & 0xFF) == 0:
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
                    if not _is_numeric(time_val):
                        time_val = None
                    else:
                        time_val = float(time_val)

                    for k, v in extracted.items():
                        if k not in fields_set:
                            fields_set.add(k)
                            fields_seen.append(k)
                        if _is_numeric(v):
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
                    if len(batch) >= config.BATCH_SIZE or batch_bytes >= max_batch_bytes:
                        with db.connect() as wcon:
                            wcon.executemany(insert, batch)
                        batch = []
                        batch_bytes = 0

                now_m = time.monotonic()
                if now_m - last_report >= 0.2:
                    last_report = now_m
                    prog = min(0.99, scanned / max(1, total_records))
                    with db.connect() as wcon:
                        wcon.execute(
                            "UPDATE profiles SET scanned_count=?, match_count=?, progress=? WHERE id=?",
                            (scanned, matched, prog, profile_id),
                        )
                    if job_id:
                        _update_job(
                            job_id,
                            progress=prog,
                            message=f"Scanned {scanned:,}/{total_records:,} ({matched:,} matches)",
                        )
        finally:
            read_con.close()

        if batch:
            with db.connect() as wcon:
                wcon.executemany(insert, batch)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        mem_kb = current_rss_kb()
        numeric_ordered = [f for f in fields_seen if f in numeric_set]
        with db.connect() as con:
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
                status="done",
                progress=1.0,
                message=f"Matched {matched:,} of {scanned:,} records",
                duration_ms=elapsed_ms,
                memory_kb=mem_kb,
            )
    except JobCancelled:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with db.connect() as con:
            con.execute(
                "UPDATE profiles SET status='cancelled', duration_ms=?, error='Cancelled by user' WHERE id=?",
                (elapsed_ms, profile_id),
            )
        if job_id:
            _update_job(job_id, status="cancelled", message="Cancelled by user", duration_ms=elapsed_ms)
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        with db.connect() as con:
            con.execute(
                "UPDATE profiles SET status='error', duration_ms=?, error=? WHERE id=?",
                (elapsed_ms, str(exc), profile_id),
            )
        if job_id:
            _update_job(job_id, status="error", message=str(exc), duration_ms=elapsed_ms)


def submit_index_file(session_id: str, file_id: str) -> str:
    jid = create_job(session_id, "index", file_id)
    _EXECUTOR.submit(run_index_file, file_id, jid)
    return jid


def submit_extract_profile(profile_id: str, job_id: str) -> None:
    _EXECUTOR.submit(run_extract_profile, profile_id, job_id)

"""Normalize SOME/IP payload definitions once; extraction uses only selected binary rules."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from pathlib import PurePosixPath
from typing import Any, BinaryIO

from . import db, matcher, someip, someip_arxml, someip_wireshark

_VALID_KINDS = frozenset({"arxml", "wireshark", "csv"})
_MAX_CATALOG_BYTES = 64 * 1024 * 1024
_MAX_CATALOG_LAYOUTS = 20_000


def _normalize_relpath(raw: str) -> str:
    cleaned = (raw or "").replace("\\", "/").strip()
    parts = [p for p in PurePosixPath(cleaned).parts if p not in ("", "/", ".", "..")]
    return "/".join(parts) or "upload"


def _source_name(paths: list[str], kind: str) -> str:
    first = _normalize_relpath(paths[0]) if paths else "upload"
    parts = PurePosixPath(first).parts
    if kind == "csv":
        return parts[-1] if parts else first
    if len(parts) > 1:
        return parts[0]
    return parts[0] if parts else first


def _csv_layout(name: str, stream: BinaryIO) -> dict[str, Any]:
    if not name.lower().endswith(".csv"):
        raise ValueError("Choose a CSV offset table.")
    stream.seek(0)
    raw_bytes = stream.read()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("CSV offset table must be valid UTF-8 text.") from exc
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    headers = [re.sub(r"[^a-z0-9]", "", col.lower()) for col in next(reader, [])]
    aliases = {"field": "fieldname", "type": "datatype", "offsetdecimal": "offset"}
    headers = [aliases.get(col, col) for col in headers]
    if any(headers.count(key) != 1 for key in ("fieldname", "datatype", "offset")):
        raise ValueError("Expected CSV headers: field_name, data type, offset (bytes from the start of the payload).")
    fields: list[dict[str, Any]] = []
    names: set[str] = set()
    for row in reader:
        if not any(col.strip() for col in row):
            continue
        line = f"CSV row {reader.line_num}"
        if len(row) != len(headers):
            raise ValueError(f"{line}: expected {len(headers)} columns.")
        entry = dict(zip(headers, (col.strip() for col in row)))
        path = entry["fieldname"]
        if not path or path in names:
            raise ValueError(f"{line}: provide a distinct, non-empty field name.")
        names.add(path)
        kind = (
            entry["datatype"]
            .lower()
            .replace("uint", "u")
            .replace("sint", "i")
            .replace("int", "i")
            .replace("float", "f")
        )
        if kind not in matcher.BINARY_FORMATS:
            raise ValueError(f"{line}: unsupported type {entry['datatype']!r}. Use {', '.join(matcher.BINARY_FORMATS)}.")
        raw = entry["offset"]
        if not re.fullmatch(r"([0-9]{1,10}|0[xX][0-9a-fA-F]{1,8})", raw):
            raise ValueError(f"{line}: expected a non-negative decimal or 0x-prefixed byte offset.")
        offset = int(raw, 16 if raw.lower().startswith("0x") else 10)
        if offset + matcher.BINARY_FORMATS[kind][1] > someip.MAX_MESSAGE:
            raise ValueError(f"{line}: offset exceeds the maximum SOME/IP message size.")
        fields.append({"path": path, "offset": offset, "type": kind, "endian": "big"})
        if len(fields) > matcher.MAX_BINARY_RULES:
            raise ValueError(f"CSV tables support at most {matcher.MAX_BINARY_RULES} fields.")
    if not fields:
        raise ValueError("The CSV contains no payload fields.")
    layout: dict[str, Any] = {"service": "", "method": "", "fields": fields}
    ids = re.search(r"0x([a-f0-9]{1,4})[_-]0x([a-f0-9]{1,4})\.csv$", name, re.I)
    if ids:
        layout.update(service_id=int(ids[1], 16), method_id=int(ids[2], 16))
    return layout


def _validate_field(raw: dict[str, Any], used: set[str]) -> dict[str, Any]:
    path = str(raw.get("path") or "").strip()
    if not path:
        raise ValueError("Layout field is missing a path.")
    kind = str(raw.get("type") or "")
    if kind not in matcher.BINARY_FORMATS:
        raise ValueError(f"Unsupported field type {kind!r} for {path!r}.")
    offset = raw.get("offset")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError(f"Invalid byte offset for {path!r}.")
    endian = raw.get("endian", "big")
    if endian not in ("big", "little"):
        raise ValueError(f"Invalid endianness {endian!r} for {path!r}.")
    leaf = path.rsplit(".", 1)[-1]
    field_name = matcher.sanitize_field_name(leaf, used)
    out: dict[str, Any] = {
        "path": path,
        "field_name": field_name,
        "type": kind,
        "offset": offset,
        "endian": endian,
    }
    values = raw.get("values")
    if isinstance(values, dict) and values:
        clean_values = {str(k): str(v) for k, v in values.items()}
        out["values"] = clean_values
        used.add(f"{field_name}_label")
    return out


def import_layouts(sid: str, kind: str, files: list[tuple[str, BinaryIO]]) -> list[dict[str, Any]]:
    kind = (kind or "").strip().lower()
    if kind not in _VALID_KINDS:
        raise ValueError("Unsupported layout format. Use arxml, wireshark, or csv.")
    if not files:
        raise ValueError("Select at least one definition file.")
    normalized_files = [(_normalize_relpath(name), stream) for name, stream in files]
    source = _source_name([name for name, _ in normalized_files], kind)
    if kind == "csv":
        if len(normalized_files) != 1:
            raise ValueError("Select one CSV offset table.")
        parsed = [_csv_layout(normalized_files[0][0], normalized_files[0][1])]
    elif kind == "arxml":
        parsed = someip_arxml.parse(normalized_files)
    else:
        parsed = someip_wireshark.parse(normalized_files)

    # Parse completely before acquiring the SQLite write lock.
    rows: dict[str, tuple[dict[str, Any], str]] = {}
    size = 0
    for item in parsed:
        raw_fields = item.get("fields") or []
        if len(raw_fields) > matcher.MAX_BINARY_RULES:
            raw_fields = raw_fields[: matcher.MAX_BINARY_RULES]
        used: set[str] = set()
        fields = [_validate_field(f, used) for f in raw_fields]
        summary: dict[str, Any] = {
            "kind": kind,
            "source": source,
            "service": str(item.get("service") or ""),
            "method": str(item.get("method") or ""),
            "field_count": len(fields),
        }
        for opt_int in ("service_id", "method_id", "interface_version", "message_type"):
            if item.get(opt_int) is not None:
                summary[opt_int] = int(item[opt_int])
        if item.get("warning"):
            summary["warning"] = str(item["warning"])
        data = json.dumps(fields, separators=(",", ":"), ensure_ascii=False)
        metadata = json.dumps(summary, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        size += len(data) + len(metadata)
        if size > _MAX_CATALOG_BYTES or len(rows) >= _MAX_CATALOG_LAYOUTS:
            raise ValueError("Layout catalog too large. Choose a smaller set of definitions.")
        digest = hashlib.sha256(metadata.encode("utf-8"))
        digest.update(data.encode("utf-8"))
        layout_id = digest.hexdigest()
        summary["id"] = layout_id
        rows[layout_id] = (summary, data)
    if not rows:
        raise ValueError("No SOME/IP layouts found. Check that the folder contains the matching definitions.")
    with db.connect() as con:
        con.executemany(
            "INSERT OR IGNORE INTO someip_layouts(session_id, id, summary_json, fields_json) VALUES(?,?,?,?)",
            ((sid, key, json.dumps(summary, separators=(",", ":"), ensure_ascii=False), data)
             for key, (summary, data) in rows.items()),
        )
        db.touch_session(con, sid)
    return _sort_summaries([summary for summary, _ in rows.values()])


def _sort_summaries(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda x: (
            x.get("service_id") is None,
            x.get("service_id", 0),
            x.get("method_id") is None,
            x.get("method_id", 0),
            x.get("interface_version", -1),
            x.get("message_type", -1),
            x.get("source", ""),
        ),
    )


def _parse_id_filter(value: str | None) -> int | None:
    if value is None or not value.strip():
        return None
    raw = value.strip()
    try:
        num = int(raw, 16) if raw.lower().startswith("0x") else int(raw, 10)
    except ValueError:
        try:
            num = int(raw, 16)
        except ValueError:
            return None
    return num if 0 <= num <= 0xFFFF else None


def list_layouts(
    sid: str,
    *,
    service_id: str | None = None,
    method_id: str | None = None,
    kind: str | None = None,
    source: str | None = None,
    q: str | None = None,
) -> list[dict[str, Any]]:
    svc = _parse_id_filter(service_id)
    mth = _parse_id_filter(method_id)
    kind_f = (kind or "").strip().lower()
    source_f = (source or "").strip()
    needle = (q or "").strip().lower()
    with db.connect() as con:
        rows = con.execute(
            "SELECT summary_json FROM someip_layouts WHERE session_id=?",
            (sid,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = json.loads(row["summary_json"])
        if kind_f and item.get("kind") != kind_f:
            continue
        if source_f and item.get("source") != source_f:
            continue
        if svc is not None and item.get("service_id") != svc:
            continue
        if mth is not None and item.get("method_id") != mth:
            continue
        if needle:
            sid_hex = f"0x{item['service_id']:04x}" if item.get("service_id") is not None else ""
            mid_hex = f"0x{item['method_id']:04x}" if item.get("method_id") is not None else ""
            hay = " ".join((
                sid_hex, mid_hex, item.get("service", ""), item.get("method", ""), item.get("source", ""), item.get("kind", "")
            )).lower()
            if needle not in hay:
                continue
        out.append(item)
    return _sort_summaries(out)


def list_sources(sid: str) -> list[dict[str, Any]]:
    with db.connect() as con:
        rows = con.execute(
            "SELECT summary_json FROM someip_layouts WHERE session_id=?",
            (sid,),
        ).fetchall()
    counts: dict[tuple[str, str], int] = {}
    for row in rows:
        item = json.loads(row["summary_json"])
        key = (item.get("kind", ""), item.get("source", ""))
        counts[key] = counts.get(key, 0) + 1
    return [
        {"kind": kind, "source": source, "count": count}
        for (kind, source), count in sorted(counts.items())
    ]


def get_layout(sid: str, layout_id: str) -> dict[str, Any] | None:
    with db.connect() as con:
        row = con.execute(
            "SELECT summary_json, fields_json FROM someip_layouts WHERE session_id=? AND id=?",
            (sid, layout_id),
        ).fetchone()
    if not row:
        return None
    item = json.loads(row["summary_json"])
    item["fields"] = json.loads(row["fields_json"])
    return item


def delete_layouts(
    sid: str,
    *,
    layout_id: str | None = None,
    source: str | None = None,
    kind: str | None = None,
) -> int:
    with db.connect() as con:
        if layout_id:
            cur = con.execute(
                "DELETE FROM someip_layouts WHERE session_id=? AND id=?",
                (sid, layout_id),
            )
            deleted = cur.rowcount
        elif source or kind:
            rows = con.execute(
                "SELECT id, summary_json FROM someip_layouts WHERE session_id=?",
                (sid,),
            ).fetchall()
            ids = []
            for r in rows:
                s = json.loads(r["summary_json"])
                if source and s.get("source") != source:
                    continue
                if kind and s.get("kind") != kind:
                    continue
                ids.append((sid, r["id"]))
            con.executemany("DELETE FROM someip_layouts WHERE session_id=? AND id=?", ids)
            deleted = len(ids)
        else:
            cur = con.execute("DELETE FROM someip_layouts WHERE session_id=?", (sid,))
            deleted = cur.rowcount
        if deleted:
            db.touch_session(con, sid)
    return deleted


def scan_pcap_messages(file_id: str, limit: int = 25_000) -> list[dict[str, Any]]:
    counts: dict[tuple[int, int, int | None, int | None, str], int] = {}
    with db.connect() as con:
        cur = con.execute(
            "SELECT text FROM records WHERE file_id=? ORDER BY id ASC LIMIT ?",
            (file_id, limit),
        )
        for (text,) in cur:
            if '"protocol":"SOME/IP"' not in text:
                continue
            try:
                row = json.loads(text)
            except ValueError:
                continue
            if row.get("protocol") != "SOME/IP":
                continue
            raw_sid = row.get("service_id")
            raw_mid = row.get("method_id")
            if not isinstance(raw_sid, str) or not isinstance(raw_mid, str):
                continue
            try:
                sid_num = int(raw_sid, 16)
                mid_num = int(raw_mid, 16)
            except ValueError:
                continue
            iv = row.get("interface_version")
            iv_num = int(iv) if isinstance(iv, int) and not isinstance(iv, bool) else None
            raw_mt = row.get("message_type")
            try:
                mt_num = (int(raw_mt, 16) & ~0x60) if isinstance(raw_mt, str) else None
            except ValueError:
                mt_num = None
            mt_name = str(row.get("message_type_name") or "")
            key = (sid_num, mid_num, iv_num, mt_num, mt_name)
            counts[key] = counts.get(key, 0) + 1
    out = [
        {
            "service_id": sid_num,
            "method_id": mid_num,
            "interface_version": iv_num,
            "message_type": mt_num,
            "message_type_name": mt_name,
            "count": cnt,
        }
        for (sid_num, mid_num, iv_num, mt_num, mt_name), cnt in counts.items()
    ]
    out.sort(key=lambda x: (-x["count"], x["service_id"], x["method_id"]))
    return out

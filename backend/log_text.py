"""Clipboard text for extracted rows, separate from the searchable index."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import tzinfo

from . import parsers, pcap


class SourceUnavailable(Exception):
    """The indexed source for a selected entry no longer exists."""


def _legacy_source(con, profile, entry):
    # Before record_id, all-file profiles could have the same line number in several files.
    # Match the indexed text as well; break exact ties in the original extraction order.
    candidates = con.execute(
        "SELECT r.id AS record_id, r.source_offset, r.source_size, r.capture_ns, f.format, f.path "
        "FROM files f JOIN records r ON r.file_id=f.id "
        "WHERE f.session_id=? AND (?='' OR f.id=?) AND r.line_no=? AND r.text=? ORDER BY r.id",
        (profile['session_id'], profile['file_id'], profile['file_id'], entry['line_no'], entry['text']),
    ).fetchall()
    if not candidates:
        raise SourceUnavailable
    if len(candidates) == 1:
        return candidates[0]
    index = con.execute(
        "SELECT COUNT(*) FROM extracted WHERE profile_id=? AND id<? AND line_no=? AND text=?",
        (profile['id'], entry['id'], entry['line_no'], entry['text']),
    ).fetchone()[0]
    if index >= len(candidates):
        raise SourceUnavailable
    return candidates[index]


def selected_text(con: sqlite3.Connection, pid: str, ids: list[int], zone: tzinfo) -> str:
    profile = con.execute("SELECT id, session_id, file_id, json_extract(config_json, '$.gnss_message') AS model "
                          "FROM profiles WHERE id=?", (pid,)).fetchone()
    if not profile:
        raise LookupError
    rows = con.execute(
        "SELECT requested.key AS pos, e.id, e.line_no, e.record_id, r.source_offset, r.source_size, r.capture_ns, "
        "f.format, f.path, CASE WHEN ? THEN e.data_json WHEN f.format IN ('DLT','CSV') THEN NULL "
        "WHEN f.format IN ('UBX','NMEA') THEN r.text ELSE e.text END AS text "
        "FROM json_each(?) AS requested LEFT JOIN extracted e ON e.id=requested.value AND e.profile_id=? "
        "LEFT JOIN records r ON r.id=e.record_id LEFT JOIN files f ON f.id=r.file_id AND f.session_id=?",
        (bool(profile['model']), json.dumps(ids), pid, profile['session_id']),
    )
    # Index by request position instead of sorting entire log payloads in SQLite.
    lines = [''] * len(ids)
    size = 0

    def store(pos: int, text: str) -> None:
        nonlocal size
        size += len(text)
        if size > 16 * 1024 * 1024:
            raise OverflowError('Selection too large. Select fewer log entries.')
        lines[pos] = text

    reads = defaultdict(list)
    packets = defaultdict(list)
    links = []
    for row in rows:
        if row['id'] is None:
            raise LookupError
        if profile['model']:
            store(row['pos'], row['text'])
            continue
        source = row
        if row['record_id'] is None:
            source = _legacy_source(con, profile, row)
            links.append((source['record_id'], row['id']))
        fmt = source['format']
        if fmt == 'TEXT' or fmt in parsers.GNSS_FORMATS:
            store(row['pos'], row['text'])
        elif fmt == 'PCAP':
            packet = json.loads(row['text'])
            if source['capture_ns'] is None and packet['timestamp'] is not None:
                packets[source['path']].append((packet['packet_no'], row['pos'], source['record_id']))
            else:
                clock = int(source['capture_ns']) if source['capture_ns'] is not None else None
                store(row['pos'], pcap.packet_text(packet, zone, clock))
        elif fmt in ('CSV', 'DLT'):
            reads[source['path'], fmt].append((row['line_no'], row['pos'], source['record_id'],
                                               source['source_offset'], source['source_size']))
        else:
            raise SourceUnavailable

    # Seek directly for current indexes. Scan an older file once per selection and cache missing offsets.
    spans = []
    for (path, fmt), entries in reads.items():
        missing = {line for line, _, _, start, _ in entries if start is None}
        recovered = {}
        with open(path, 'rb') as source:
            if missing:
                for line, span in enumerate(parsers.source_spans(source, fmt), 1):
                    if line in missing:
                        recovered[line] = span
                        if len(recovered) == len(missing):
                            break
                if len(recovered) != len(missing):
                    raise SourceUnavailable
            for line, pos, record_id, start, length in sorted(entries):
                if start is None:
                    start, length = recovered[line]
                    spans.append((start, length, record_id))
                source.seek(start)
                data = source.read(length)
                if len(data) != length:
                    raise SourceUnavailable
                store(pos, parsers.source_text(data, fmt, zone))
    clocks = []
    for path, entries in packets.items():
        with open(path, 'rb') as source:
            times = pcap.capture_clocks(source)
            current = 0
            for number, pos, record_id in sorted(entries):
                while current < number:
                    clock = next(times, None)
                    current += 1
                if clock is None:
                    raise SourceUnavailable
                clocks.append((str(clock), record_id))
                text = con.execute('SELECT text FROM records WHERE id=?', (record_id,)).fetchone()[0]
                store(pos, pcap.packet_text(json.loads(text), zone, clock))
    if clocks:
        con.executemany('UPDATE records SET capture_ns=? WHERE id=?', clocks)
    if links:
        con.executemany('UPDATE extracted SET record_id=? WHERE id=?', links)
    if spans:
        con.executemany('UPDATE records SET source_offset=?, source_size=? WHERE id=?', spans)
    return '\n'.join(lines)

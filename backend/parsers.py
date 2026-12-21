import csv
import json
import math
import re
import sqlite3
from contextlib import closing
import struct
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from itertools import chain
from pathlib import Path
from typing import BinaryIO, Callable, Iterator

from . import gnss, nmea, ubx
from .config import MAX_LINE_BYTES
from .pcap import CAPTURE_MAGIC, iter_packets

GNSS_FORMATS = ("UBX", "NMEA")
FORMATS = ("TEXT", "CSV", "DLT", "PCAP", *GNSS_FORMATS)
_DLT = b"DLT\x01"
_DLT_PAIR_WINDOW = 1024 * 1024  # Source bytes, not a time tolerance.
_DELIMITERS = ",;\t|"
if MAX_LINE_BYTES > csv.field_size_limit():
    csv.field_size_limit(MAX_LINE_BYTES)


def detect_format(name: str, first: bytes) -> str:
    if first[:4] in CAPTURE_MAGIC:
        return "PCAP"
    if first.startswith(_DLT):
        return "DLT"
    suffix = Path(name).suffix.lower()
    if suffix == ".ubx" or first.startswith(b"\xb5\x62"):
        return "UBX"
    if suffix == ".nmea":
        return "NMEA"
    if suffix in (".pcap", ".pcapng", ".cap"):
        return "PCAP"
    if suffix == ".dlt":
        return "DLT"
    if suffix in (".csv", ".tsv"):
        return "CSV"
    if suffix not in (".txt", ".log", ".out"):
        lines = first[:8192].decode("utf-8-sig", "replace").splitlines()
        if lines and not lines[0].startswith("$"):
            for sep in _DELIMITERS:
                n = lines[0].count(sep)
                if n and (len(lines) == 1 or lines[1].count(sep) == n):
                    return "CSV"
    return "TEXT"


@dataclass
class SourcePosition:
    """Reused across the indexing stream; each input file has exactly one format."""
    offset: int | None = None
    size: int | None = None
    capture_ns: int | None = None
    dlt_clock: str | None = None
    epoch_fields: dict[str, type] = field(default_factory=dict)
    message_types: dict[str, gnss.MessageType] = field(default_factory=dict)
    timed_messages: set[str] = field(default_factory=set)
    ubx_clock: ubx.ReceiverClock | None = None
    line_no: int | None = None

    def observe(self, message: gnss.Message) -> None:
        if message.name not in self.message_types:
            self.message_types[message.name] = gnss.MessageType()
        self.message_types[message.name].observe(message)

    def set_clock(self, nanos: int | None) -> None:
        self.capture_ns = nanos


def iter_records(path: Path, fmt: str, progress: Callable[[int], None], *,
                 position: SourcePosition | None = None) -> Iterator[str]:
    with path.open("rb") as source:
        last = 0

        def advance(offset: int) -> None:
            nonlocal last
            if offset - last >= 128 * 1024:
                last = offset
                progress(offset)

        if fmt == "TEXT":
            yield from _lines(source, advance)
        elif fmt == "DLT":
            yield from _ordered_dlt(source, advance, position)
        elif fmt in ("CSV", "PCAP", *GNSS_FORMATS):
            if fmt == "CSV":
                records = _csv(source, advance, position)
            elif fmt == "PCAP":
                records = iter_packets(source, advance, position.set_clock if position else None)
            elif fmt == "UBX":
                clock = ubx.ReceiverClock()
                if position:
                    position.ubx_clock = clock
                records = ubx.iter_epochs(source, advance, position.observe if position else None, clock)
            else:
                if path.suffix.lower() != ".nmea":
                    raise ValueError("NMEA requires a .nmea file")
                records = nmea.iter_epochs(source, advance, position.observe if position else None,
                                           position.timed_messages if position else None)
            fields = position.epoch_fields if position and fmt in GNSS_FORMATS else None
            for row in records:
                if fields is not None:
                    for key, value in row.items():
                        fields.setdefault(key, type(value))
                yield json.dumps(row, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            if position and fmt == 'NMEA':
                for name in position.timed_messages:
                    position.message_types[name].timed = True
        else:
            raise ValueError(f"Unsupported log format: {fmt}")
        if not last or source.tell() != last:
            progress(source.tell())


def message_records(path: Path, fmt: str, name: str, check: Callable[[], None],
                    epochs: Iterator[float]) -> Iterator[dict]:
    """Revisit the source only on demand, without indexing every sensor block as a log line."""
    def advance(_: int) -> None:
        check()

    with path.open('rb') as source:
        if fmt == 'UBX':
            records = ubx.iter_samples(source, advance, name)
        elif fmt == 'NMEA' and path.suffix.lower() == '.nmea':
            records = nmea.iter_samples(source, advance, name, epochs)
        else:
            raise ValueError('Select a UBX or .nmea file for message extraction')
        for line, values in enumerate(records, 1):
            yield {'id': None, 'line_no': line, 'text': '', 'values': values}


def _lines(source: BinaryIO, advance: Callable[[int], None], csv_mode=False) -> Iterator[str]:
    offset = 0
    while raw := source.readline(MAX_LINE_BYTES + 1):
        if len(raw) > MAX_LINE_BYTES:
            raise ValueError(f"Line at byte {offset} exceeds {MAX_LINE_BYTES} bytes")
        line = raw.decode("utf-8" if offset else "utf-8-sig", "replace")
        offset += len(raw)
        advance(offset)
        yield line if csv_mode else line.removesuffix("\n").removesuffix("\r")


_CLOCK = re.compile(r"(timestamp|time|ts|epoch|epochtime|unix|unixtime|datetime|utc)(s|ms|us|ns|sec|seconds)?$")
_CLOCK_ONLY = re.compile(r"\d+:[0-5]\d:[0-5]\d(?:[.,]\d+)?")


def _seconds(value: str, unit: str | None) -> float | None:
    value = value.strip().replace(",", ".")
    try:
        num = float(value)
    except ValueError:
        try:
            if _CLOCK_ONLY.fullmatch(value):
                hours, minutes, seconds = value.split(":")
                return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            # Parse the fraction separately: datetime otherwise drops nanoseconds.
            fraction = re.search(r"(?<=:\d\d)\.\d+", value)
            if fraction:
                value = value[:fraction.start()] + value[fraction.end():]
            dt = datetime.fromisoformat(value.removesuffix("Z"))
            if not dt.tzinfo:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp() + (float(fraction[0]) if fraction else 0)
        except (ValueError, OverflowError, OSError):
            return None
    if not math.isfinite(num):
        return None
    if not unit:
        for threshold, scale in ((1e17, 1e9), (1e14, 1e6), (1e11, 1e3)):
            if abs(num) >= threshold:
                return num / scale
    return num / {"ms": 1e3, "us": 1e6, "ns": 1e9}.get(unit, 1)


def _csv_rows(source: BinaryIO, advance: Callable[[int], None]):
    # Limit the whole logical row in bytes, including embedded newlines.
    start = offset = 0

    def track(position: int) -> None:
        nonlocal offset
        offset = position
        if offset - start > MAX_LINE_BYTES:
            raise ValueError(f"CSV row exceeds {MAX_LINE_BYTES} bytes")
        advance(position)

    lines = _lines(source, track, csv_mode=True)
    for first in lines:
        if first.strip():
            break
        start = offset
    else:
        return

    # Ignore separators inside quoted header names when choosing the dialect.
    sample = re.sub(r'"[^"]*"', "", first[:8192])
    sep = max(_DELIMITERS, key=sample.count)
    reader = csv.reader(chain((first,), lines), delimiter=sep, strict=True)
    try:
        header = next(reader)
        start = offset
        for values in reader:
            if values:
                if max(len(values), len(header)) > 16384:
                    raise ValueError(f"Too many CSV columns near line {reader.line_num}")
                yield start, offset - start, header, values
            start = offset
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV near line {reader.line_num}: {exc}") from exc


def _csv(source: BinaryIO, advance: Callable[[int], None], position: SourcePosition | None) -> Iterator[dict]:
    names = []
    used = set()
    serial = {}
    clock = date = None
    for start, size, header, values in _csv_rows(source, advance):
        if position:
            position.offset, position.size = start, size
        columns = max(len(values), len(header))
        while len(names) < columns:
            i = len(names)
            key = header[i].strip() if i < len(header) else ""
            base = key or f"column_{i + 1}"
            key = base
            while key in used:
                serial[base] = serial.get(base, 1) + 1
                key = f"{base}_{serial[base]}"
            used.add(key)
            names.append(key)
            label = re.sub(r"[\s_\[\]()-]", "", key.lower().replace("µ", "u"))
            match = _CLOCK.fullmatch(label)
            if match and (clock is None or key == "timestamp"):
                clock = (key, match[2])
            elif label == "date":
                date = key
        row = dict(zip(names, values))
        stamp = None
        if clock:
            value = row.get(clock[0], "").strip()
            if date and _CLOCK_ONLY.fullmatch(value):
                day = row.get(date, "").strip().replace("/", "-")
                if re.fullmatch(r"\d{4}-\d\d-\d\d", day):
                    value = day + "T" + value
            stamp = _seconds(value, clock[1])
        if "timestamp" in row and stamp is None:
            row.setdefault("source_timestamp", row["timestamp"])
        row["timestamp"] = stamp
        yield row


def _string(data: bytes, multiline: bool = False) -> str:
    text = data.rstrip(b"\0").decode("utf-8", "replace").replace("\0", "\\0")
    return text if multiline else text.replace("\r", "\\r").replace("\n", "\\n")


def _arguments(payload: bytes, count: int, endian: str, multiline: bool) -> Iterator[str]:
    pos = 0
    prefix = "<" if endian == "little" else ">"

    def take(n: int) -> bytes:
        nonlocal pos
        if pos + n > len(payload):
            raise ValueError("truncated_argument")
        pos += n
        return payload[pos - n:pos]

    def number(n=2) -> int:
        return int.from_bytes(take(n), endian)

    for _ in range(count):
        info = number(4)
        named = info & 0x800
        name = unit = ""
        if info & 0x2600:  # STRING, RAWD, TRAI
            length = number()
            if named:
                name = _string(take(number()))
            raw = take(length)
            value = raw.hex() if info & 0x400 else _string(raw, multiline)
        elif info & 0xF0:
            code = info & 15
            if not 1 <= code <= 5:
                raise ValueError("invalid_scalar_size")
            width = 1 << (code - 1)
            elements = 1
            if info & 0x100:
                dimensions = number()
                if not 1 <= dimensions <= 32:
                    raise ValueError("invalid_array_dimensions")
                elements = math.prod(number() for _ in range(dimensions))
            if named:
                name_len = number()
                unit_len = 0 if info & 0x10 else number()
                name = _string(take(name_len))
                unit = _string(take(unit_len))
            if info & 0x1000:
                quantization = struct.unpack(prefix + "f", take(4))[0]
                offset = int.from_bytes(take(max(4, width)), endian, signed=True)
            if elements * width > len(payload) - pos:
                raise ValueError("truncated_scalar")
            values = []
            for _ in range(elements):
                raw = take(width)
                if info & 0x80:
                    if width not in (2, 4, 8):
                        raise ValueError("unsupported_float_size")
                    scalar = struct.unpack(prefix + {2: "e", 4: "f", 8: "d"}[width], raw)[0]
                else:
                    scalar = int.from_bytes(raw, endian, signed=bool(info & 0x20))
                    if info & 0x1000:
                        scalar = scalar * quantization + offset
                values.append(str(scalar))
            value = "[" + ", ".join(values) + "]" if info & 0x100 else values[0]
        else:
            raise ValueError(f"unsupported_type_0x{info:x}")
        if name:
            value = f"{name}={value}"
        if unit:
            value += f" ({unit})"
        yield value


_DLT_TYPES = {
    0: ("log", ("off", "fatal", "error", "warn", "info", "debug", "verbose")),
    1: ("app_trace", ("", "variable", "func_in", "func_out", "state", "vfb")),
    2: ("nw_trace", ("", "ipc", "can", "flexray", "most", "ethernet", "someip")),
    3: ("control", ("", "request", "response", "time")),
}


def _dlt_record(frame: bytes, viewer_zone: tzinfo | None = None) -> str:
    seconds, micros, storage_ecu = struct.unpack_from("<Ii4s", frame, 4)
    stamp = datetime.fromtimestamp(seconds + micros / 1e6, timezone.utc)
    parts = [stamp.isoformat(timespec="microseconds").replace("+00:00", "Z"), "[DLT]"]
    htyp, counter = frame[16:18]
    endian = "big" if htyp & 2 else "little"
    pos = 20
    fields = {"ecu": _string(storage_ecu).strip(), "message_counter": counter}
    if htyp & 4:
        fields["ecu_id"] = _string(frame[pos:pos + 4]).strip()
        pos += 4
    if htyp & 8:
        fields["session_id"] = int.from_bytes(frame[pos:pos + 4], "big")
        pos += 4
    if htyp & 16:
        ticks = int.from_bytes(frame[pos:pos + 4], "big")
        fields.update(message_timestamp_ticks=ticks, message_timestamp_seconds=ticks / 10000)
        pos += 4
    verbose = False
    if htyp & 1:
        info, count, app, context = struct.unpack_from("!BB4s4s", frame, pos)
        pos += 10
        verbose = bool(info & 1)
        app, context = _string(app).strip(), _string(context).strip()
        parts.extend(f"[{label}]" for label in (app, context) if label)
        fields.update(application_id=app, context_id=context, message_type=(info >> 1) & 7,
                      message_subtype=info >> 4, verbose=int(verbose), argument_count=count)
    payload = frame[pos:]
    body_start = len(parts)
    if verbose:
        try:
            for arg in _arguments(payload, count, endian, viewer_zone is not None):
                if parts[-1].rstrip().endswith(("=", ":")):
                    parts[-1] += arg
                else:
                    parts.append(arg)
        except ValueError as exc:
            fields["decode_error"] = str(exc)
    else:
        if len(payload) >= 4:
            fields["message_id"] = int.from_bytes(payload[:4], endian)
        # Some loggers store plain text instead of a binary message ID.
        prefix = 4 if len(payload) >= 4 and any(not 32 <= b < 127 for b in payload[:4]) else 0
        text = _string(payload[prefix:])
        if text and text.isprintable():
            parts.append(text)
    if viewer_zone is not None:
        header = [stamp.astimezone(viewer_zone).strftime("%Y/%m/%d %H:%M:%S.%f")]
        if htyp & 16:
            header.append(f"{ticks / 10000:.4f}")
        header.extend((str(counter), fields.get("ecu_id") or fields["ecu"]))
        if htyp & 1:
            header.extend((app, context))
        if htyp & 8:
            header.append(str(fields["session_id"]))
        if htyp & 1:
            kind, subtypes = _DLT_TYPES.get(fields["message_type"], (str(fields["message_type"]), ()))
            index = fields["message_subtype"]
            subtype = subtypes[index] if index < len(subtypes) else ""
            header.extend((kind, subtype or str(index), "verbose" if verbose else "non-verbose", str(count)))
        body = " ".join(parts[body_start:])
        if "decode_error" in fields or (not body and not verbose):
            body = payload.hex(" ")
        return " ".join(header) + ("\n\n" + body if body else "")

    parts.extend(f"{key}={value}" for key, value in fields.items())
    parts.append(f"payload_hex={payload.hex()}")
    return " ".join(parts)


def _dlt_frames(source: BinaryIO, advance: Callable[[int], None]) -> Iterator[tuple[int, bytes]]:
    buffer = bytearray()
    decoded = False
    while True:
        chunk = source.read(64 * 1024)
        buffer.extend(chunk)
        base = source.tell() - len(buffer)
        pos = 0
        while (start := buffer.find(_DLT, pos)) >= 0:
            pos = start
            if len(buffer) - start < 20:
                break
            htyp, _, length = struct.unpack_from("!BBH", buffer, start + 16)
            minimum = 4 + (htyp & 28).bit_count() * 4 + (10 if htyp & 1 else 0)
            end = start + 16 + length
            if length < minimum or (not chunk and end > len(buffer)):
                pos += 4
                continue
            if end > len(buffer):
                break
            yield base + start, bytes(buffer[start:end])
            pos = end
            decoded = True
        else:
            pos = max(pos, len(buffer) - 3)  # storage magic may cross the read boundary
        if not chunk:
            break
        del buffer[:pos]
        advance(source.tell() - len(buffer))
    if not decoded and source.tell():
        raise ValueError("No complete DLT v1 storage records found")


@dataclass
class _DltClock:
    last: int | None = None
    offset: int = 0
    boot: int = 1
    high: int = 0

    def update(self, ticks: int) -> float:
        if self.last is not None and ticks < self.last:
            if self.last >= 0xf0000000 and ticks < 0x10000000:
                self.offset += 1 << 32  # WTMS wraps every 4.97 days.
            elif self.last - ticks >= 10000 and ticks * 2 < self.last:
                # Ignore small delivery inversions. Append a new boot after the
                # previous high-water mark without estimating powered-off time.
                self.boot += 1
                self.offset = self.high + 1
        self.last = ticks
        self.high = max(self.high, self.offset + ticks)
        return (self.offset + ticks) / 10000


def _ordered_dlt(source: BinaryIO, advance: Callable[[int], None], position: SourcePosition | None) -> Iterator[str]:
    # Sort compact source spans on disk, not decoded payloads. Keep physical
    # line numbers for clipboard recovery and as a deterministic final key.
    clocks: dict[str, _DltClock] = {}

    def spans():
        for line, start, frame in _dlt_index_frames(source, advance):
            seconds, micros = struct.unpack_from('<Ii', frame, 4)
            flags = frame[16]
            ecu = _string(frame[20:24] if flags & 4 else frame[12:16]).strip()
            ticks = None
            if flags & 16:
                ticks, = struct.unpack_from('!I', frame, 20 + (flags & 12).bit_count() * 4)
                if ecu not in clocks:
                    clocks[ecu] = _DltClock()
            yield seconds * 1000000 + micros, ticks, line, start, len(frame), ecu

    with closing(sqlite3.connect('')) as index:
        index.execute('PRAGMA temp_store=FILE')
        index.execute('CREATE TABLE spans (utc INTEGER, ticks INTEGER, line INTEGER PRIMARY KEY, start, size, ecu)')
        index.executemany('INSERT INTO spans VALUES (?,?,?,?,?,?)', spans())
        end = source.tell()
        for utc, ticks, line, start, size, ecu in index.execute(
                'SELECT * FROM spans ORDER BY utc, ticks NULLS LAST, line'):
            if source.tell() != start:
                source.seek(start)
            if position:
                position.line_no, position.offset, position.size = line, start, size
                clock = clocks.get(ecu)
                client = utc / 1e6
                axis = client if not clock else clock.update(ticks) if ticks is not None else None
                position.dlt_clock = json.dumps([client, ticks, axis, clock.boot if clock else None, ecu])
            yield _dlt_record(source.read(size))
        source.seek(end)


def _dlt_pair_key(frame: bytes):
    flags = frame[16]
    if not flags & 1:
        return None, None
    ids_end = 20 + (flags & 12).bit_count() * 4
    ext = ids_end + (4 if flags & 16 else 0)
    info = frame[ext]
    if info & 0xfe not in (0x40, 0x50):  # Only log INFO and DEBUG, verbose or non-verbose.
        return None, None
    # Match the exact storage clock, ECU, encoding, session, argument count, APID, CTID and payload.
    # Separate log calls can have different message counters and ECU ticks.
    return info >> 4, (frame[4:16], flags & ~16, frame[20:ids_end], info & 1, memoryview(frame)[ext + 1:])


def _dlt_index_frames(source: BinaryIO, advance: Callable[[int], None]) -> Iterator[tuple[int, int, bytes]]:
    """Keep INFO for each pair in source order, even when DEBUG arrives first."""
    pending = deque()
    unmatched = defaultdict(deque)

    def release(before: int):
        while pending and pending[0][1] < before:
            line, start, frame, level, key = pending.popleft()
            if key is not None:
                candidates = unmatched.get(key)
                if candidates and candidates[0][0] == line:
                    candidates.popleft()
                    if not candidates:
                        del unmatched[key]
                elif level == 5:  # A matching INFO already consumed this DEBUG.
                    continue
            yield line, start, frame

    for line, (start, frame) in enumerate(_dlt_frames(source, advance), 1):
        # Bound lookahead even for captures with a stalled clock or interleaved ECUs.
        yield from release(start - _DLT_PAIR_WINDOW)
        level, key = _dlt_pair_key(frame)
        if key is not None:
            candidates = unmatched[key]
            if candidates and candidates[0][1] != level:
                candidates.popleft()
                if not candidates:
                    del unmatched[key]
            else:
                candidates.append((line, level))
        pending.append((line, start, frame, level, key))
    yield from release(source.tell())


def source_spans(source: BinaryIO, fmt: str) -> Iterator[tuple[int, int]]:
    """Locate records in older indexes without reconstructing the searchable representation."""
    if fmt == "DLT":
        for start, frame in _dlt_frames(source, lambda _: None):
            yield start, len(frame)
    else:
        for start, size, _, _ in _csv_rows(source, lambda _: None):
            yield start, size


def source_text(data: bytes, fmt: str, zone: tzinfo) -> str:
    if fmt == "DLT":
        return _dlt_record(data, zone)
    return data.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8", "replace")

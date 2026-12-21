"""Combine a receiver's NMEA sentences into positioning epochs in stream order."""

import math
import re
from collections import OrderedDict
from datetime import date
from functools import reduce
from operator import xor
from typing import BinaryIO, Callable, Iterator

from .config import MAX_LINE_BYTES
from .gnss import NMEA_TALKER_SYSTEM_IDS, Message, samples

_HEADER = re.compile(rb"\$[A-Z]{2}(DTM|GBS|GGA|GNS|GLL|RMC|GST|ZDA|GSA|GSV|VTG),")
_UNTIMED = ('DTM', 'GSA', 'GSV', 'VTG')
_CLOCK = re.compile(r"\d{6}(?:\.\d{1,9})?")
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
_MODES = frozenset("ADEFMNPRS")
_SYSTEM = NMEA_TALKER_SYSTEM_IDS
# GSV: three header fields (total, index, satellites in view), then up to four
# four-field satellite groups, optionally followed by one Signal ID field.
_GSV_HEADER_FIELDS = 3
_GSV_SATELLITE_FIELDS = 4
_GSV_MAX_SATELLITES = 4
# Keep the historical comma-split bound (a sentence yields at most 22 tokens);
# GSV parsing only ever consumes the first 21 fields.
_MAX_FIELD_SPLITS = 21
_KNOT = 1852 / 3600
_DAY = 86400
_UNIX = date(1970, 1, 1)


def _seconds(text: str) -> float | None:
    if _CLOCK.fullmatch(text):
        hour, minute, second = int(text[:2]), int(text[2:4]), float(text[4:])
        if hour < 24 and minute < 60 and second < 60:
            return hour * 3600 + minute * 60 + second
    return None


def _midnight(kind: str, f: list[str]) -> int | None:
    try:
        if kind == "RMC" and len(f[9]) == 6 and f[9].isdigit():
            year = int(f[9][4:])
            day = date(year + (1900 if year >= 80 else 2000), int(f[9][2:4]), int(f[9][:2]))
        elif kind == "ZDA" and len(f[4]) == 4 and f[4].isdigit() and all(s.isdigit() and len(s) <= 2 for s in f[2:4]):
            day = date(int(f[4]), int(f[3]), int(f[2]))
        else:
            return None
    except ValueError:
        return None
    return (day - _UNIX).days * _DAY


def _integer(text: str) -> int | None:
    return int(text) if len(text) <= 3 and text.isdigit() else None


def _number(text: str, low=0, high=math.inf) -> float | None:
    # Decimal fields only. Bound their size before conversion and derived sums.
    if len(text) <= 32 and _NUMBER.fullmatch(text):
        value = float(text)
        if low <= value <= high:
            return value
    return None


def _put(row: dict, key: str, value) -> None:
    if value is not None:
        row[key] = value


def _coordinate(text: str, hemisphere: str, directions: tuple[str, str], width: int) -> float | None:
    if hemisphere not in directions or len(text.partition(".")[0]) != width or not text[0].isdigit():
        return None
    raw = _number(text)
    if raw is not None:
        degrees, minutes = divmod(raw, 100)
        value = degrees + minutes / 60
        if minutes < 60 and value <= (90 if width == 4 else 180):
            return -value if hemisphere == directions[1] else value
    return None


def _offset(text: str, direction: str, negative: str) -> float | None:
    value = _number(text, -math.inf)
    return -value if value is not None and direction.upper() == negative else value


def _message(kind: str, f: list[str], utc: float | None, field_count: int) -> Message:
    """Retain sentence-specific fields and repeating observations outside the fix summary."""
    data = _Epoch()
    data.add(kind, f)
    row = data.finish()
    row['talker'] = f[0][:2]
    _put(row, 'utc_day_s', utc)
    blocks = []
    if kind == 'GSV':
        for key, text in zip(('num_msgs', 'msg_num', 'sats_in_view'), f[1:1 + _GSV_HEADER_FIELDS]):
            _put(row, key, _integer(text))
        count, extra = divmod(field_count - _GSV_HEADER_FIELDS, _GSV_SATELLITE_FIELDS)
        first = 1 + _GSV_HEADER_FIELDS
        if extra == 1 and count <= _GSV_MAX_SATELLITES:
            signal = f[first + count * _GSV_SATELLITE_FIELDS]
            # NMEA 4.11 also permits hexadecimal signal IDs, e.g. Galileo E5.
            _put(row, 'signal_id', int(signal, 16) if re.fullmatch('[A-Fa-f]', signal) else _integer(signal))
        for i in range(first, first + _GSV_SATELLITE_FIELDS * min(count, _GSV_MAX_SATELLITES),
                       _GSV_SATELLITE_FIELDS):
            sv = _integer(f[i])
            if sv is not None:
                block = {'sv_id': sv}
                _put(block, 'elevation_deg', _number(f[i+1], -90, 90))
                _put(block, 'azimuth_deg', _number(f[i+2], high=360))
                _put(block, 'snr_dbhz', _number(f[i+3]))
                blocks.append(block)
        row['sat_count'] = len(blocks)
    elif kind == 'GSA':
        row['op_mode'] = f[1]
        _put(row, 'system_id', _integer(f[18]))
        blocks = [{'sv_id': sv} for sv in map(_integer, f[3:15]) if sv]
    elif kind == 'ZDA':
        for key, val in zip(('day', 'month', 'year', 'tz_hour', 'tz_min'), f[2:7]):
            if len(val) <= 5 and re.fullmatch(r'[+-]?\d+', val):
                row[key] = int(val)
    elif kind == 'RMC':
        if len(f[9]) == 6 and f[9].isdigit():
            row['date_ddmmyy'] = f[9]
        _put(row, 'mag_variation_deg', _offset(f[10], f[11], 'W'))
        _put(row, 'speed_knots', _number(f[7]))
    elif kind == 'VTG':
        _put(row, 'course_mag_deg', _number(f[3], high=360))
        _put(row, 'speed_knots', _number(f[5]))
        _put(row, 'speed_kmh', _number(f[7]))
    mode_index = {'GLL': 7, 'RMC': 12, 'VTG': 9}.get(kind)
    if mode_index and len(f[mode_index]) == 1:
        row['mode'] = f[mode_index]
    return Message(kind, row, blocks=blocks or None)


class _Epoch:
    def __init__(self):
        self.row = {}
        self.visible = {}
        self.used = set()
        self.date_source = None
        self.untimed = None

    def add(self, kind: str, f: list[str]) -> None:
        row = self.row
        talker = f[0][:2]
        if kind == 'DTM':
            for key, index in (('datum_code', 1), ('datum_sub', 2), ('ref_datum', 8)):
                if 0 < len(f[index]) <= 16:
                    row[key] = f[index]
            _put(row, 'lat_offset_min', _offset(f[3], f[4], 'S'))
            _put(row, 'lon_offset_min', _offset(f[5], f[6], 'W'))
            _put(row, 'alt_offset_m', _number(f[7], -math.inf))
        elif kind == 'GBS':
            for key, index in (('err_lat_m', 2), ('err_lon_m', 3), ('err_alt_m', 4),
                               ('probability', 6), ('bias_m', 7), ('std_dev_m', 8)):
                _put(row, key, _number(f[index], -math.inf))
            _put(row, 'failed_sv_id', _integer(f[5]))
        elif kind == "GSV":
            # Each fragment repeats the constellation total, sometimes once per signal.
            total, part, count = map(_integer, f[1:4])
            if total and part and part <= total and count is not None:
                system = _SYSTEM.get(talker, talker)
                self.visible[system] = max(count, self.visible.get(system, 0))
        elif kind == "GSA":
            dimension = _integer(f[2])
            if dimension in (1, 2, 3):
                row["fix_type"] = max(dimension, row.get("fix_type", 0))
                if dimension > 1:
                    system = _integer(f[18]) if len(f[18]) == 1 else None
                    system = system or _SYSTEM.get(talker, talker)
                    self.used.update((system, sv) for sv in map(_integer, f[3:15]) if sv)
            for key, field in zip(("pdop", "hdop", "vdop"), f[15:18]):
                _put(row, key, _number(field))
        elif kind == "GST":
            for key, field in zip(("range_rms_m", "semi_major_sigma_m", "semi_minor_sigma_m",
                                   "semi_major_orientation_deg", "lat_sigma_m", "lon_sigma_m", "v_acc_m"), f[2:9]):
                _put(row, key, _number(field))
        elif kind == "VTG" and (not f[9] or f[9] in _MODES and f[9] != "N"):
            if f[2] == "T" and "heading_deg" not in row:
                _put(row, "heading_deg", _number(f[1], high=360))
            if "speed_mps" not in row:
                if f[8] == "K" and (speed := _number(f[7])) is not None:
                    row["speed_mps"] = speed / 3.6
                elif f[6] == "N" and (speed := _number(f[5])) is not None:
                    row["speed_mps"] = speed * _KNOT
        elif kind in ("GGA", "GNS", "RMC", "GLL"):
            self._position(kind, f)

    def _position(self, kind: str, f: list[str]) -> None:
        row = self.row
        if kind in ("GGA", "GNS"):
            pos = 2
            _put(row, "satellites_used", _integer(f[7]))
            age = 13 if kind == 'GGA' else 11
            _put(row, 'dgps_age_s', _number(f[age]))
            station = f[age + 1]
            if len(station) <= 4 and station.isdigit():
                row['dgps_station_id'] = int(station)
            if "hdop" not in row:
                _put(row, "hdop", _number(f[8]))
            if kind == "GGA":
                quality = _integer(f[6])
                if quality is None or quality > 8:
                    return
                row["fix_quality"] = quality
                valid = quality != 0
            else:
                if not 1 <= len(f[6]) <= 8 or not _MODES.issuperset(f[6]):
                    return
                row["gns_mode"] = f[6]
                valid = bool(f[6].strip("N"))
        else:
            if kind == "RMC":
                pos, status, mode = 3, f[2], f[12]
            else:
                pos, status, mode = 1, f[6], f[7]
            if status not in ("A", "V") or mode and mode not in _MODES:
                return
            row[kind.lower() + "_status"] = status
            valid = status == "A" and mode != "N"

        # Void sentences can contain the receiver's last known position. Never
        # take a coordinate or speed from them, even if a different fix is good.
        if not valid:
            row.setdefault("fix_valid", 0)
            return
        row["fix_valid"] = 1
        if kind in ("GGA", "GNS") or "lat" not in row:
            lat = _coordinate(f[pos], f[pos + 1], ("N", "S"), 4)
            lon = _coordinate(f[pos + 2], f[pos + 3], ("E", "W"), 5)
            if lat is not None and lon is not None:
                row.update(lat=lat, lon=lon)
        if kind == "RMC":
            if (speed := _number(f[7])) is not None:
                row["speed_mps"] = speed * _KNOT
            _put(row, "heading_deg", _number(f[8], high=360))
        elif kind == "GGA":
            if f[10] in ("", "M"):
                _put(row, "altitude_m", _number(f[9], -math.inf))
            if f[12] in ("", "M"):
                _put(row, "geoid_separation_m", _number(f[11], -math.inf))
        elif kind == "GNS":
            _put(row, "altitude_m", _number(f[9], -math.inf))
            _put(row, "geoid_separation_m", _number(f[10], -math.inf))

    def finish(self) -> dict:
        row = self.row
        if "fix_type" in row:
            row.setdefault("fix_valid", int(row["fix_type"] > 1))
        if row.get("fix_valid") == 0:
            row.pop("speed_mps", None)
            row.pop("heading_deg", None)
        if self.used:
            row.setdefault("satellites_used", len(self.used))
        if self.visible:
            row["satellites_visible"] = self.visible["GN"] if "GN" in self.visible else sum(self.visible.values())
        if "altitude_m" in row and "geoid_separation_m" in row:
            row["height_ellipsoid_m"] = row["altitude_m"] + row["geoid_separation_m"]
        if "lat_sigma_m" in row and "lon_sigma_m" in row:
            row["h_acc_m"] = math.hypot(row["lat_sigma_m"], row["lon_sigma_m"])
        return row


def _sentences(source: BinaryIO, advance: Callable[[int], None]):
    offset = 0
    while raw := source.readline(MAX_LINE_BYTES + 1):
        if len(raw) > MAX_LINE_BYTES:
            raise ValueError(f"Line at byte {offset} exceeds {MAX_LINE_BYTES} bytes")
        offset += len(raw)
        advance(offset)
        line = raw.strip().removeprefix(b"\xef\xbb\xbf")
        header = _HEADER.match(line)
        if not header:
            continue
        kind = header[1].decode("ascii")
        body, star, checksum = line[1:].partition(b"*")
        if (star and (not re.fullmatch(rb"[0-9a-fA-F]{2}", checksum) or reduce(xor, body) != int(checksum, 16))
                or not body.isascii() or b"$" in body):
            if kind not in _UNTIMED:
                yield None
            continue
        fields = body.decode('ascii').split(',', _MAX_FIELD_SPLITS)
        count = len(fields) - 1
        # GSV can carry four satellite groups and a trailing signal ID.
        fields.extend([''] * (_MAX_FIELD_SPLITS - len(fields)))
        utc = None if kind in _UNTIMED else _seconds(fields[5 if kind == 'GLL' else 1])
        yield kind, fields, utc, count


def iter_messages(source: BinaryIO, advance: Callable[[int], None]) -> Iterator[Message]:
    for sentence in _sentences(source, advance):
        if sentence:
            yield _message(*sentence)


def _groups(source: BinaryIO, advance: Callable[[int], None], observe):
    # Delay a few epochs so a late GST or GGA can still join its own UTC.
    pending: OrderedDict[float, tuple[int | None, _Epoch]] = OrderedDict()
    epoch = _Epoch()
    # Attach leading untimed sentences to the first fix, subsequent ones to
    # the current UTC. A damaged timed sentence breaks that association.
    adjacent = True
    for sentence in _sentences(source, advance):
        if not sentence or (sentence[0] not in _UNTIMED and sentence[2] is None):
            if sentence and observe:
                observe(_message(*sentence))
            if not pending:
                epoch = _Epoch()
            adjacent = False
            continue
        kind, fields, utc, _ = sentence
        if utc is not None:
            adjacent = True
            date_value = anchor = _midnight(kind, fields)
            if utc in pending:
                day, epoch = pending[utc]
                if day is not None and anchor is not None and day != anchor and epoch.date_source == kind:
                    # The time of day repeats, but the receiver supplied a new date.
                    while pending:
                        clock, (date_at_clock, old) = pending.popitem(last=False)
                        yield clock, date_at_clock, old
                    epoch = _Epoch()
                elif anchor is None or epoch.date_source == 'RMC':
                    anchor = day
            elif pending:
                epoch = _Epoch()
            # RMC is the positioning clock. ZDA supplies a date only when RMC has none.
            if date_value is not None and (epoch.date_source is None or kind == 'RMC'):
                epoch.date_source = kind
            pending[utc] = (anchor, epoch)
            if len(pending) > 4:
                clock, (date_at_clock, old) = pending.popitem(last=False)
                yield clock, date_at_clock, old
        if observe:
            observe(_message(*sentence))
        if adjacent:
            if utc is None and observe:
                if epoch.untimed is None:
                    epoch.untimed = set()
                epoch.untimed.add(kind)
            epoch.add(kind, fields)
    for clock, (day, old) in pending.items():
        yield clock, day, old


def _timeline(source, advance, observe):
    """Use a late RMC/ZDA date for the initial fixes, never switch clocks after emission."""
    pending = []
    absolute = previous = None
    midnight = 0
    for utc, anchor, epoch in _groups(source, advance, observe):
        if previous is not None and previous - utc > _DAY / 2:
            midnight += _DAY
        previous = utc
        if anchor is not None and absolute is not False:
            absolute = True
            for earlier, stamp in pending:
                yield earlier, stamp + (anchor - midnight)
            pending.clear()
            midnight = anchor
        stamp = midnight + utc
        if absolute is None:
            pending.append((epoch, stamp))
            if len(pending) == 64:
                absolute = False
                yield from pending
                pending.clear()
        else:
            yield epoch, stamp
    yield from pending


def iter_epochs(source: BinaryIO, advance: Callable[[int], None],
                observe: Callable[[Message], None] | None = None,
                timed: set[str] | None = None) -> Iterator[dict]:
    for epoch, stamp in _timeline(source, advance, observe):
        if timed is not None and epoch.untimed:
            timed.update(epoch.untimed)
        row = epoch.finish()
        if not row:  # ZDA supplies a date, not a standalone position.
            continue
        row['timestamp'] = stamp
        yield row


def iter_sentences(source: BinaryIO, advance: Callable[[int], None],
                   epochs: Iterator[float]) -> Iterator[tuple[tuple, float | None]]:
    """Yield every valid sentence with the epoch clock resolved by the indexed calendar.

    The association rules are shared by message sampling and by the satellite
    sky view, which combines several sentence types (GSV + GSA) per epoch.
    """
    upcoming = next(epochs, None)
    current = None
    day_offset = None
    last_utc = None
    leading = True
    recent = OrderedDict()
    for sentence in _sentences(source, advance):
        if not sentence:
            current = None
            leading = False
            continue
        kind, fields, utc, _ = sentence
        if leading:
            # A damaged timed sentence breaks the association even before the first good fix.
            if kind in _UNTIMED:
                current = upcoming
            else:
                leading = False
        if utc is not None:
            date_value = _midnight(kind, fields)
            known = recent.get(utc)
            if known and date_value is not None and kind == known[1] and date_value != known[2]:
                # The same clock reading can belong to a later day.
                recent.clear()
                known = None
            if known:
                current = known[0]
            elif upcoming is not None and abs((upcoming - utc + _DAY / 2) % _DAY - _DAY / 2) < 1e-6:
                # Preserve the exact float stored for the epoch, including fractional UTC.
                current = upcoming
                day_offset = round((upcoming - utc) / _DAY) * _DAY
                upcoming = next(epochs, None)
            elif date_value is not None:
                # A ZDA-only group can supply a date without creating a position row.
                day_offset = date_value
                current = date_value + utc
            elif day_offset is not None:
                if last_utc is not None and last_utc - utc > _DAY / 2:
                    day_offset += _DAY
                current = day_offset + utc
            else:
                current = None
            last_utc = utc
            if not known or date_value is not None and (kind == 'RMC' or known[1] is None):
                recent[utc] = current, kind if date_value is not None else None, date_value
                if len(recent) > 4:
                    recent.popitem(last=False)
        elif kind not in _UNTIMED:
            current = None
        yield sentence, current


def iter_samples(source: BinaryIO, advance: Callable[[int], None], name: str,
                 epochs: Iterator[float]) -> Iterator[dict]:
    """Use the indexed RMC/ZDA calendar, even for leading or delayed observations."""
    for sentence, current in iter_sentences(source, advance, epochs):
        if name == sentence[0]:
            yield from samples(_message(*sentence), current)

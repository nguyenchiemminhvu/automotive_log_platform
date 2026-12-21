import struct
from collections import OrderedDict
from datetime import datetime, timezone
from typing import BinaryIO, Callable, Iterator

from . import ubx_control, ubx_esf, ubx_mga, ubx_mon, ubx_nav, ubx_rxm
from .gnss import Message, samples

_SYNC = b"\xb5\x62"
WEEK_MS = 604_800_000
_HALF_WEEK = WEEK_MS // 2
_GPS_EPOCH = 315964800  # 1980-01-06 00:00 UTC, in Unix seconds.
_POSITION_WINDOW = 4
_EARLY_LIMIT = 1024
_POSITION = ('NAV-PVT', 'NAV2-PVT', 'NAV-HPPOSLLH', 'NAV-POSLLH')
_AUXILIARY = ('NAV-STATUS', 'NAV-VELNED', 'NAV-DOP', 'NAV2-DOP', 'NAV-SAT', 'NAV-ATT',
              'NAV-ODO', 'NAV-CLOCK', 'NAV-COV', 'NAV-EELL', 'NAV2-EELL', 'NAV-TIMEUTC',
              'NAV-TIMEGPS', 'NAV2-TIMEGPS', 'ESF-INS', 'ESF-ALG', 'ESF-STATUS')
_DECODERS = {0x01: ubx_nav, 0x29: ubx_nav, 0x10: ubx_esf, 0x0a: ubx_mon, 0x13: ubx_mga,
             0x02: ubx_rxm, 0x27: ubx_rxm, 0x0d: ubx_rxm, 0x04: ubx_control, 0x05: ubx_control,
             0x06: ubx_control, 0x09: ubx_control}
_DOPS = ("gdop", "pdop", "tdop", "vdop", "hdop", "ndop", "edop")
_ATTITUDE = ("roll_deg", "pitch_deg", "yaw_deg", "roll_acc_deg", "pitch_acc_deg", "yaw_acc_deg")


def _fix(fix_type, flags):
    return {"fix_type": fix_type, "fix_valid": int(1 <= fix_type <= 4 and flags & 1),
            "gnss_fix_ok": flags & 1, "differential_solution": (flags >> 1) & 1}


def _position(data, offset):
    lon, lat, height, msl, h_acc, v_acc = struct.unpack_from("<4i2I", data, offset)
    row = {"h_acc_m": h_acc / 1000, "v_acc_m": v_acc / 1000}
    if abs(lat) <= 900_000_000 and abs(lon) <= 1_800_000_000:
        row.update(lat=lat / 1e7, lon=lon / 1e7, height_ellipsoid_m=height / 1000, altitude_m=msl / 1000)
    return row


def _calendar(row):
    second, nano = row['second'], row['utc_fraction_ns']
    if second > 60 or abs(nano) > 1_000_000_000:
        return
    try:
        utc = datetime(row['year'], row['month'], row['day'], row['hour'], row['minute'], tzinfo=timezone.utc)
    except ValueError:
        return  # A bad calendar must not discard an otherwise useful iTOW epoch.
    row['utc_s'] = utc.timestamp() + second + nano / 1e9


def _pvt(data):
    year, month, day, hour, minute, second, valid, t_acc, nano = struct.unpack_from("<H6BIi", data, 4)
    fix, flags, flags2, used = struct.unpack_from("<4B", data, 20)
    n, e, d, speed, course, s_acc, head_acc, pdop = struct.unpack_from("<5i2IH", data, 48)
    row = _fix(fix, flags)
    row.update(_position(data, 24))
    row.update(year=year, month=month, day=day, hour=hour, minute=minute, second=second,
               valid=valid, flags=flags, flags2=flags2, power_save_state=(flags >> 2) & 7,
               date_valid=valid & 1, time_valid=(valid >> 1) & 1, time_fully_resolved=(valid >> 2) & 1,
               time_acc_ns=t_acc, satellites_used=used, pdop=pdop / 100,
               vel_n_mps=n / 1000, vel_e_mps=e / 1000, vel_d_mps=d / 1000, speed_mps=speed / 1000,
               heading_deg=course / 1e5, speed_acc_mps=s_acc / 1000, heading_acc_deg=head_acc / 1e5)
    if valid & 2:
        row["utc_fraction_ns"] = nano
    if valid & 3 == 3:
        _calendar(row)
    if len(data) == 92:
        row.update(flags3=data[78], llh_invalid=data[78] & 1, carrier_solution=flags >> 6,
                   heading_vehicle_valid=(flags >> 5) & 1, magnetic_declination_valid=(valid >> 3) & 1)
        if flags2 & 0x20:
            row.update(date_confirmed=(flags2 >> 6) & 1, time_confirmed=flags2 >> 7)
        heading, mag_dec, mag_acc = struct.unpack_from("<ihH", data, 84)
        if flags & 0x20:
            row["heading_vehicle_deg"] = heading / 1e5
        if valid & 8:
            row.update(magnetic_declination_deg=mag_dec / 100, magnetic_declination_acc_deg=mag_acc / 100)
    _remove_invalid(row)
    return row


def decode(kind: int, data: memoryview) -> Message | None:
    size = len(data)
    if kind in (0x0107, 0x2907) and size in (84, 92):
        name = 'NAV-PVT' if kind == 0x0107 else 'NAV2-PVT'
        row = _pvt(data)
    elif kind in (0x0104, 0x2904) and size == 18:
        name = 'NAV-DOP' if kind == 0x0104 else 'NAV2-DOP'
        row = {key: value / 100 for key, value in zip(_DOPS, struct.unpack_from('<7H', data, 4))}
    elif kind == 0x0105 and size == 32:
        name = 'NAV-ATT'
        row = {key: value / 1e5 for key, value in zip(_ATTITUDE, struct.unpack_from('<3i3I', data, 8))}
        row['version'] = data[4]
    elif kind == 0x0102 and size == 28:
        name = 'NAV-POSLLH'
        row = _position(data, 4)
    elif kind == 0x0103 and size == 16:
        name = 'NAV-STATUS'
        row = _fix(data[4], data[5])
        ttff, uptime = struct.unpack_from('<II', data, 8)
        row.update(flags=data[5], fix_stat=data[6], flags2=data[7], ttff_ms=ttff, uptime_ms=uptime,
                   map_matching=data[6] >> 6, spoof_detection=(data[7] >> 3) & 3)
    elif kind == 0x0112 and size == 36:
        name = 'NAV-VELNED'
        n, e, d, speed_3d, speed, heading, s_acc, c_acc = struct.unpack_from('<3i2Ii2I', data, 4)
        row = {'vel_n_mps': n / 100, 'vel_e_mps': e / 100, 'vel_d_mps': d / 100,
               'speed_3d_mps': speed_3d / 100, 'speed_mps': speed / 100, 'heading_deg': heading / 1e5,
               'speed_acc_mps': s_acc / 100, 'heading_acc_deg': c_acc / 1e5}
    else:
        decoder = _DECODERS.get(kind >> 8)
        message = decoder.decode(kind, data) if decoder else None
        if message and message.name == 'NAV-TIMEUTC' and message.fields['valid_utc']:
            _calendar(message.fields)
        return message
    tow, = struct.unpack_from('<I', data)
    row['itow_ms'] = tow
    return Message(name, row, tow)


def iter_messages(source: BinaryIO, advance: Callable[[int], None]) -> Iterator[Message]:
    # At most one incomplete frame (16-bit length) plus one read is retained.
    buf = bytearray()
    offset = 0
    while True:
        chunk = source.read(64 * 1024)
        if chunk:
            buf.extend(chunk)
            offset += len(chunk)
            advance(offset)
        pos = 0
        while True:
            start = buf.find(_SYNC, pos)
            if start < 0:
                pos = max(pos, len(buf) - 1)  # Sync can straddle reads.
                break
            if start + 6 > len(buf):
                pos = start
                break
            cls, msg, size = struct.unpack_from("<BBH", buf, start + 2)
            end = start + size + 8
            if end > len(buf):
                if chunk:
                    pos = start
                    break
                # At EOF a torn header may conceal later complete frames.
                pos = start + 2
                continue
            with memoryview(buf)[start + 2:end - 2] as body:
                a = b = 0
                for byte in body:
                    a += byte
                    b += a
                if a & 255 != buf[end - 2] or b & 255 != buf[end - 1]:
                    pos = start + 2
                    continue
                pos = end
                message = decode(cls << 8 | msg, body[4:])
                if message is not None:
                    yield message
        if not chunk:
            return
        del buf[:pos]


def _combine(parts):
    # PVT is authoritative even when invalid; never restore a stale POSLLH fix.
    row = next(parts[name] for name in _POSITION if name in parts)
    for kind in _AUXILIARY:
        if kind in parts:
            for name, value in parts[kind].items():
                if name not in ('itow_ms', 'version', 'flags', 'flags2', 'bitfield0'):
                    row.setdefault(name, value)
    for key in ('year', 'month', 'day', 'hour', 'minute', 'second', 'valid', 'flags', 'flags2', 'flags3'):
        row.pop(key, None)
    _remove_invalid(row)
    return row


def _remove_invalid(row):
    if row.get("fix_valid") == 0:
        # No-fix PVT velocity placeholders must not bias speed statistics.
        for name in ("speed_mps", "speed_3d_mps", "vel_n_mps", "vel_e_mps", "vel_d_mps", "heading_deg"):
            row.pop(name, None)
    if not row.get("fix_valid", 1) or row.get("llh_invalid") or "lat" not in row:
        row["fix_valid"] = 0
        for name in ("lat", "lon", "height_ellipsoid_m", "altitude_m"):
            row.pop(name, None)


class ReceiverClock:
    """Unwrap every valid iTOW before filtering by type, including weeks with no fixes."""

    def __init__(self):
        self.latest = None
        self.week = None
        self.utc = None
        self.gps_week_valid = False

    def advance(self, message: Message) -> int | None:
        tow = message.itow_ms
        if tow is None or not 0 <= tow < WEEK_MS:
            return None
        # Place late arrivals on the correct side of a GPS week rollover.
        key = tow if self.latest is None else self.latest + (tow - self.latest + _HALF_WEEK) % WEEK_MS - _HALF_WEEK
        if self.latest is None or key > self.latest:
            self.latest = key
        fields = message.fields
        if (message.name in ('NAV-TIMEGPS', 'NAV2-TIMEGPS') and fields['week_valid']
                and fields['tow_valid'] and fields['week'] >= 0):
            if not self.gps_week_valid:
                self.week = fields['week'] - key // WEEK_MS
                self.gps_week_valid = True
            if fields['leap_s_valid'] and self.utc is None:
                self.utc = _GPS_EPOCH + self.week * 604800 - fields['leap_s']
        elif self.utc is None and 'utc_s' in fields:
            # GPS and UTC differ by whole leap seconds. Calendar noise must not change iTOW intervals.
            self.utc = round(fields['utc_s'] - key / 1000)
            if self.week is None:
                self.week = round((self.utc - _GPS_EPOCH) / 604800)
        return key


def iter_samples(source: BinaryIO, advance: Callable[[int], None], name: str) -> Iterator[dict]:
    clock = ReceiverClock()
    for message in iter_messages(source, advance):
        key = clock.advance(message)
        if message.name == name:
            yield from samples(message, key / 1000 if key is not None else None)


def iter_epochs(source: BinaryIO, advance: Callable[[int], None],
                observe: Callable[[Message], None] | None = None, clock: ReceiverClock | None = None) -> Iterator[dict]:
    """Yield one row per navigation solution, joined strictly by iTOW."""
    pending = {}
    early = OrderedDict()
    emitted = None
    clock = clock or ReceiverClock()

    def emit(key):
        row = _combine(pending.pop(key))
        row['timestamp'] = key / 1000
        return row

    for message in iter_messages(source, advance):
        key = clock.advance(message)
        if observe:
            observe(message)
        kind, fields = message.name, message.fields
        if key is None or (kind not in _POSITION and kind not in _AUXILIARY):
            continue
        if emitted is not None and key <= emitted:
            continue
        if key in pending:
            parts = pending[key]
        elif kind in _POSITION:
            pending[key] = parts = early.pop(key, {})
        else:
            # High-rate INS samples must not evict fixes awaiting late NAV data.
            if key not in early:
                if len(early) == _EARLY_LIMIT:
                    early.popitem(last=False)
                early[key] = {}
            parts = early[key]
        if kind == 'ESF-INS' and kind in parts:
            parts[kind].update(fields)
        else:
            parts[kind] = fields
        if len(pending) > _POSITION_WINDOW:
            emitted = min(pending)
            yield emit(emitted)
    for key in sorted(pending):
        yield emit(key)

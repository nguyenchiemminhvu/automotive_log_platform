import struct

from .gnss import Message

_INF = ("INF-ERROR", "INF-WARNING", "INF-NOTICE", "INF-TEST", "INF-DEBUG")
_SOS = ("UPD-SOS-SAVE", "UPD-SOS-CLEAR", "UPD-SOS-ACK", "UPD-SOS-RESTORED")
_BBR = ("bbr_eph", "bbr_alm", "bbr_health", "bbr_klob", "bbr_pos", "bbr_clkd", "bbr_osc", "bbr_utc", "bbr_rtc")
_VALSET, _VALGET, _VALDEL = 0x068A, 0x068B, 0x068C
_CONFIG = {
    _VALSET: ("CFG-VALSET", "CFG-VALSET-TRANSACTION"),
    _VALGET: ("CFG-VALGET-POLL", "CFG-VALGET"),
    _VALDEL: ("CFG-VALDEL", "CFG-VALDEL-TRANSACTION"),
}
# The high nibble of a key encodes width, not signedness. Both logical
# values (code 1) and one-byte values (code 2) occupy a full byte.
_VALUE_TYPES = {code: struct.Struct("<" + fmt) for code, fmt in enumerate("BBHIQ", 1)}
_MAX_KEYS = 64


def _config(kind, data):
    if len(data) < 4 or data[0] > 1:
        return None
    version, layer = data[0], data[1]
    if kind == _VALGET:
        # VALGET selects a single layer and uses both remaining header bytes.
        position, = struct.unpack_from("<H", data, 2)
        fields = {"version": version, "layer": layer, "position": position}
    else:
        fields = {"version": version, "layers": layer, "bbr": (layer >> 1) & 1, "flash": (layer >> 2) & 1}
        if kind == _VALSET:
            fields["ram"] = layer & 1
        if version == 1:
            fields.update(transaction=data[2], action=data[2] & 3)

    if kind == _VALDEL or (kind == _VALGET and version == 0):
        # Key-only lists may include wildcards without a value size code.
        if len(data) % 4 or len(data) > 4 + 4 * _MAX_KEYS:
            return None
        blocks = [{"key_id": key} for key, in struct.iter_unpack("<I", data[4:])]
    else:
        blocks = []
        offset = 4
        while offset < len(data):
            if len(blocks) == _MAX_KEYS or offset + 4 > len(data):
                return None
            key, = struct.unpack_from("<I", data, offset)
            offset += 4
            codec = _VALUE_TYPES.get(key >> 28)
            if codec is None or offset + codec.size > len(data):
                return None
            value, = codec.unpack_from(data, offset)
            offset += codec.size
            blocks.append({"key_id": key, "value": value})
    return Message(_CONFIG[kind][version], fields, blocks=blocks or None)


def decode(kind: int, data: memoryview) -> Message | None:
    if 0x0400 <= kind <= 0x0404:
        subtype = kind & 0xff
        text = str(data, "ascii", "replace").partition("\0")[0]
        return Message(_INF[subtype], {"subtype": subtype, "inf_text": text})
    if kind in (0x0500, 0x0501) and len(data) == 2:
        accepted = kind & 1
        return Message("ACK-ACK" if accepted else "ACK-NAK",
                       {"acked_class": data[0], "acked_id": data[1], "accepted": accepted})
    if kind == 0x0604 and len(data) == 4:
        mask, mode = struct.unpack("<HBx", data)
        fields = {"nav_bbr_mask": mask, "reset_mode": mode, "bbr_aop": mask >> 15}
        fields.update((name, (mask >> bit) & 1) for bit, name in enumerate(_BBR))
        return Message("CFG-RST", fields)
    if kind == 0x0664 and len(data) == 12 and data[0] == 0:
        sensor_id, = struct.unpack_from("<H", data, 2)
        return Message("CFG-SPT", {"version": data[0], "sensor_id": sensor_id})
    if kind in _CONFIG:
        return _config(kind, data)
    if kind == 0x0914 and len(data) in (4, 8):
        cmd = data[0]
        if cmd in (0, 1) and len(data) == 4:
            return Message(_SOS[cmd], {"cmd": cmd})
        if cmd in (2, 3) and len(data) == 8:
            return Message(_SOS[cmd], {"cmd": cmd, "response": data[4]})
    return None

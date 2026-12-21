import socket
import struct
from typing import Iterator

_HEADER = struct.Struct("!HHIHHBBBB")
_TYPES = {0: "REQUEST", 1: "REQUEST_NO_RETURN", 2: "NOTIFICATION", 0x80: "RESPONSE", 0x81: "ERROR"}
_RETURNS = ("E_OK", "E_NOT_OK", "E_UNKNOWN_SERVICE", "E_UNKNOWN_METHOD", "E_NOT_READY",
            "E_NOT_REACHABLE", "E_TIMEOUT", "E_WRONG_PROTOCOL_V", "E_WRONG_INTERFACE_V",
            "E_MALFORMED_MESSAGE", "E_WRONG_MESSAGE_TYPE", "E_E2E_REPEATED", "E_E2E_WRONG_SEQUENCE",
            "E_E2E", "E_E2E_NOT_AVAILABLE", "E_E2E_NO_NEW_DATA")
_OPTIONS = {1: "Configuration", 2: "LoadBalancing", 3: "Protection", 4: "IPv4Endpoint",
            6: "IPv6Endpoint", 0x14: "IPv4Multicast", 0x16: "IPv6Multicast",
            0x24: "IPv4SDEndpoint", 0x26: "IPv6SDEndpoint"}
MAX_MESSAGE = 4 * 1024 * 1024


def messages(data: bytes | bytearray, packet: dict, tcp: bool) -> Iterator[tuple[int, int | None]]:
    """Yield frame boundaries; a None end marks the start of a possible TCP tail."""
    pos = 0
    while pos + 16 <= len(data):
        length = struct.unpack_from("!I", data, pos + 4)[0]
        end = pos + 8 + length
        plausible = data[pos + 12] == 1 and (data[pos + 14] & ~0x60) in _TYPES
        if plausible and 8 <= length <= MAX_MESSAGE - 8:
            if end <= len(data):
                yield pos, end
                pos = end
                continue
            if tcp:
                yield pos, None
                return
            packet["decode_error"] = "Truncated SOME/IP message"
        elif plausible:
            packet["decode_error"] = "Invalid SOME/IP length"
        elif not tcp and pos == 0:
            return  # Do not search arbitrary UDP packet contents for a coincidental header.
        # Look for the next protocol version byte after a malformed header.
        next_version = data.find(b"\x01", pos + 13)
        if next_version < 0:
            break
        pos = next_version - 12
    if tcp:
        yield max(pos, len(data) - 15), None


def decode(data: bytes | bytearray, pos: int, end: int, packet: dict, fragments) -> dict:
    service, method, length, client, session, version, interface, kind, code = _HEADER.unpack_from(data, pos)
    label = _TYPES[kind & ~0x60]
    if kind & 0x40:
        label += "_ACK"
    message = dict(packet, protocol="SOME/IP", service_id=f"0x{service:04X}", method_id=f"0x{method:04X}",
                   length=length, client_id=f"0x{client:04X}", session_id=f"0x{session:04X}",
                   protocol_version=version, interface_version=interface, message_type=f"0x{kind:02X}",
                   message_type_name=label, return_code=f"0x{code:02X}",
                   return_code_name=_RETURNS[code] if code < len(_RETURNS) else "UNKNOWN")
    if method & 0x8000:
        message["event_id"] = message["method_id"]
    payload = data[pos + 16:end]
    try:
        if kind & 0x20:
            message["protocol"] = "SOME/IP-TP"
            if len(payload) < 4:
                raise ValueError("Truncated SOME/IP-TP header")
            tp = int.from_bytes(payload[:4], "big")
            offset, more = tp & ~15, tp & 1
            payload = payload[4:]
            message.update(tp_offset=offset, tp_more_segments=more)
            key = (service, method, client, session, interface, kind, code)
            assembled = fragments(key, offset, more, payload, 16, MAX_MESSAGE)
            if assembled is None:
                message["payload_hex"] = payload.hex()
                return message
            payload = assembled
            message.update(protocol="SOME/IP", tp_reassembled=1, reassembled_length=len(payload))
        if (service, method) == (0xFFFF, 0x8100):
            message["someip_sd"] = 1
            _discovery(message, payload)
            message["sd_valid"] = 1
    except ValueError as exc:
        message["decode_error"] = str(exc)
        if message.get("someip_sd"):
            message["sd_valid"] = 0
    message["payload_hex"] = payload.hex()
    return message


def _discovery(row: dict, data: bytes) -> None:
    if len(data) < 12 or len(data) > 65535:
        raise ValueError("Invalid SOME/IP-SD payload size")
    flags, size = struct.unpack_from("!B3xI", data)
    end = 8 + size
    if size % 16 or end + 4 > len(data):
        raise ValueError("Invalid SD entries length")
    option_bytes = int.from_bytes(data[end:end + 4], "big")
    if end + 4 + option_bytes != len(data):
        raise ValueError("Invalid SD options length")
    row.update(sd_flags=flags, sd_reboot=flags >> 7, sd_unicast=(flags >> 6) & 1,
               sd_explicit_initial_data=(flags >> 5) & 1, sd_entry_count=size // 16,
               sd_options_length=option_bytes)
    pos = end + 4
    options = 0
    while pos < len(data):
        if pos + 4 > len(data):
            raise ValueError("Truncated SD option")
        length, kind = struct.unpack_from("!HB", data, pos)
        pos += 3
        if not length or pos + length > len(data):
            raise ValueError("Invalid SD option length")
        _option(row, f"sd_option_{options}_", kind, data[pos:pos + length])
        pos += length
        options += 1
    row["sd_option_count"] = options
    for i, pos in enumerate(range(8, end, 16)):
        kind, a, b, counts, service, instance, version = struct.unpack_from("!BBBBHHB", data, pos)
        ttl = int.from_bytes(data[pos + 9:pos + 12], "big")
        tail = int.from_bytes(data[pos + 12:pos + 16], "big")
        names = {0: "FindService", 1: "OfferService" if ttl else "StopOfferService",
                 6: "SubscribeEventgroup" if ttl else "StopSubscribeEventgroup",
                 7: "SubscribeEventgroupAck" if ttl else "SubscribeEventgroupNack"}
        prefix = f"sd_entry_{i}_"
        row[prefix + "type"] = kind
        row[prefix + "type_name"] = names.get(kind, "Unknown")
        row[prefix + "service_id"] = f"0x{service:04X}"
        row[prefix + "instance_id"] = f"0x{instance:04X}"
        row[prefix + "major_version"] = version
        row[prefix + "ttl"] = ttl
        if kind in (6, 7):
            row[prefix + "initial_data_requested"] = (tail >> 20) & 1
            row[prefix + "counter"] = (tail >> 16) & 15
            row[prefix + "eventgroup_id"] = f"0x{tail & 65535:04X}"
        else:
            row[prefix + "minor_version"] = tail
        for run, index, count in ((1, a, counts >> 4), (2, b, counts & 15)):
            row[prefix + f"option_index_{run}"] = index
            row[prefix + f"option_count_{run}"] = count
            if count and index + count > options:
                raise ValueError("SD entry refers to a missing option")


def _option(row: dict, prefix: str, kind: int, data: bytes) -> None:
    row[prefix + "type"] = kind
    row[prefix + "type_name"] = _OPTIONS.get(kind, "Unknown")
    row[prefix + "discardable"] = data[0] >> 7
    if kind in (4, 6, 0x14, 0x16, 0x24, 0x26):
        ipv4 = (kind & 15) == 4
        if len(data) != (9 if ipv4 else 21):
            raise ValueError("Invalid SD endpoint size")
        row[prefix + "address"] = socket.inet_ntop(socket.AF_INET if ipv4 else socket.AF_INET6, data[1:-4])
        row[prefix + "protocol"] = {6: "TCP", 17: "UDP"}.get(data[-3], data[-3])
        row[prefix + "port"] = int.from_bytes(data[-2:], "big")
    elif kind == 1:
        pos = 1
        values = []
        while pos < len(data) and data[pos]:
            size = data[pos]
            pos += 1
            if pos + size > len(data):
                raise ValueError("Truncated SD configuration")
            values.append(data[pos:pos + size].decode("utf-8", "replace"))
            pos += size
        row[prefix + "configuration"] = ";".join(values)
    elif kind == 2 and len(data) == 5:
        row[prefix + "priority"], row[prefix + "weight"] = struct.unpack_from("!HH", data, 1)
    elif kind == 3 and len(data) == 9:
        row[prefix + "counter"], row[prefix + "crc"] = struct.unpack_from("!II", data, 1)
    else:
        row[prefix + "value_hex"] = data.hex()

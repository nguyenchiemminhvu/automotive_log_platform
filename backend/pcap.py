import math
import socket
import struct
from bisect import bisect_left
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import BinaryIO, Callable, Iterator

from . import someip

_CLASSIC = {
    b"\xd4\xc3\xb2\xa1": ("<", 1_000_000), b"\xa1\xb2\xc3\xd4": (">", 1_000_000),
    b"\x4d\x3c\xb2\xa1": ("<", 1_000_000_000), b"\xa1\xb2\x3c\x4d": (">", 1_000_000_000),
}
_NG = b"\x0a\x0d\x0d\x0a"
CAPTURE_MAGIC = {*_CLASSIC, _NG}
_MAX_BLOCK = 4 * 1024 * 1024


def _read(source: BinaryIO, size: int, *, partial=False) -> bytes:
    if not 0 <= size <= _MAX_BLOCK:
        raise ValueError(f"Invalid or oversized capture block at byte {source.tell()}")
    data = source.read(size)
    if len(data) != size and not partial:
        raise ValueError(f"Truncated capture at byte {source.tell()}")
    return data


def _captures(source: BinaryIO, advance: Callable[[int], None]):
    magic = source.read(4)
    if magic == _NG:
        yield from _pcapng(source, advance)
        return
    if magic not in _CLASSIC:
        raise ValueError("Unsupported PCAP magic")
    endian, scale = _CLASSIC[magic]
    link = struct.unpack_from(endian + "I", _read(source, 20), 16)[0] & 0xffff
    header = struct.Struct(endian + "IIII")
    while raw := source.read(16):
        if len(raw) != 16:
            raise ValueError("Truncated PCAP packet header")
        sec, subsec, caplen, wirelen = header.unpack(raw)
        packet = _read(source, caplen, partial=True)
        advance(source.tell())
        row = {"timestamp": sec + subsec / scale, "link_type": link, "wire_length": wirelen}
        if len(packet) < caplen:
            row.update(truncated=1, decode_error="Capture ended inside PCAP packet")
        yield row, packet, sec * 1_000_000_000 + subsec * (1_000_000_000 // scale)


def _interface(block: bytes, endian: str):
    if len(block) < 8:
        raise ValueError("Truncated PCAPNG interface description")
    link, snap = struct.unpack_from(endian + "H2xI", block)
    scale, offset, pos = 1_000_000, 0, 8
    while pos + 4 <= len(block):
        code, length = struct.unpack_from(endian + "HH", block, pos)
        pos += 4
        if not code:
            break
        if pos + length > len(block):
            raise ValueError("Truncated PCAPNG interface option")
        if code == 9 and length == 1:
            resolution = block[pos]
            scale = (2 if resolution & 128 else 10) ** (resolution & 127)
        elif code == 14 and length == 8:
            offset = struct.unpack_from(endian + "q", block, pos)[0]
        pos += (length + 3) & ~3
    return link, snap, scale, offset


def _pcapng(source: BinaryIO, advance: Callable[[int], None]):
    kind = _NG
    section = -1
    interfaces = []
    while kind:
        size_raw = _read(source, 4)
        if kind == _NG:
            bom = _read(source, 4)
            endian = {b"\x1a\x2b\x3c\x4d": ">", b"\x4d\x3c\x2b\x1a": "<"}.get(bom)
            if not endian:
                raise ValueError("Invalid PCAPNG byte order")
            section += 1
            interfaces.clear()
        elif len(kind) < 4:
            raise ValueError("Truncated PCAPNG block type")
        size = struct.unpack(endian + "I", size_raw)[0]
        if size % 4 or size < (28 if kind == _NG else 12):
            raise ValueError("Invalid PCAPNG block length")
        code = struct.unpack(endian + "I", kind)[0]
        packet_block = code in (2, 3, 6)
        if code == 1 or packet_block:
            block = _read(source, size - 12, partial=packet_block)
        else:
            source.seek(size - (16 if kind == _NG else 12), 1)
        trailer = _read(source, 4, partial=packet_block)
        if len(trailer) == 4 and trailer != size_raw:
            raise ValueError("Mismatched PCAPNG block lengths")
        advance(source.tell())
        if code == 1:
            if len(interfaces) >= 4096:
                raise ValueError("Too many PCAPNG interfaces in one section")
            interfaces.append(_interface(block, endian))
        elif packet_block:
            pos = 4 if code == 3 else 20
            if len(block) < pos:
                raise ValueError("Truncated PCAPNG packet header")
            index = 0 if code == 3 else struct.unpack_from(endian + ("H" if code == 2 else "I"), block)[0]
            if index >= len(interfaces):
                raise ValueError("Missing PCAPNG interface description")
            link, snap, scale, offset = interfaces[index]
            if code == 3:  # Simple Packet Blocks have no capture timestamp.
                wirelen = struct.unpack_from(endian + "I", block)[0]
                caplen = min(snap or wirelen, wirelen)
                stamp = capture_ns = None
            else:
                hi, lo, caplen, wirelen = struct.unpack_from(endian + "IIII", block, 4)
                ticks = (hi << 32) | lo
                stamp = offset + ticks / scale
                capture_ns = offset * 1_000_000_000 + ticks * 1_000_000_000 // scale
            row = {"timestamp": stamp, "section": section, "interface_id": index, "link_type": link,
                   "wire_length": wirelen}
            if pos + caplen > len(block) or len(trailer) != 4:
                row.update(truncated=1, decode_error="Truncated PCAPNG packet block")
            yield row, block[pos:pos + caplen], capture_ns
        kind = source.read(4)


@dataclass
class _Buffer:
    """One contiguous prefix plus out-of-order ranges. Offsets are in bytes."""
    base: int = 0
    data: bytearray = field(default_factory=bytearray)
    pending: list[tuple[int, bytes]] = field(default_factory=list)
    end: int | None = None
    locked: bool = False
    cost: int = 0

    def add(self, start: int, part: bytes, *, strict: bool) -> bool:
        overlap = False
        while True:
            cursor = self.base + len(self.data)
            if start > cursor:
                i = bisect_left(self.pending, (start,))
                if i < len(self.pending) and self.pending[i][0] == start:
                    old = self.pending[i][1]
                    if old == part or (not strict and len(old) >= len(part)):
                        return True
                    if strict:
                        raise ValueError("Conflicting fragment")
                    self.pending.pop(i)
                if len(self.pending) >= 1024:
                    raise ValueError("Too many out-of-order fragments")
                self.pending.insert(i, (start, part))
                return overlap
            skip = cursor - start
            if skip:
                overlap = True
                if strict and self.data[start:start + len(part)] != part:
                    raise ValueError("Overlapping fragments")
            if skip < len(part):
                self.data.extend(part[skip:])
            if not self.pending or self.pending[0][0] > self.base + len(self.data):
                return overlap
            start, part = self.pending.pop(0)


class _Reassembly:
    def __init__(self):
        self.flows = OrderedDict()
        self.bytes = 0

    def take(self, key):
        state = self.flows.pop(key, None)
        if state is not None:
            self.bytes -= state.cost
        return state

    def save(self, key, state: _Buffer):
        state.cost = len(state.data) + sum(len(v) + 96 for _, v in state.pending)
        self.bytes += state.cost
        self.flows[key] = state
        while len(self.flows) > 1024 or self.bytes > 16 * 1024 * 1024:
            self.bytes -= self.flows.popitem(last=False)[1].cost

    def fragment(self, key, offset, more, data, alignment, limit):
        buf = self.take(key) or _Buffer()
        end = offset + len(data)
        if end > limit or (more and (not data or len(data) % alignment)):
            raise ValueError("Invalid fragment length")
        if not more:
            if buf.end is not None and buf.end != end:
                raise ValueError("Conflicting final fragment")
            buf.end = end
        buf.add(offset, data, strict=True)
        if buf.end is not None and len(buf.data) >= buf.end:
            if buf.pending or len(buf.data) != buf.end:
                raise ValueError("Fragment beyond final length")
            return buf.data
        self.save(key, buf)
        return None

    def tcp(self, flow, row, payload):
        scope, src, dst = flow
        key = ("TCP", scope, src, dst)
        state = self.take(key)
        flags = row["tcp_flags"]
        seq = row["tcp_seq"]
        if flags & 6:  # SYN or RST resets this connection, not other port pairs.
            if flags & 4 or not flags & 16:
                self.take(("TCP", scope, dst, src))
            if flags & 4:
                return None
            seq += 1
            state = _Buffer(seq, locked=True)
        if not payload:
            if state is not None:
                self.save(key, state)
            return None
        if state is None:
            state = _Buffer(seq)
        cursor = state.base + len(state.data)
        # Unwrap the 32-bit sequence number relative to the next expected byte.
        seq = cursor + ((seq - cursor + 2**31) % 2**32) - 2**31
        if not state.locked and seq < state.base:
            old = state.base, bytes(state.data)
            state.base = seq
            state.data.clear()
            state.add(*old, strict=False)
        if seq > cursor:
            row["tcp_gap"] = seq - cursor
            # A lost segment must not stall a stream indefinitely. Resynchronize
            # only at a complete, aligned message; otherwise wait for reordering.
            first = next(someip.messages(payload, {}, False), None)
            if first and first[0] == 0:
                state = _Buffer(seq, locked=True)
                row["tcp_resynced"] = 1
        if state.add(seq, payload, strict=False):
            row["tcp_retransmission"] = 1
        return key, state


def _link(row, frame):
    link = row["link_type"]
    if link == 1:
        dst, src, kind = struct.unpack_from("!6s6sH", frame)
        row.update(src_mac=src.hex(":"), dst_mac=dst.hex(":"))
        pos = 14
    elif link in (0, 12, 101, 108, 228, 229):  # loopback or raw IP
        pos = 4 if link in (0, 108) else 0
        if len(frame) <= pos:
            raise ValueError("Missing raw IP header")
        kind = {4: 0x0800, 6: 0x86dd}.get(frame[pos] >> 4, 0)
    elif link in (113, 276):  # Linux SLL and SLL2
        pos = 16 if link == 113 else 20
        kind = struct.unpack_from("!H", frame, 14 if link == 113 else 0)[0]
    elif link == 227:  # Linux SocketCAN (classic and CAN FD)
        ident, length, flags = struct.unpack_from("!IBB2x", frame)
        if length > 64 or len(frame) < 8 + length:
            raise ValueError("Invalid SocketCAN payload length")
        row.update(protocol="CAN FD" if len(frame) > 16 else "CAN", can_id=ident & 0x1fffffff,
                   can_extended=ident >> 31, can_rtr=(ident >> 30) & 1,
                   can_error=(ident >> 29) & 1, can_length=length, can_flags=flags)
        return None, frame[8:8 + length], ()
    else:
        return None, frame, ()
    tags = []
    while kind in (0x8100, 0x88a8, 0x9100, 0x9200, 0x88e5):
        if kind == 0x88e5:
            tci, _, pn = struct.unpack_from("!BBI", frame, pos)
            row.update(macsec=1, macsec_packet_number=pn, macsec_encrypted=(tci >> 3) & 1)
            pos += 14 if tci & 0x20 else 6
            if tci & 8:
                return None, frame[pos:], ()
            kind = struct.unpack_from("!H", frame, pos)[0]
            pos += 2
            continue
        if len(tags) >= 8:
            raise ValueError("Too many VLAN headers")
        tag, kind = struct.unpack_from("!HH", frame, pos)
        pos += 4
        prefix = "vlan_" if not tags else f"vlan_{len(tags) + 1}_"
        tags.append(tag & 4095)
        row[prefix + "id"] = tag & 4095
        row[prefix + "pcp"] = tag >> 13
        row[prefix + "dei"] = (tag >> 12) & 1
    row.update(ether_type=f"0x{kind:04X}", vlan_count=len(tags))
    return kind, frame[pos:], tuple(tags)


def _ip(row, kind, data, scope, states):
    if kind == 0x0800:
        version, _, length, ident, bits, ttl, proto, _, src, dst = struct.unpack_from("!BBHHHBBH4s4s", data)
        pos = (version & 15) * 4
        if version >> 4 != 4 or not 20 <= pos <= min(length, len(data)):
            raise ValueError("Invalid IPv4 header length")
        row.update(ip_version=4, src_ip=socket.inet_ntoa(src), dst_ip=socket.inet_ntoa(dst), ip_id=ident)
        fragment = bits & 0x3fff
        offset, more = (bits & 8191) * 8, (bits >> 13) & 1
    else:
        version, size, proto, ttl, src, dst = struct.unpack_from("!B3xHBB16s16s", data)
        if version >> 4 != 6:
            raise ValueError("Invalid IPv6 header")
        pos = 40
        length = pos + size
        row.update(ip_version=6, src_ip=socket.inet_ntop(socket.AF_INET6, src),
                   dst_ip=socket.inet_ntop(socket.AF_INET6, dst))
        fragment = False
    if len(data) < length:
        row["truncated"] = 1
    row.update(ip_ttl=ttl, ip_length=length)
    data = data[pos:length]
    for _ in range(16):
        row["ip_proto"] = proto
        if kind == 0x86dd and proto in (0, 43, 51, 60):
            nxt, words = struct.unpack_from("!BB", data)
            size = (words + 2) * 4 if proto == 51 else (words + 1) * 8
            if len(data) < size:
                raise ValueError("Truncated IPv6 extension header")
            proto, data = nxt, data[size:]
            continue
        if kind == 0x86dd and proto == 44:
            proto, bits, ident = struct.unpack_from("!BxHI", data)
            offset, more = bits & ~7, bits & 1
            data = data[8:]
            row.update(ip_id=ident, ip_proto=proto)
            fragment = True
        if not fragment:
            return proto, data
        row.update(fragment_offset=offset, more_fragments=more)
        key = ("IP", scope, src, dst, proto, ident)
        assembled = states.fragment(key, offset, more, data, 8, 65535)
        if assembled is None:
            return None, data
        row["ip_reassembled"] = 1
        data, fragment = assembled, False
    raise ValueError("Too many IPv6 extensions")


def _nmea(row, payload):
    fields = payload.split(b"*", 1)[0].split(b",")
    kind = fields[0][3:6]
    if kind not in (b"GGA", b"GLL", b"RMC") or len(fields[0]) != 6:
        return
    row.update(protocol="NMEA", sentence=kind.decode("ascii"), payload_text=payload.decode("ascii", "replace").strip())
    pos = {b"GGA": 2, b"GLL": 1, b"RMC": 3}[kind]
    if len(fields) < pos + 4:
        return
    for index, name, directions, bound in ((pos, "lat", (b"N", b"S"), 90), (pos + 2, "lon", (b"E", b"W"), 180)):
        if fields[index + 1] not in directions or not fields[index]:
            return
        degrees, minutes = divmod(float(fields[index]), 100)
        value = degrees + minutes / 60
        if not 0 <= value <= bound or minutes >= 60:
            raise ValueError("Invalid NMEA coordinate")
        row[name] = -value if fields[index + 1] == directions[1] else value
    if kind == b"GGA" and len(fields) > 9 and fields[9]:
        altitude = float(fields[9])
        if math.isfinite(altitude):
            row["altitude"] = altitude


def _packet(row, frame, states):
    kind, data, tags = _link(row, frame)
    scope = (row.get("section"), row.get("interface_id"), tags)
    proto = None
    if kind in (0x0800, 0x86dd):
        proto, data = _ip(row, kind, data, scope, states)
    if proto not in (6, 17):
        row["payload_hex"] = data.hex()
        yield row
        return
    if proto == 17:
        src, dst, length, _ = struct.unpack_from("!HHHH", data)
        if length < 8:
            raise ValueError("Invalid UDP length")
        if length > len(data):
            row["truncated"] = 1
        payload = data[8:length]
        row.update(transport="UDP", udp_length=length)
    else:
        src, dst, seq, ack, hdr, flags, window = struct.unpack_from("!HHIIBBH4x", data)
        size = (hdr >> 4) * 4
        if not 20 <= size <= len(data):
            raise ValueError("Invalid TCP header length")
        payload = data[size:]
        row.update(transport="TCP", tcp_seq=seq, tcp_ack=ack, tcp_flags=flags, tcp_window=window)
    row.update(src_port=src, dst_port=dst, payload_length=len(payload))
    flow = (scope, (row["src_ip"], src), (row["dst_ip"], dst))

    def fragments(key, *args):
        return states.fragment(("TP", proto, flow, key), *args)

    stream = states.tcp(flow, row, payload) if proto == 6 else None
    data = stream[1].data if stream else payload
    count = consumed = 0
    for start, end in someip.messages(data, row, bool(stream)):
        if end is None:
            # Until synchronized, allow one earlier segment to precede the first one captured.
            consumed = start if count or stream[1].locked else min(start, max(0, len(data) - len(payload)))
            break
        count += 1
        decoded = someip.decode(data, start, end, row, fragments)
        decoded["message_no"] = count
        yield decoded
    if stream:
        key, state = stream
        if count:
            state.locked = True
        if consumed:
            state.base += consumed
            del state.data[:consumed]
        states.save(key, state)
    if not count:
        if payload.startswith(b"$"):
            _nmea(row, payload)
        row["payload_hex"] = payload.hex()
        yield row


def capture_clocks(source: BinaryIO) -> Iterator[int | None]:
    """Read timestamps from pre-migration captures without reassembling or decoding packets."""
    for _, _, capture_ns in _captures(source, lambda _: None):
        yield capture_ns


def packet_text(row: dict, zone: tzinfo, capture_ns: int | None) -> str:
    """Packet list columns followed by the selected message's actual application payload."""
    columns = [str(row["packet_no"])]
    if capture_ns is not None:
        seconds, nanos = divmod(capture_ns, 1_000_000_000)
        fraction = f"{nanos:09d}" if nanos % 1000 else f"{nanos // 1000:06d}"
        columns.append(datetime.fromtimestamp(seconds, zone).strftime("%Y/%m/%d %H:%M:%S.") + fraction)
    for side in ("src", "dst"):
        host = row.get(side + "_ip") or row.get(side + "_mac")
        if host:
            if side + "_port" in row:
                if row.get("ip_version") == 6:
                    host = f"[{host}]"
                host += ":" + str(row[side + "_port"])
            columns.append(host)
    protocol = row.get("protocol") or row.get("transport") or row.get("ether_type") or f"Link {row['link_type']}"
    columns.extend((protocol, str(row["wire_length"])))
    if "service_id" in row:
        columns.extend((row["message_type_name"], row["service_id"], row["method_id"], row["client_id"],
                        row["session_id"], row["return_code_name"]))
    elif "can_id" in row:
        columns.append(f"0x{row['can_id']:X}")
    if row["payload_hex"]:
        payload = bytes.fromhex(row["payload_hex"])
        text = payload.rstrip(b"\0").decode("utf-8", "replace")
        if not text or "\ufffd" in text or not text.replace("\r", "").replace("\n", "").replace("\t", "").isprintable():
            text = payload.hex(" ")
        columns.append(text)
    return "\t".join(columns)


def iter_packets(source: BinaryIO, advance: Callable[[int], None],
                 on_clock: Callable[[int | None], None] | None = None) -> Iterator[dict]:
    states = _Reassembly()
    for number, (row, frame, capture_ns) in enumerate(_captures(source, advance), 1):
        if on_clock:
            on_clock(capture_ns)
        row.update(packet_no=number, capture_length=len(frame))
        if len(frame) < row["wire_length"]:
            row["truncated"] = 1
        try:
            yield from _packet(row, frame, states)
        except (ValueError, struct.error) as exc:
            row.update(decode_error=str(exc), payload_hex=frame.hex())
            yield row

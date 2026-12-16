import csv, io, json, struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

TEXT_EXT={".txt":"TEXT", ".log":"TEXT", ".out":"TEXT"}

def detect_format(name: str, first: bytes=b"") -> str:
    ext=Path(name).suffix.lower()
    if first.startswith(b"DLT\x01") or ext==".dlt": return "DLT"
    if first.startswith((b"\xd4\xc3\xb2\xa1",b"\xa1\xb2\xc3\xd4",b"\x4d\x3c\xb2\xa1",b"\xa1\xb2\x3c\x4d",b"\x0a\x0d\x0d\x0a")) or ext in (".pcap",".pcapng"): return "PCAP"
    if ext==".csv": return "CSV"
    if ext in TEXT_EXT: return "TEXT"
    try:
        first.decode("utf-8")
        if b"," in first or b";" in first or b"\t" in first: return "CSV"
    except UnicodeDecodeError: pass
    return "TEXT"

def iter_text(path: Path, max_line_bytes: int) -> Iterator[tuple[str,dict]]:
    with path.open("rb") as f:
        line_no=0
        while True:
            chunk=f.readline(max_line_bytes+1)
            if not chunk: break
            if len(chunk)>max_line_bytes:
                # Continue splitting oversized physical lines into bounded records.
                while chunk and not chunk.endswith(b"\n"):
                    line_no+=1
                    yield chunk.decode("utf-8","replace").rstrip("\r\n"), {"fragment":True}
                    chunk=f.readline(max_line_bytes+1)
                if chunk:
                    line_no+=1; yield chunk.decode("utf-8","replace").rstrip("\r\n"), {"fragment":True}
            else:
                line_no+=1
                yield chunk.decode("utf-8","replace").rstrip("\r\n"), {}

def iter_csv(path: Path) -> Iterator[tuple[str,dict]]:
    with path.open("r",encoding="utf-8-sig",errors="replace",newline="") as f:
        sample=f.read(8192); f.seek(0)
        try: dialect=csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error: dialect=csv.excel
        reader=csv.DictReader(f,dialect=dialect)
        for row in reader:
            clean={str(k):v for k,v in row.items() if k is not None}
            yield json.dumps(clean,ensure_ascii=False), {"csv":clean}

def _someip(payload: bytes):
    if len(payload)<16: return None
    service,method,length,client,session=struct.unpack(">HHIHH",payload[:12])
    if length<8 or len(payload)<8+length: return None
    proto,iface,msgtype,ret=payload[12:16]
    result={"protocol":"SOME/IP","service_id":f"0x{service:04X}","method_id":f"0x{method:04X}",
      "length":length,"client_id":f"0x{client:04X}","session_id":f"0x{session:04X}",
      "protocol_version":proto,"interface_version":iface,"message_type":f"0x{msgtype:02X}",
      "return_code":f"0x{ret:02X}","payload_hex":payload[16:8+length].hex()}
    if service==0xFFFF and method==0x8100:
        result["someip_sd"] = _decode_sd(payload[16:8+length])
    return result

def _decode_sd(data: bytes):
    if len(data)<12: return {"valid":False,"reason":"short SD header"}
    flags=data[0]; entries_len=int.from_bytes(data[4:8],"big")
    end=min(len(data),8+entries_len); entries=[]; pos=8
    while pos+16<=end:
        e=data[pos:pos+16]; pos+=16
        entries.append({"type":e[0],"service_id":f"0x{int.from_bytes(e[4:6],'big'):04X}",
                        "instance_id":f"0x{int.from_bytes(e[6:8],'big'):04X}",
                        "major_version":e[8],"ttl":int.from_bytes(e[9:12],"big"),
                        "minor_version":int.from_bytes(e[12:16],'big')})
    return {"flags":flags,"entries":entries,"options_length":len(data)-end,"options_hex":data[end:].hex()}

def iter_pcap(path: Path) -> Iterator[tuple[str,dict]]:
    try:
        from scapy.utils import PcapReader
        from scapy.layers.inet import IP, UDP, TCP
        from scapy.layers.inet6 import IPv6
    except Exception as exc:
        raise RuntimeError("PCAP support requires scapy; install backend requirements") from exc
    with PcapReader(str(path)) as reader:
        for i,pkt in enumerate(reader,1):
            meta={"packet_no":i,"time":float(pkt.time) if hasattr(pkt,"time") else None}
            if IP in pkt:
                ip=pkt[IP]; meta.update({"src_ip":ip.src,"dst_ip":ip.dst,"ip_proto":ip.proto})
            elif IPv6 in pkt:
                ip=pkt[IPv6]; meta.update({"src_ip":ip.src,"dst_ip":ip.dst,"ip_proto":ip.nh})
            raw=None
            if UDP in pkt:
                u=pkt[UDP]; meta.update({"src_port":u.sport,"dst_port":u.dport,"transport":"UDP"}); raw=bytes(u.payload)
            elif TCP in pkt:
                t=pkt[TCP]; meta.update({"src_port":t.sport,"dst_port":t.dport,"transport":"TCP"}); raw=bytes(t.payload)
            if raw:
                decoded=_someip(raw)
                if decoded: meta.update(decoded)
                else: meta["payload_hex"]=raw[:4096].hex()
            yield json.dumps(meta,ensure_ascii=False),meta

def _dlt_read_u16(data: bytes, pos: int, endian: str):
    if pos + 2 > len(data):
        raise ValueError("truncated DLT 16-bit length")
    return int.from_bytes(data[pos:pos + 2], endian), pos + 2


def _dlt_read_var_info(data: bytes, pos: int, endian: str, with_unit: bool = True):
    name_len, pos = _dlt_read_u16(data, pos, endian)
    unit_len = 0
    if with_unit:
        unit_len, pos = _dlt_read_u16(data, pos, endian)
    if pos + name_len + unit_len > len(data):
        raise ValueError("truncated DLT variable information")
    name = data[pos:pos + name_len].decode("utf-8", "replace")
    pos += name_len
    unit = data[pos:pos + unit_len].decode("utf-8", "replace")
    pos += unit_len
    return name, unit, pos


def _decode_dlt_verbose(payload: bytes, argument_count: int, endian: str):
    """Decode the common DLT v1 verbose argument types.

    Unknown/complex argument types are retained as hex instead of making the
    complete DLT file unreadable. DLT arrays/structs can be expanded later.
    """
    args = []
    pos = 0
    sizes = {1: 1, 2: 2, 3: 4, 4: 8, 5: 16}
    byteorder_prefix = "<" if endian == "little" else ">"

    for _ in range(argument_count):
        if pos + 4 > len(payload):
            break
        type_info = int.from_bytes(payload[pos:pos + 4], endian)
        pos += 4
        tyle = type_info & 0x0F
        is_bool = bool(type_info & 0x10)
        is_signed = bool(type_info & 0x20)
        is_unsigned = bool(type_info & 0x40)
        is_float = bool(type_info & 0x80)
        is_array = bool(type_info & 0x100)
        is_string = bool(type_info & 0x200)
        is_raw = bool(type_info & 0x400)
        has_var_info = bool(type_info & 0x800)
        is_trace = bool(type_info & 0x2000)

        name = ""
        unit = ""
        try:
            if is_string:
                data_len, pos = _dlt_read_u16(payload, pos, endian)
                if has_var_info:
                    name_len, pos = _dlt_read_u16(payload, pos, endian)
                    if pos + name_len > len(payload):
                        raise ValueError("truncated DLT string variable name")
                    name = payload[pos:pos + name_len].decode("utf-8", "replace")
                    pos += name_len
                if pos + data_len > len(payload):
                    raise ValueError("truncated DLT string argument")
                value = payload[pos:pos + data_len].decode("utf-8", "replace").rstrip("\x00")
                pos += data_len
                kind = "string"
            elif is_raw or is_trace:
                data_len, pos = _dlt_read_u16(payload, pos, endian)
                if has_var_info:
                    name_len, pos = _dlt_read_u16(payload, pos, endian)
                    if pos + name_len > len(payload):
                        raise ValueError("truncated DLT raw variable name")
                    name = payload[pos:pos + name_len].decode("ascii", "replace")
                    pos += name_len
                if pos + data_len > len(payload):
                    raise ValueError("truncated DLT raw argument")
                raw = payload[pos:pos + data_len]
                pos += data_len
                value = raw.decode("utf-8", "replace").rstrip("\x00") if is_trace else raw.hex()
                kind = "trace" if is_trace else "raw"
            elif is_bool or is_signed or is_unsigned or is_float:
                if has_var_info:
                    name, unit, pos = _dlt_read_var_info(payload, pos, endian, with_unit=True)
                size = sizes.get(tyle)
                if not size or pos + size > len(payload):
                    raise ValueError("invalid or truncated DLT scalar argument")
                raw = payload[pos:pos + size]
                pos += size
                if is_bool:
                    value = bool(int.from_bytes(raw, endian))
                    kind = "bool"
                elif is_float:
                    if size == 4:
                        value = struct.unpack(byteorder_prefix + "f", raw)[0]
                    elif size == 8:
                        value = struct.unpack(byteorder_prefix + "d", raw)[0]
                    else:
                        value = raw.hex()
                    kind = "float"
                else:
                    value = int.from_bytes(raw, endian, signed=is_signed)
                    kind = "int" if is_signed else "uint"
            else:
                # Keep an unsupported argument visible without guessing its size.
                args.append({"type_info": type_info, "kind": "unknown", "value": None,
                             "remaining_hex": payload[pos:].hex()})
                break
        except (ValueError, struct.error) as exc:
            args.append({"type_info": type_info, "kind": "decode_error", "value": None,
                         "error": str(exc), "remaining_hex": payload[pos:].hex()})
            break

        args.append({"type_info": type_info, "kind": kind, "name": name,
                     "unit": unit, "value": value})

    return args, pos


def _dlt_arguments_to_fields(args):
    fields = {}
    pending_key = None
    free_text = []
    for arg in args:
        value = arg.get("value")
        kind = arg.get("kind")
        arg_name = (arg.get("name") or "").strip()
        if arg_name and value is not None:
            fields[arg_name] = value
            continue
        if kind == "string" and isinstance(value, str):
            item = value.strip()
            if "=" in item:
                key, val = item.split("=", 1)
                key = key.strip()
                if key:
                    if val.strip():
                        fields[key] = val.strip()
                        pending_key = None
                    else:
                        pending_key = key
            else:
                free_text.append(item)
        elif pending_key:
            fields[pending_key] = value
            pending_key = None
        elif value is not None:
            fields[f"arg_{len(fields) + 1}"] = value
    return fields, free_text


def iter_dlt(path: Path) -> Iterator[tuple[str,dict]]:
    """Stream DLT v1 storage records and decode verbose arguments when present."""
    with path.open("rb") as f:
        while True:
            storage = f.read(16)
            if not storage:
                break
            if len(storage) < 16:
                break
            if storage[:4] != b"DLT\x01":
                # Recover after corrupt bytes without buffering the complete file.
                tail = storage[1:]
                while True:
                    byte = f.read(1)
                    if not byte:
                        return
                    tail = (tail + byte)[-4:]
                    if tail == b"DLT\x01":
                        rest = f.read(12)
                        if len(rest) < 12:
                            return
                        storage = b"DLT\x01" + rest
                        break

            # DLT v1 storage extension fields are stored in host byte order;
            # the sample and common little-endian DLT recordings use LE values.
            storage_seconds = int.from_bytes(storage[4:8], "little")
            storage_microseconds = int.from_bytes(storage[8:12], "little", signed=True)
            ecu_storage = storage[12:16].decode("ascii", "replace").strip("\x00 ")

            header = f.read(4)
            if len(header) < 4:
                break
            htyp, mcnt = header[0], header[1]
            message_length = int.from_bytes(header[2:4], "big")
            if message_length < 4:
                break

            optional = bytearray()
            if htyp & 0x04:  # WEID
                optional += f.read(4)
            if htyp & 0x08:  # WSID
                optional += f.read(4)
            if htyp & 0x10:  # WTMS
                optional += f.read(4)
            ext = f.read(10) if htyp & 0x01 else b""
            consumed = 4 + len(optional) + len(ext)
            payload_len = message_length - consumed
            if payload_len < 0:
                break
            payload = f.read(payload_len)
            if len(payload) < payload_len:
                break

            endian = "big" if htyp & 0x02 else "little"
            message_timestamp_ticks = None
            if htyp & 0x10 and len(optional) >= 4:
                message_timestamp_ticks = int.from_bytes(optional[-4:], "big")
            try:
                timestamp_epoch = storage_seconds + storage_microseconds / 1_000_000
                timestamp = datetime.fromtimestamp(timestamp_epoch, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
            except (OverflowError, OSError, ValueError):
                timestamp_epoch = None
                timestamp = ""

            meta = {
                "protocol": "DLT", "ecu": ecu_storage,
                "storage_timestamp": storage_seconds,
                "storage_microseconds": storage_microseconds,
                "timestamp": timestamp, "timestamp_epoch": timestamp_epoch,
                "message_counter": mcnt, "header_type": htyp,
                "payload_hex": payload[:4096].hex(),
            }
            apid = ""
            ctid = ""
            args = []
            if len(ext) == 10:
                msin, noar = ext[0], ext[1]
                apid = ext[2:6].decode("ascii", "replace").strip("\x00 ")
                ctid = ext[6:10].decode("ascii", "replace").strip("\x00 ")
                meta.update({
                    "message_type_info": msin,
                    "message_type": (msin & 0x0E) >> 1,
                    "verbose": bool(msin & 0x01),
                    "argument_count": noar,
                    "application_id": apid,
                    "context_id": ctid,
                })
                if msin & 0x01:
                    args, decoded_bytes = _decode_dlt_verbose(payload, noar, endian)
                    fields, free_text = _dlt_arguments_to_fields(args)
                    meta["arguments"] = args
                    meta["fields"] = fields
                    if free_text:
                        meta["message_text"] = " ".join(free_text)
                    if decoded_bytes < len(payload):
                        meta["undecoded_payload_hex"] = payload[decoded_bytes:decoded_bytes + 256].hex()

            if args:
                fields = meta.get("fields", {})
                field_text = " ".join(f"{key}={value}" for key, value in fields.items())
                text_parts = [timestamp, "[DLT]"]
                if apid:
                    text_parts.append(f"[{apid}]")
                if ctid:
                    text_parts.append(f"[{ctid}]")
                if meta.get("message_text"):
                    text_parts.append(meta["message_text"])
                if field_text:
                    text_parts.append(field_text)
                record_text = " ".join(part for part in text_parts if part)
            else:
                payload_text = payload.decode("utf-8", "replace").rstrip("\x00")
                meta["payload_text"] = payload_text
                text_parts = [timestamp, "[DLT]"]
                if apid:
                    text_parts.append(f"[{apid}]")
                if ctid:
                    text_parts.append(f"[{ctid}]")
                if payload_text:
                    text_parts.append(payload_text)
                record_text = " ".join(part for part in text_parts if part)

            if message_timestamp_ticks is not None:
                meta["message_timestamp_ticks"] = message_timestamp_ticks
                meta["message_timestamp_seconds"] = message_timestamp_ticks / 10_000
            yield record_text, meta


def iter_records(path: Path, fmt: str, max_line_bytes: int):
    if fmt == "CSV":
        return iter_csv(path)
    if fmt == "PCAP":
        return iter_pcap(path)
    if fmt == "DLT":
        return iter_dlt(path)
    return iter_text(path, max_line_bytes)

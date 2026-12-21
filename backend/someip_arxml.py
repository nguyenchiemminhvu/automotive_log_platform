"""Resolve SOME/IP signals and their AUTOSAR implementation types."""
from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import BinaryIO, Iterator

_KINDS = {"REQUEST": 0, "REQUEST-NO-RETURN": 1, "NOTIFICATION": 2, "RESPONSE": 128}
_ORDERS = {"MOST-SIGNIFICANT-BYTE-FIRST": "big", "MOST-SIGNIFICANT-BYTE-LAST": "little"}
_RECORDS = {"I-SIGNAL", "CLIENT-SERVER-OPERATION", "VARIABLE-DATA-PROTOTYPE", "DATA-TYPE-MAP",
            "IMPLEMENTATION-DATA-TYPE", "SW-BASE-TYPE", "COMPU-METHOD", "TRANSFORMATION-TECHNOLOGY"}
_WIDTHS = {f"{prefix}{bits}": bits // 8 for bits in (8, 16, 32, 64) for prefix in ("i", "u")}
_WIDTHS.update(f32=4, f64=8)


@dataclass(frozen=True, slots=True)
class _Type:
    kind: str
    ref: str = ""
    compu: str = ""
    members: tuple[tuple[str, _Type], ...] = ()
    count: int = 0


# These standard platform references are external to the delivered ARXML. Do not
# infer the representation of vendor types merely from a similarly named leaf.
_PREFIXES = {"i": "sint", "u": "uint", "f": "float"}
_PLATFORM = {
    f"/AUTOSAR_Platform/{folder}/{_PREFIXES[kind[0]]}{kind[1:]}": _Type(kind)
    for folder in ("ImplementationDataTypes", "BaseTypes") for kind in _WIDTHS
} | {
    f"/AUTOSAR_Platform/{folder}/boolean": _Type("u8")
    for folder in ("ImplementationDataTypes", "BaseTypes")
}


@dataclass(frozen=True, slots=True)
class _Transformer:
    protocol: str | None
    header: str | None
    order: str | None
    alignment: str | None
    version: str | None
    offset: str | None
    shift: str | None


def _number(raw: str | None, label: str) -> int:
    text = (raw or "").strip()
    if not re.fullmatch(r"(?:[0-9]{1,20}|0[xX][0-9a-fA-F]{1,16})", text):
        raise ValueError(f"Missing or invalid {label}: {text[:80]!r}")
    return int(text, 16 if text.lower().startswith("0x") else 10)


def _implementation(node: ET.Element) -> _Type:
    kind = node.findtext("CATEGORY", "")
    if node.find("DYNAMIC-ARRAY-SIZE-PROFILE") is not None:
        return _Type("variable-length array")
    if kind in ("TYPE_REFERENCE", "VALUE"):
        ref = node.findtext(".//IMPLEMENTATION-DATA-TYPE-REF") or node.findtext(".//BASE-TYPE-REF", "")
        return _Type("ref", ref, node.findtext(".//COMPU-METHOD-REF", ""))
    children = node.findall("SUB-ELEMENTS/IMPLEMENTATION-DATA-TYPE-ELEMENT")
    if kind == "STRUCTURE" and children:
        return _Type(kind, members=tuple((child.findtext("SHORT-NAME", ""), _implementation(child))
                                         for child in children))
    if kind == "ARRAY" and len(children) == 1:
        child = children[0]
        if child.findtext("ARRAY-SIZE-SEMANTICS") != "FIXED-SIZE":
            return _Type("variable or unspecified array size")
        count = _number(child.findtext("ARRAY-SIZE"), "ARRAY-SIZE")
        if count:
            return _Type(kind, members=(("", _implementation(child)),), count=count)
    return _Type(f"unsupported {kind or 'implementation type'}")


def _enum(node: ET.Element) -> dict[str, str]:
    values = {}
    for scale in node.iterfind("COMPU-INTERNAL-TO-PHYS/COMPU-SCALES/COMPU-SCALE"):
        low = scale.findtext("LOWER-LIMIT", "")
        label = scale.findtext("COMPU-CONST/VT") or scale.findtext("SHORT-LABEL")
        if label and low == scale.findtext("UPPER-LIMIT") and re.fullmatch(r"-?[0-9]{1,20}", low):
            values[str(int(low))] = label
    return values


def _put(table: dict, key, value) -> None:
    # Many ECU deliveries share a package. A conflict must never be resolved by upload order.
    if table.setdefault(key, value) != value:
        table[key] = None


class _Index:
    def __init__(self):
        self.types = {}
        self.enums = {}
        self.transformers = {}
        self.features = {}
        self.signals = {}
        self.versions = {}

    def add(self, package: list[str], node: ET.Element) -> None:
        if node.tag == "DATA-TYPE-MAP":
            _put(self.types, node.findtext("APPLICATION-DATA-TYPE-REF"),
                 _Type("ref", node.findtext("IMPLEMENTATION-DATA-TYPE-REF", "")))
            return
        path = "/" + "/".join((*package, node.findtext("SHORT-NAME", "")))
        if node.tag == "IMPLEMENTATION-DATA-TYPE":
            impl = _implementation(node)
            if path in _PLATFORM and impl.kind == "ref" and not impl.ref:
                return
            _put(self.types, path, impl)
        elif node.tag == "SW-BASE-TYPE":
            encoding = node.findtext("BASE-TYPE-ENCODING")
            size = node.findtext("BASE-TYPE-SIZE", "")
            if path in _PLATFORM and not encoding and not size:
                return
            prefix = {"NONE": "u", "2C": "i", "IEEE754": "f", "BOOLEAN": "u"}.get(encoding, "")
            kind = prefix + size
            _put(self.types, path, _Type(kind if kind in _WIDTHS else "unsupported base type"))
        elif node.tag == "COMPU-METHOD":
            if node.findtext("CATEGORY") in ("TEXTTABLE", "SCALE_LINEAR_AND_TEXTTABLE"):
                _put(self.enums, path, _enum(node))
        elif node.tag == "TRANSFORMATION-TECHNOLOGY":
            _put(self.transformers, path, _Transformer(
                node.findtext("PROTOCOL"), node.findtext("BUFFER-PROPERTIES/HEADER-LENGTH"),
                node.findtext(".//BYTE-ORDER"), node.findtext(".//ALIGNMENT"),
                node.findtext(".//INTERFACE-VERSION"), node.findtext(".//OFFSET"),
                node.findtext(".//UPPER-HEADER-BITS-TO-SHIFT")))
        else:
            self._feature(package, node)

    def _feature(self, package: list[str], node: ET.Element) -> None:
        meta = node.find("ADMIN-DATA/SDGS/SDG[@GID='SYMPHONY_SOMEIPFEATURE_DATA']")
        if meta is None:
            return
        service = meta.find("SDG[@GID='Service']")
        method = meta.find("SDG[@GID='SomeipFeature']")
        if service is None or method is None:
            raise ValueError("Incomplete SOME/IP Service or SomeipFeature metadata")
        sid = _number(service.findtext("SD[@GID='ServiceIdentifier']"), "ServiceIdentifier")
        mid = _number(method.findtext("SD[@GID='Id']"), "SomeipFeature Id")
        if max(sid, mid) > 65535:
            raise ValueError("SOME/IP service and method identifiers must be 16-bit integers")
        version = next((int(p[1:]) for p in reversed(package) if re.fullmatch(r"V[0-9]{1,3}", p)), None)
        if node.tag == "I-SIGNAL":
            props = node.find(".//SOMEIP-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL")
            if props is None or props.findtext("MESSAGE-TYPE") not in _KINDS:
                raise ValueError(f"Missing or unsupported MESSAGE-TYPE on I-SIGNAL {node.findtext('SHORT-NAME')}")
            if props.find("INTERFACE-VERSION") is not None:
                version = _number(props.findtext("INTERFACE-VERSION"), "INTERFACE-VERSION")
            _put(self.versions, (sid, mid), version)
            kind = _KINDS[props.findtext("MESSAGE-TYPE")]
            key = (sid, mid, version, kind, service.findtext("SD[@GID='Name']", ""),
                   method.findtext("SD[@GID='Name']", ""))
            e2e = node.find(".//END-TO-END-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL")
            _put(self.signals, key, (props.findtext("TRANSFORMER-REF"), node.findtext("LENGTH"),
                                    e2e.findtext("TRANSFORMER-REF", "") if e2e is not None else None))
        else:
            sender = node.tag == "VARIABLE-DATA-PROTOTYPE"
            args = [node] if sender else node.findall("ARGUMENTS/ARGUMENT-DATA-PROTOTYPE")
            _put(self.features, (sid, mid, version), tuple(
                ("IN" if sender else arg.findtext("DIRECTION"), arg.findtext("SHORT-NAME", ""),
                 _Type("string") if arg.findtext("CATEGORY") == "STRING" else _Type("ref", arg.findtext("TYPE-TREF", "")))
                for arg in args))


class _Reader:
    """XMLParser target retaining only one definition, never a complete system description."""

    def __init__(self, index: _Index):
        self.index = index
        self.package = []
        self.depth = 0
        self.tree = None

    def doctype(self, name, public_id, system_id):
        raise ValueError("DTD and entity declarations are not allowed in ARXML")

    def start(self, tag, attrs):
        tag = tag.rpartition("}")[2]
        self.depth += 1
        if self.depth == 1 and tag != "AUTOSAR":
            raise ValueError("Expected an AUTOSAR document")
        if self.depth > 128:
            raise ValueError("ARXML nesting exceeds 128 levels")
        if self.tree is None:
            if tag in ("AR-PACKAGE", "DATA-TRANSFORMATION-SET"):
                self.package.append("")
                return
            if tag not in _RECORDS and not (tag == "SHORT-NAME" and self.package and not self.package[-1]):
                return
            self.tree = ET.TreeBuilder()
            self.root = self.depth
        self.tree.start(tag, attrs)

    def data(self, text):
        if self.tree is not None:
            self.tree.data(text)

    def end(self, tag):
        tag = tag.rpartition("}")[2]
        if self.tree is not None:
            self.tree.end(tag)
            if self.depth == self.root:
                node = self.tree.close()
                self.tree = None
                if tag == "SHORT-NAME":
                    self.package[-1] = node.text or ""
                else:
                    self.index.add(self.package, node)
        elif tag in ("AR-PACKAGE", "DATA-TRANSFORMATION-SET"):
            self.package.pop()
        self.depth -= 1


class _Unsupported(Exception):
    """Stop at the first type with no trustworthy fixed wire position."""


def _expand(index: _Index, args: tuple, kind: int, endian: str, offset: int, fields: list) -> None:
    def visit(node: _Type, path: str, active: tuple[str, ...], depth: int = 0) -> None:
        nonlocal offset
        if depth >= 64 or len(path) > 1024:
            raise _Unsupported("Field nesting or path is too long")
        compu = ""
        while node.kind == "ref":
            ref = node.ref
            if ref in active or len(active) >= 64:
                raise _Unsupported(f"{path}: cyclic or excessively deep type reference")
            active += (ref,)
            compu = compu or node.compu
            node = index.types.get(ref, _PLATFORM.get(ref))
            if node is None:
                raise _Unsupported(f"{path}: missing or conflicting type {ref or 'reference'}")
        if node.kind == "STRUCTURE":
            for name, member in node.members:
                if not name:
                    raise _Unsupported(f"{path}: missing structure member name")
                visit(member, f"{path}.{name}", active, depth + 1)
        elif node.kind == "ARRAY":
            for i in range(node.count):
                visit(node.members[0][1], f"{path}[{i}]", active, depth + 1)
        elif node.kind in _WIDTHS:
            if len(fields) == 512:
                raise _Unsupported("Only the first 512 numeric fields are available")
            field = dict(path=path, type=node.kind, offset=offset, endian=endian)
            if values := index.enums.get(compu):
                field["values"] = values
            fields.append(field)
            offset += _WIDTHS[node.kind]
        else:
            raise _Unsupported(f"{path}: {node.kind}")

    for direction, name, arg in args:
        if direction not in ("IN", "OUT", "INOUT") or not name:
            raise _Unsupported("Missing argument name or direction")
        if direction in ("INOUT", "OUT" if kind == 128 else "IN"):
            visit(arg, name, ())


def _layout(index: _Index, key: tuple, signal: tuple | None) -> dict:
    sid, mid, version, kind, service, method = key
    fields = []
    serializer, length, e2e_ref = signal or (None, None, None)
    transformer = index.transformers.get(serializer)
    if version is None and transformer:
        version = _number(transformer.version, "INTERFACE-VERSION")
    if version is None or version > 255:
        raise ValueError(f"Missing or invalid interface version for {service}.{method}")
    result = dict(service_id=sid, method_id=mid, interface_version=version, message_type=kind,
                  service=service, method=method, fields=fields)
    try:
        if not transformer or transformer.protocol != "SOMEIP":
            raise _Unsupported("Missing or conflicting SOME/IP signal or transformer definition")
        if transformer.order not in _ORDERS or transformer.alignment not in (None, "8"):
            raise _Unsupported("Missing byte order or unsupported SOME/IP alignment")
        # The SOME/IP transformer header is already part of the decoded protocol header.
        # Only the subsequent E2E header is inside the payload returned by someip.decode.
        offset = 0
        if e2e_ref is not None:
            e2e = index.transformers.get(e2e_ref)
            if (not e2e or e2e.protocol != "E2E" or not e2e.header
                    or any(v not in (None, transformer.header) for v in (e2e.offset, e2e.shift))):
                raise _Unsupported("Missing or unsupported E2E header placement")
            offset, bits = divmod(_number(e2e.header, "E2E HEADER-LENGTH"), 8)
            if not offset or bits:
                raise _Unsupported("Expected a byte-aligned E2E header")
        feature = (sid, mid, version)
        if feature not in index.features and (key[2] is None or index.versions[sid, mid] == version):
            feature = (sid, mid, None)
        args = index.features.get(feature)
        if args is None:
            raise _Unsupported("Missing or conflicting interface definition for this version")
        _expand(index, args, kind, _ORDERS[transformer.order], offset, fields)
        if not fields:
            raise _Unsupported("No payload arguments for this message direction")
    except _Unsupported as exc:
        result["warning"] = str(exc)
    if fields and length and transformer.header:
        end = fields[-1]["offset"] + _WIDTHS[fields[-1]["type"]]
        available = _number(length, "LENGTH") - _number(transformer.header, "HEADER-LENGTH")
        if end * 8 > available or (end * 8 < available and "warning" not in result):
            fields.clear()
            result["warning"] = "Calculated layout disagrees with I-SIGNAL length"
    return result


def parse(files: list[tuple[str, BinaryIO]]) -> Iterator[dict]:
    index = _Index()
    seen = set()
    for name, stream in files:
        if not name.lower().endswith(".arxml"):
            continue
        # Boot and application exports often contain byte-identical copies.
        stream.seek(0)
        digest = hashlib.sha256()
        while block := stream.read(256 * 1024):
            digest.update(block)
        key = digest.digest()
        if key in seen:
            continue
        seen.add(key)
        stream.seek(0)
        try:
            ET.parse(stream, parser=ET.XMLParser(target=_Reader(index)))
        except (ET.ParseError, LookupError, ValueError) as exc:
            raise ValueError(f"{name}: {exc}") from exc
    if not index.signals:
        raise ValueError("No SOME/IP I-SIGNAL definitions found. Choose the complete ARXML folder.")
    for key, signal in index.signals.items():
        yield _layout(index, key, signal)

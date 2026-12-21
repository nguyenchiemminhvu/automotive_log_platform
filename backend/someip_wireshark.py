"""Resolve Wireshark SOME/IP UAT profiles into fixed-offset numeric payload fields."""

import codecs
import csv
from collections import defaultdict
from typing import BinaryIO, Iterator


_BASE, _STRING, _ARRAY, _STRUCT, _UNION, _TYPEDEF, _ENUM = range(1, 8)
_NUMERIC = {f"{source}{bits}": f"{code}{bits}"
            for source, code in (("uint", "u"), ("int", "i"), ("sint", "i"))
            for bits in (8, 16, 32, 64)}
_NUMERIC.update(float32="f32", float64="f64")


def _hex(value: str) -> int:
    return int(value, 16)


def _flag(value: str) -> bool:
    flag = value.upper()
    if flag not in ("TRUE", "FALSE"):
        raise ValueError(f"expected TRUE or FALSE, got {value!r}")
    return flag == "TRUE"


# IDs, references, message types and enum keys are hexadecimal even without 0x.
# Versions, counts, positions, bit widths and parameter type codes are decimal.
_TABLES = {
    "SOMEIP_service_identifiers": ("service", (_hex, str)),
    "SOMEIP_method_event_identifiers": ("method", (_hex, _hex, str)),
    "SOMEIP_parameter_list": ("layout", (_hex, _hex, int, _hex, _flag, int, int, str, int, _hex, str)),
    "SOMEIP_parameter_base_types": (_BASE, (_hex, str, str, _flag, int, int)),
    "SOMEIP_parameter_strings": (_STRING, (_hex, str, str, _flag, int, int, _flag, int)),
    "SOMEIP_parameter_arrays": (_ARRAY, (_hex, str, int, _hex, int, str, int, int, int, int, int)),
    "SOMEIP_parameter_structs": (_STRUCT, (_hex, str, int, int, _flag, int, int, str, int, _hex, str)),
    "SOMEIP_parameter_typedefs": (_TYPEDEF, (_hex, str, int, _hex)),
    "SOMEIP_parameter_enums": (_ENUM, (_hex, str, int, _hex, int, _hex, str)),
}
_TYPE_FILES = {kind: name for name, (kind, _) in _TABLES.items()}


def _insert(table, key, value):
    if key in table:
        raise ValueError(f"duplicate identifier or position {key}")
    table[key] = value


def _group(table, key, header, position, item):
    if key not in table:
        table[key] = header, {}
    previous, items = table[key]
    if previous != header:
        raise ValueError(f"conflicting definitions for {key}")
    _insert(items, position, item)


def _load(files):
    services, methods, layouts, types = {}, {}, {}, {}
    for path, name, stream in files:
        kind, columns = _TABLES[name]
        stream.seek(0)
        rows = csv.reader(codecs.iterdecode(stream, "utf-8-sig"), skipinitialspace=True, strict=True)
        try:
            for raw in rows:
                if not raw or raw[0].startswith("#") or (len(raw) == 1 and not raw[0].strip()):
                    continue
                if len(raw) != len(columns):
                    raise ValueError(f"expected {len(columns)} columns, got {len(raw)}")
                row = tuple(convert(text.strip()) for convert, text in zip(columns, raw))
                if any(isinstance(x, int) and not 0 <= x <= 0xffffffff for x in row):
                    raise ValueError("numeric columns must be unsigned 32-bit values")
                if kind in ("service", "method", "layout"):
                    if row[0] > 0xffff or (kind != "service" and row[1] > 0xffff):
                        raise ValueError("service and method IDs must fit in 16 bits")
                    if kind == "layout" and (row[2] > 0xff or row[3] > 0xff):
                        raise ValueError("interface version and message type must fit in 8 bits")
                key = kind, row[0]
                if kind == "service":
                    _insert(services, row[0], row[1])
                elif kind == "method":
                    _insert(methods, row[:2], row[2])
                elif kind in ("layout", _STRUCT):
                    # Parameter lists and structs share the same final seven columns.
                    wtlv, count, pos, member, member_kind, ref, _ = row[4:]
                    if not member or (not wtlv and pos >= count):
                        raise ValueError(f"invalid member {member!r} at position {pos} of {count}")
                    if kind == "layout":
                        target, key, header = layouts, row[:4], (0, 0, wtlv, count)
                    else:
                        target, header = types, row[2:6]
                    _group(target, key, header, pos, (member, member_kind, ref))
                elif kind == _ARRAY:
                    if row[6] >= row[4] or row[7] > row[8]:
                        raise ValueError("invalid array dimension or bounds")
                    _group(types, key, row[2:5], row[6], row[7:])
                elif kind == _ENUM:
                    _group(types, key, row[2:5], str(row[5]), row[6])
                else:
                    _insert(types, key, row[2:])
        except (ValueError, csv.Error) as exc:
            raise ValueError(f"{path}:{rows.line_num}: {exc}") from exc
    if not layouts:
        raise ValueError(f"{files[0][0]}: include a nonempty SOMEIP_parameter_list in the same folder")
    return services, methods, layouts, types


class _StopLayout(Exception):
    """The remaining offsets cannot be established without inspecting a payload."""


class _Payload:
    def __init__(self, types):
        self.types = types
        self.fields = []
        self.offset = 0
        self.active = set()
        self.visits = 0

    def members(self, group, path=""):
        (length_bits, pad, wtlv, count), entries = group
        if wtlv:
            raise _StopLayout(f"{path or 'Payload'}: WTLV member order is dynamic")
        if pad or length_bits not in (0, 8, 16, 32):
            raise _StopLayout(f"{path}: unsupported struct padding or length field")
        self.offset += length_bits // 8
        for index in range(count):
            if index not in entries:
                raise _StopLayout(f"{path or 'Payload'}: missing parameter at position {index}")
            name, kind, ref = entries[index]
            self.visit(kind, ref, f"{path}.{name}" if path else name)

    def visit(self, kind, ref, path, values=None, dimension=0):
        token = kind, ref, dimension
        if token in self.active:
            raise _StopLayout(f"{path}: recursive type reference")
        # Bound nonnumeric work too, e.g. arrays of fixed strings or empty arrays.
        self.visits += 1
        if len(self.active) >= 32 or self.visits > 8192 or len(path) > 1024:
            raise _StopLayout("Type nesting or expansion limit reached")
        if kind == _UNION:
            raise _StopLayout(f"{path}: union layout depends on the payload")
        spec = self.types.get((kind, ref))
        if spec is None:
            table = _TYPE_FILES.get(kind, f"parameter type {kind}")
            raise _StopLayout(f"{path}: unresolved {table} ID 0x{ref:X}")
        self.active.add(token)
        if kind == _BASE:
            data_type, big_endian, bits, encoded = spec
            code = _NUMERIC.get(data_type.lower())
            if not code or bits != encoded or int(code[1:]) != bits:
                raise _StopLayout(f"{path}: unsupported encoding {data_type} ({bits}/{encoded} bits)")
            if len(self.fields) >= 512:
                raise _StopLayout(f"{path}: limit of 512 numeric fields reached")
            field = dict(path=path, type=code, offset=self.offset, endian="big" if big_endian else "little")
            if values:
                field["values"] = values
            self.fields.append(field)
            self.offset += bits // 8
        elif kind == _TYPEDEF:
            self.visit(*spec, path, values)
        elif kind == _ENUM:
            (base, base_id, count), labels = spec
            if len(labels) != count:
                raise _StopLayout(f"{path}: incomplete enum definition")
            self.visit(base, base_id, path, labels)
        elif kind == _STRUCT:
            self.members(spec, path)
        elif kind == _STRING:
            _, dynamic, size, length_bits, _, pad = spec
            if dynamic or length_bits or pad:
                raise _StopLayout(f"{path}: dynamic or padded string")
            self.offset += size
        elif kind == _ARRAY:
            (element, element_id, count), dimensions = spec
            if len(dimensions) != count:
                raise _StopLayout(f"{path}: incomplete array dimensions")
            lower, upper, length_bits, pad = dimensions[dimension]
            if lower != upper or length_bits or pad:
                raise _StopLayout(f"{path}: dynamic or padded array")
            for index in range(upper):
                item = f"{path}[{index}]"
                if dimension + 1 == count:
                    self.visit(element, element_id, item)
                else:
                    self.visit(kind, ref, item, dimension=dimension + 1)
        self.active.remove(token)


def parse(files: list[tuple[str, BinaryIO]]) -> Iterator[dict]:
    """Keep each profile's type IDs local to its browser-relative directory."""
    profiles = defaultdict(list)
    for path, stream in files:
        directory, _, name = path.replace("\\", "/").rpartition("/")
        if name in _TABLES:
            profiles[directory].append((path, name, stream))
    if not profiles:
        raise ValueError("Select a Wireshark profile containing SOMEIP_parameter_list")
    for profile in profiles.values():
        services, methods, layouts, types = _load(profile)
        for (service, method, version, message_type), parameters in layouts.items():
            payload = _Payload(types)
            result = dict(service_id=service, method_id=method, interface_version=version,
                          message_type=message_type, service=services.get(service, f"0x{service:04X}"),
                          method=methods.get((service, method), f"0x{method:04X}"), fields=payload.fields)
            try:
                payload.members(parameters)
            except _StopLayout as exc:
                result["warning"] = str(exc)
            if not payload.fields and "warning" not in result:
                result["warning"] = "No fixed-offset numeric fields"
            yield result

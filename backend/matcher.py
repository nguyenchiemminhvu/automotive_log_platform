"""Guided and advanced regex field extraction for automotive logs."""
from __future__ import annotations

import json
import math
import operator
import struct
from typing import Any, Callable

import regex

from .timestamps import (
    ANDROID_PATTERN,
    CLOCK_PATTERN,
    ISO_PATTERN,
    NUMBER_PATTERN,
    TIMESTAMP_CAPTURE_PATTERN,
    VALID_UNITS,
    detect_timestamp,
    detect_timestamp_match,
    parse_timestamp,
)

RESERVED_FIELDS = frozenset({"line", "text", "time"})
DEFAULT_TIMEOUT = 0.25
_MAX_RULES = 64
MAX_BINARY_RULES = 512
_MAX_ENUM_VALUES = 1024
_MAX_TEXT_LENGTH = 500
_VALID_MODES = frozenset({"guided", "regex"})
_VALID_CRITERIA_MODES = frozenset({"all", "any"})
_VALID_OPERATORS = frozenset({
    "contains", "not_contains", "whole_word", "starts_with", "ends_with", "exact_line",
})
_VALID_VALUE_TYPES = frozenset({"number", "number_list", "text", "hex", "timestamp"})
_VALID_FLAGS = frozenset({"i", "m", "s", "x"})
_COMPARISONS = {
    "eq": operator.eq, "ne": operator.ne, "lt": operator.lt,
    "lte": operator.le, "gt": operator.gt, "gte": operator.ge,
}

BINARY_FORMATS: dict[str, tuple[str, int]] = {
    "u8": ("B", 1),
    "i8": ("b", 1),
    "u16": ("H", 2),
    "i16": ("h", 2),
    "u32": ("I", 4),
    "i32": ("i", 4),
    "u64": ("Q", 8),
    "i64": ("q", 8),
    "f32": ("f", 4),
    "f64": ("d", 8),
}

_NUMBER_LIST_CAPTURE = rf"{NUMBER_PATTERN}(?:\s*,\s*{NUMBER_PATTERN})*"
_HEX_CAPTURE = r"0[xX][0-9A-Fa-f]+|[0-9A-Fa-f]+"
_TEXT_CAPTURE = r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[^\s,;\[\]\{\}\(\)<>]+'
_OPEN_WRAP = r"(?:[\[\{\(<\"']\s*)*"
_CLOSE_WRAP = r"(?:\s*[\]\}\)>\"'])*"
_STRICT_NUMBER_RX = regex.compile(rf"^{NUMBER_PATTERN}$")
_STRICT_HEX_PREFIX_RX = regex.compile(r"^0[xX][0-9A-Fa-f]+$")
_STRICT_HEX_BARE_RX = regex.compile(r"^[0-9A-Fa-f]+$")
_STRICT_NUMBER_LIST_RX = regex.compile(rf"^{NUMBER_PATTERN}(?:\s*,\s*{NUMBER_PATTERN})+$")
_IDENT_RX = regex.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_POS_TOKEN_PAT = rf"(?<![A-Za-z0-9_.\-+])(?:{NUMBER_PATTERN})(?![A-Za-z0-9_.:])"
_POS_TOKEN_RX = regex.compile(_POS_TOKEN_PAT)

_PAYLOAD_HEX_JSON_RX = regex.compile(
    r'"payload_hex"\s*:\s*"((?:0[xX])?[0-9A-Fa-f\s]*)"'
)
_PAYLOAD_HEX_TEXT_RX = regex.compile(
    r'(?<![A-Za-z0-9_])payload_hex(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)'
    r'(?:[\[\{\(<]\s*)?["\']?([^\s,;\[\]\{\}\(\)<>\"\']+)["\']?',
    regex.IGNORECASE,
)

_STRUCTURED_VAL = (
    rf"{ISO_PATTERN}|{ANDROID_PATTERN}|{CLOCK_PATTERN}|"
    rf"0[xX][0-9A-Fa-f]+(?![0-9A-Za-z_])|"
    rf"{NUMBER_PATTERN}(?:\s*,\s*{NUMBER_PATTERN})+|"
    rf"{NUMBER_PATTERN}(?![0-9A-Za-z_:]|\.\d)|"
    r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
)
_CANDIDATE_LABEL_RX = regex.compile(
    r'(?:(?<![A-Za-z0-9_])(?P<label>[A-Za-z][A-Za-z0-9_./-]*)(?:\s*\([^()\r\n]{1,24}\))?'
    r'|(?P<plabel>\([A-Za-z][A-Za-z0-9_./-]*\)))'
    r'(?:'
    r'(?P<sep>\s*(?::(?!:)|=)\s*)(?:[\[\{\(<]\s*)*'
    rf'(?P<val>{_STRUCTURED_VAL}|[^\s,;\[\]\{{\}}\(\)<>]+)'
    r'|'
    r'(?P<sep2>\s+|(?=\[))(?:[\[\{\(<]\s*)*'
    rf'(?P<val2>{_STRUCTURED_VAL})'
    r')'
)

_TS_KEY_NAMES = frozenset({
    "time", "timestamp", "time_stamp", "ts", "epoch", "datetime", "date_time", "utc_time",
})


def sanitize_field_name(raw: str, used: set[str]) -> str:
    cleaned = regex.sub(r"[^A-Za-z0-9_]", "_", raw.strip())
    cleaned = regex.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"field_{cleaned}" if cleaned else "field"
    if cleaned in RESERVED_FIELDS:
        cleaned = "timestamp" if cleaned == "time" else f"{cleaned}_field"
    cleaned = cleaned[:80]
    base = cleaned
    n = 2
    while cleaned in used:
        tail = f"_{n}"
        cleaned = f"{base[:80 - len(tail)]}{tail}"
        n += 1
    used.add(cleaned)
    return cleaned


def _validate_field_name(name: Any, context: str, used: set[str]) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{context} requires a non-empty field_name")
    field = name.strip()
    if len(field) > _MAX_TEXT_LENGTH:
        raise ValueError(f"{context} field_name exceeds {_MAX_TEXT_LENGTH} characters")
    if field in RESERVED_FIELDS:
        raise ValueError(f"{context} field_name {field!r} is reserved")
    if not _IDENT_RX.match(field):
        raise ValueError(f"{context} field_name {field!r} must be a valid identifier")
    if field in used:
        raise ValueError(f"Duplicate field_name: {field!r}")
    used.add(field)
    return field


def _compile_flags(flags_str: Any) -> tuple[str, int]:
    if flags_str is None:
        return "", 0
    if not isinstance(flags_str, str):
        raise ValueError("flags must be a string")
    seen: list[str] = []
    bits = 0
    flag_map = {"i": regex.IGNORECASE, "m": regex.MULTILINE, "s": regex.DOTALL, "x": regex.VERBOSE}
    for ch in flags_str:
        if ch not in _VALID_FLAGS:
            raise ValueError(f"Unsupported regex flag: {ch!r}")
        if ch not in seen:
            seen.append(ch)
            bits |= flag_map[ch]
    return "".join(seen), bits


def _label_pattern(label: str) -> str:
    escaped = regex.escape(label)
    json_escaped = regex.escape(json.dumps(label)[1:-1])
    left = r"(?<![A-Za-z0-9_])" if (label[0].isalnum() or label[0] == "_") else ""
    right = r"(?![A-Za-z0-9_])" if (label[-1].isalnum() or label[-1] == "_") else ""
    quoted = rf'"{json_escaped}"\s*:\s*'
    plain = rf"{left}{escaped}{right}(?:\s*(?:\([^()\r\n]{{1,24}}\)\s*)?(?::(?!:)|=)\s*|\s+|(?=\[))"
    return rf"(?:{quoted}|{plain})"


def _criterion_assertion(criterion: Any) -> str:
    if not isinstance(criterion, dict):
        raise ValueError("Each criterion must be an object")
    text = criterion.get("text")
    if not isinstance(text, str) or not text:
        raise ValueError("Each criterion requires non-empty text")
    if len(text) > _MAX_TEXT_LENGTH:
        raise ValueError(f"Criterion text exceeds {_MAX_TEXT_LENGTH} characters")
    op = criterion.get("operator", "contains")
    if not isinstance(op, str) or op not in _VALID_OPERATORS:
        raise ValueError(f"Unsupported criterion operator: {op!r}")
    lit = regex.escape(text)
    if op == "contains":
        return rf"(?=.*?{lit})"
    if op == "not_contains":
        return rf"(?!.*?{lit})"
    if op == "whole_word":
        return rf"(?=.*?(?<![A-Za-z0-9_]){lit}(?![A-Za-z0-9_]))"
    if op == "starts_with":
        return rf"(?=^{lit})"
    if op == "ends_with":
        return rf"(?=.*?{lit}$)"
    return rf"(?=^{lit}$)"


# Skip literals, character classes and comments when locating a filter's outermost OR.
_EVENT_TOKEN = regex.compile(
    r"\\.|\[\^?\]?(?:\\.|[^\\\]])*\]|\(\?#[^)]*\)|\(\?\([^)]*\)|"
    r"\((?:\?(?:P?<\w+>|[a-zA-Z0-9-]*:|<?[=!]|[>|]))?|[)|#]"
)


def _event_branches(pattern: str, verbose: bool) -> list[tuple[int, int]]:
    """Use the first shallowest alternation, preserving common prefixes and suffixes."""
    stack: list[tuple[bool, list[int]]] = [(True, [0])]
    best: list[int] = []
    depth = math.inf
    pos = 0
    while token := _EVENT_TOKEN.search(pattern, pos):
        text = token.group()
        pos = token.end()
        if text == '#' and verbose:
            pos = pattern.find('\n', pos)
            if pos < 0:
                break
        elif text == '|':
            if stack[-1][0]:
                stack[-1][1].append(pos)
        elif text == ')' and len(stack) > 1:
            allow_or, starts = stack.pop()
            if allow_or and len(starts) > 1 and len(stack) < depth:
                depth = len(stack)
                best = [*starts, pos]
        elif text.startswith('(?('):
            stack.append((False, [pos]))
        elif text.startswith('(') and not text.startswith('(?#'):
            stack.append((not text.startswith('(?('), [pos]))
    if len(stack[0][1]) > 1:
        best = [*stack[0][1], len(pattern) + 1]
    return [(start, end - 1) for start, end in zip(best, best[1:])]


def timeline_events(config: dict, pattern: str, flags: str) -> tuple[list[str], Callable[[str], int]] | None:
    """Classify existing matches without adding captures to the extracted columns."""
    if 'epoch_fields' in config:
        return None
    _, bits = _compile_flags(flags)
    timeout = config.get('timeout', DEFAULT_TIMEOUT)
    if config.get('mode', 'guided') == 'guided':
        criteria = config.get('criteria') or []
        if config.get('criteria_mode') != 'any' or len(criteria) < 2:
            return None
        labels = [c['text'] if c.get('operator', 'contains') == 'contains'
                  else f"{c['operator']} {c['text']}" for c in criteria]
        choices = '|'.join(f'({_criterion_assertion(c)})' for c in criteria)
        compiled = regex.compile(choices, bits)

        def criterion(text: str) -> int:
            match = compiled.match(text, timeout=timeout)
            return match.lastindex - 1 if match and match.lastindex else 0

        return labels, criterion

    if '|' not in pattern:
        return None
    verbose = 'x' in flags or bool(regex.match(r'^\(\?[ims]*x[ims]*\)', pattern))
    branches = _event_branches(pattern, verbose)
    if not branches:
        return None
    # Subroutine calls record the winning branch in capture history. Define the
    # markers AFTER all user captures so numeric backreferences keep their meaning.
    prefix = '__event'
    while prefix in pattern:
        prefix += '_'
    names = [f'{prefix}{i}' for i in range(len(branches))]
    labels = [pattern[start:end].strip() or '(empty)' for start, end in branches]
    marked = '|'.join(f'(?&{name}){pattern[start:end]}' for name, (start, end) in zip(names, branches))
    marked = pattern[:branches[0][0]] + marked + pattern[branches[-1][1]:]
    definitions = ''.join(f'(?P<{name}>)' for name in names)
    if verbose:
        marked += '\n'
    try:
        compiled = regex.compile(f'(?:{marked})(?(DEFINE){definitions})', bits)
    except regex.error:
        return None

    def alternative(text: str) -> int:
        match = compiled.search(text, timeout=timeout)
        if match is None:
            return len(names)
        # An optional group may not participate in the match.
        return next((i for i, name in enumerate(names) if match.captures(name)), len(names))

    return [*labels, 'Other'], alternative


def _guided_field_pattern(
    rule: dict[str, Any],
    field_name: str,
    value_type: str,
    left_to_right: bool,
) -> str:
    source_label = rule.get("source_label", "")
    if source_label is None:
        source_label = ""
    if not isinstance(source_label, str):
        raise ValueError(f"field_rule {field_name!r} source_label must be a string")
    if len(source_label) > _MAX_TEXT_LENGTH:
        raise ValueError(f"field_rule {field_name!r} source_label exceeds {_MAX_TEXT_LENGTH} characters")

    position = rule.get("position")
    occurrence = rule.get("occurrence", 1)
    if isinstance(occurrence, bool) or not isinstance(occurrence, int) or occurrence < 1:
        raise ValueError(f"field_rule {field_name!r} occurrence must be a positive integer")

    if position is not None:
        if isinstance(position, bool) or not isinstance(position, int) or position < 1:
            raise ValueError(f"field_rule {field_name!r} position must be a positive integer")
        if source_label:
            raise ValueError(f"field_rule {field_name!r} cannot specify both source_label and position")
        if value_type != "number":
            raise ValueError(f"Positional field_rule {field_name!r} supports only value_type 'number'")
        skip = position - 1
        prefix = rf"(?:(?>.*?{_POS_TOKEN_PAT})){{{skip}}}" if skip else ""
        return rf"{prefix}(?>.*?(?<![A-Za-z0-9_.\-+])(?P<{field_name}>{NUMBER_PATTERN})(?![A-Za-z0-9_.:]))"

    if not source_label:
        if value_type == "timestamp":
            return rf".*?(?<![0-9A-Za-z_])(?P<{field_name}>{ISO_PATTERN}|{ANDROID_PATTERN}|{CLOCK_PATTERN}|(?<=^\s*(?:[\[\(\{{]\s*)?)\d+(?:\.\d+)?(?=\s|$|[,\];\)\}}])|\d{{10,19}}(?:\.\d+)?)(?![0-9A-Za-z_:])"
        raise ValueError(f"field_rule {field_name!r} requires source_label or position")

    label_pat = _label_pattern(source_label)
    if value_type == "number":
        cap = rf"(?P<{field_name}>{NUMBER_PATTERN})(?![A-Za-z0-9_]|\.\d)"
        match_core = rf"{label_pat}{_OPEN_WRAP}{cap}{_CLOSE_WRAP}"
        skip_core = rf"{label_pat}{_OPEN_WRAP}{NUMBER_PATTERN}(?![A-Za-z0-9_]|\.\d){_CLOSE_WRAP}"
    elif value_type == "number_list":
        cap = rf"(?P<{field_name}>{_NUMBER_LIST_CAPTURE})(?![A-Za-z0-9_])"
        match_core = rf"{label_pat}{_OPEN_WRAP}{cap}{_CLOSE_WRAP}"
        skip_core = rf"{label_pat}{_OPEN_WRAP}{_NUMBER_LIST_CAPTURE}(?![A-Za-z0-9_]){_CLOSE_WRAP}"
    elif value_type == "hex":
        cap = rf"(?P<{field_name}>{_HEX_CAPTURE})(?![A-Za-z0-9_])"
        match_core = rf"{label_pat}{_OPEN_WRAP}{cap}{_CLOSE_WRAP}"
        skip_core = rf"{label_pat}{_OPEN_WRAP}{_HEX_CAPTURE}(?![A-Za-z0-9_]){_CLOSE_WRAP}"
    elif value_type == "timestamp":
        cap = rf"(?P<{field_name}>{TIMESTAMP_CAPTURE_PATTERN})(?![A-Za-z0-9_:])"
        match_core = rf"{label_pat}{_OPEN_WRAP}{cap}{_CLOSE_WRAP}"
        skip_core = rf"{label_pat}{_OPEN_WRAP}{TIMESTAMP_CAPTURE_PATTERN}(?![A-Za-z0-9_:])"
    else:  # text
        cap = rf"(?P<{field_name}>{_TEXT_CAPTURE})"
        match_core = rf"{label_pat}(?:[\[\{{\(<]\s*)*{cap}(?:\s*[\]\}}\)>])*"
        skip_core = rf"{label_pat}(?:[\[\{{\(<]\s*)*(?:{_TEXT_CAPTURE})(?:\s*[\]\}}\)>])*"

    # Candidate occurrence numbers count from the line start, not from the previous capture.
    if left_to_right or occurrence == 1:
        return rf".*?{match_core}"
    return rf"(?:(?>.*?{skip_core})){{{occurrence - 1}}}(?>.*?{match_core})"


def _inspect_pattern_groups(pattern: str) -> tuple[set[str], set[str], set[str], set[str]]:
    """Infer list, hex, timestamp, and text group names directly from a regex pattern.

    This keeps guided mode and advanced mode identical when transferring
    ``Matcher.pattern`` into ``mode='regex'``.
    """
    list_groups: set[str] = set()
    hex_groups: set[str] = set()
    ts_groups: set[str] = set()
    text_groups: set[str] = set()
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            i += 1
            while i < n and pattern[i] != "]":
                if pattern[i] == "\\":
                    i += 2
                else:
                    i += 1
            i += 1
            continue
        if pattern[i:i + 4] == "(?P<":
            end_name = pattern.find(">", i + 4)
            if end_name != -1:
                gname = pattern[i + 4:end_name]
                depth = 1
                j = end_name + 1
                while j < n and depth > 0:
                    if pattern[j] == "\\":
                        j += 2
                        continue
                    if pattern[j] == "[":
                        j += 1
                        while j < n and pattern[j] != "]":
                            j += 2 if pattern[j] == "\\" else 1
                        j += 1
                        continue
                    if pattern[j] == "(":
                        depth += 1
                    elif pattern[j] == ")":
                        depth -= 1
                    j += 1
                body = pattern[end_name + 1:j - 1]
                if body == _NUMBER_LIST_CAPTURE:
                    list_groups.add(gname)
                elif body == _HEX_CAPTURE:
                    hex_groups.add(gname)
                elif ISO_PATTERN in body:
                    ts_groups.add(gname)
                elif body == _TEXT_CAPTURE:
                    text_groups.add(gname)
                i = end_name + 1
                continue
        i += 1
    return list_groups, hex_groups, ts_groups, text_groups


def _parse_number(raw: str) -> int | float:
    if "." not in raw and "e" not in raw.lower():
        return int(raw)
    val = float(raw)
    if val.is_integer() and abs(val) < 1e15:
        return int(val)
    return val


def _unquote(raw: str) -> tuple[str, bool]:
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        try:
            decoded = json.loads(raw)
            if isinstance(decoded, str):
                return decoded, True
        except ValueError:
            pass
        return raw[1:-1], True
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1].replace("\\'", "'").replace("\\\\", "\\"), True
    return raw, False


def _coerce_value(
    raw: str,
    is_list: bool,
    is_hex: bool,
    is_ts: bool,
    is_text: bool,
) -> list[int | float] | int | float | str:
    s = raw.strip()
    unquoted, was_quoted = _unquote(s)
    if was_quoted or is_text:
        return unquoted
    if is_list:
        parts = [p.strip() for p in s.split(",") if p.strip()]
        if parts and all(_STRICT_NUMBER_RX.match(p) for p in parts):
            return [_parse_number(p) for p in parts]
    if is_hex:
        if _STRICT_HEX_PREFIX_RX.match(s):
            return int(s, 16)
        if _STRICT_HEX_BARE_RX.match(s):
            return int(s, 16)
    if is_ts:
        if _STRICT_NUMBER_RX.match(s):
            return _parse_number(s)
        return s
    if _STRICT_HEX_PREFIX_RX.match(s):
        return int(s, 16)
    if _STRICT_NUMBER_LIST_RX.match(s):
        return [_parse_number(p.strip()) for p in s.split(",")]
    if _STRICT_NUMBER_RX.match(s):
        return _parse_number(s)
    return s


def _field_condition(rule: dict, kind: str, unit: str, ignore_case: bool) -> Callable[[Any], bool] | None:
    """Compile once per rule. Return whether a line passes, including when the field is absent."""
    condition = rule.get("condition")
    if condition is None:
        return None
    label = f"Condition for {rule['field_name']!r}"
    if not isinstance(condition, dict) or condition.get("mode") not in ("require", "exclude"):
        raise ValueError(f"{label} must specify require or exclude")
    required = condition["mode"] == "require"
    op, value = condition.get("operator"), condition.get("value")
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_TEXT_LENGTH:
        raise ValueError(f"{label} requires a value (1–{_MAX_TEXT_LENGTH} characters)")
    if not isinstance(op, str) or op not in _COMPARISONS:
        if op != "contains" or kind != "text":
            raise ValueError(f"{label} has an unsupported operator")
    compare = operator.contains if op == "contains" else _COMPARISONS[op]
    token = value.strip()
    if kind == "text":
        if op not in ("eq", "ne", "contains"):
            raise ValueError(f"{label} requires a text comparison")
        target = value.casefold() if ignore_case else value
    elif kind == "timestamp":
        target = parse_timestamp(token, unit)
        if target is None:
            raise ValueError(f"{label} requires a valid timestamp")
    elif kind == "hex":
        if not (_STRICT_HEX_PREFIX_RX.fullmatch(token) or _STRICT_HEX_BARE_RX.fullmatch(token)):
            raise ValueError(f"{label} requires a hexadecimal value")
        target = int(token, 16)
    else:
        if not _STRICT_NUMBER_RX.fullmatch(token) or not math.isfinite(float(token)):
            raise ValueError(f"{label} requires a finite number")
        target = _parse_number(token)

    def passes(actual: Any) -> bool:
        if actual is None:
            return not required
        if isinstance(actual, list):
            return any(compare(item, target) for item in actual) == required
        if kind == "text":
            actual = str(actual).casefold() if ignore_case else str(actual)
        elif kind == "timestamp":
            actual = parse_timestamp(actual, unit)
            if actual is None:
                return not required
        elif not isinstance(actual, (int, float)):
            return not required
        return compare(actual, target) == required

    return passes


def _validate_enum_values(raw_values: Any, fname: str) -> dict[int, str] | None:
    if raw_values is None:
        return None
    if not isinstance(raw_values, dict):
        raise ValueError(f"binary rule {fname!r} values must be an object")
    if len(raw_values) > _MAX_ENUM_VALUES:
        raise ValueError(f"binary rule {fname!r} exceeds {_MAX_ENUM_VALUES} enum labels")
    mapping: dict[int, str] = {}
    for k, v in raw_values.items():
        if isinstance(k, bool) or not isinstance(v, str) or len(v) > _MAX_TEXT_LENGTH:
            raise ValueError(f"binary rule {fname!r} has an invalid enum label")
        try:
            key = int(k) if isinstance(k, int) else int(str(k).strip(), 0)
        except ValueError as exc:
            raise ValueError(f"binary rule {fname!r} enum key {k!r} must be an integer") from exc
        mapping[key] = v
    return mapping or None


def _validate_binary_rules(
    raw_binary: Any, used_names: set[str]
) -> list[tuple[str, int, struct.Struct, float, dict[int, str] | None]]:
    if raw_binary is None:
        return []
    if not isinstance(raw_binary, list):
        raise ValueError("binary must be a list")
    if len(raw_binary) > MAX_BINARY_RULES:
        raise ValueError(f"A maximum of {MAX_BINARY_RULES} binary rules is supported")
    compiled: list[tuple[str, int, struct.Struct, float, dict[int, str] | None]] = []
    for idx, item in enumerate(raw_binary, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"binary rule {idx} must be an object")
        fname = _validate_field_name(item.get("field_name"), f"binary rule {idx}", used_names)
        offset = item.get("offset")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError(f"binary rule {fname!r} offset must be a non-negative integer")
        kind = item.get("type")
        if not isinstance(kind, str) or kind not in BINARY_FORMATS:
            raise ValueError(f"Unsupported binary type for {fname!r}: {kind!r}")
        endian = item.get("endian", "big")
        if endian not in ("big", "little"):
            raise ValueError(f"Unsupported binary endian for {fname!r}: {endian!r}")
        scale = item.get("scale", 1)
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(float(scale)):
            raise ValueError(f"binary rule {fname!r} scale must be a finite number")
        values = _validate_enum_values(item.get("values"), fname)
        if values is not None:
            label_name = f"{fname}_label"
            if label_name in used_names:
                raise ValueError(f"Duplicate field_name: {label_name!r}")
            used_names.add(label_name)
        fmt_char, _ = BINARY_FORMATS[kind]
        prefix = ">" if endian == "big" else "<"
        compiled.append((fname, offset, struct.Struct(prefix + fmt_char), float(scale), values))
    return compiled


def _extract_payload_bytes(text: str, timeout: float) -> bytes | None:
    m = _PAYLOAD_HEX_JSON_RX.search(text, timeout=timeout)
    if m:
        raw = m.group(1)
    else:
        m = _PAYLOAD_HEX_TEXT_RX.search(text, timeout=timeout)
        if not m:
            return None
        raw = m.group(1)
    cleaned = regex.sub(r"[\s_:-]", "", raw)
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    if not cleaned or len(cleaned) % 2 != 0:
        return None
    try:
        return bytes.fromhex(cleaned)
    except ValueError:
        return None


def _someip_option(config: dict[str, Any]) -> Any:
    """Identity used for profile reuse; ``applied`` is a provenance marker, not identity."""
    someip = config.get("someip")
    if isinstance(someip, dict):
        return tuple(sorted((key, value) for key, value in someip.items() if key != "applied"))
    return someip


def extraction_options(config: dict[str, Any]) -> tuple:
    """Settings not encoded in the compiled regex and flags. Rule order determines column order."""
    if "epoch_fields" in config:
        return ('gnss', config.get('gnss_message'), config.get('clock'), config.get('subpackets'), config['epoch_fields'],
                config.get('field_rules') or [])
    return (
        config.get("mode", "guided"), config.get("unit", "auto"),
        (config.get("timestamp_field") or "").strip(), config.get("timeout", DEFAULT_TIMEOUT),
        config.get("field_rules") or [], config.get("binary") or [], _someip_option(config),
    )


def _validate_someip_filter(raw: Any) -> dict[str, Any] | None:
    """Validate a SOME/IP identity filter. ``layout_id`` alone is provenance only."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("someip must be an object")
    allowed = {"service_id", "method_id", "interface_version", "message_type", "layout_id", "applied"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"Unsupported someip key(s): {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    for key, low, high in (("service_id", 0, 0xFFFF), ("method_id", 0, 0xFFFF),
                           ("interface_version", 0, 0xFF), ("message_type", 0, 0xFF)):
        if key in raw:
            value = raw[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"someip {key} must be an integer from {low} to {high}")
            out[key] = value
    if "layout_id" in raw:
        if not isinstance(raw["layout_id"], str) or not raw["layout_id"]:
            raise ValueError("someip layout_id must be a non-empty string")
        out["layout_id"] = raw["layout_id"]
    return out or None


def _someip_matches(text: str, identity: dict[str, Any]) -> bool:
    """Match a decoded PCAP record against a SOME/IP identity filter.

    Only reassembled SOME/IP records carry a payload; SOME/IP-TP fragments and
    non-SOME/IP lines never match. The ACK/TP flag bits (0x60) are ignored so a
    layout's base message type matches every variant of that message.
    """
    try:
        row = json.loads(text)
    except ValueError:
        return False
    if not isinstance(row, dict) or row.get("protocol") != "SOME/IP":
        return False

    def number(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            try:
                return int(value, 16)
            except ValueError:
                return None
        return None

    if "service_id" in identity and number(row.get("service_id")) != identity["service_id"]:
        return False
    if "method_id" in identity and number(row.get("method_id")) != identity["method_id"]:
        return False
    if "interface_version" in identity:
        version = row.get("interface_version")
        if isinstance(version, bool) or not isinstance(version, int) or version != identity["interface_version"]:
            return False
    if "message_type" in identity:
        kind = number(row.get("message_type"))
        if kind is None or (kind & ~0x60) != identity["message_type"]:
            return False
    return True


class EpochColumns:
    """Filter typed observations before projecting the selected GNSS columns."""

    pattern = flags = ""

    def __init__(self, config: dict) -> None:
        self.columns = config['epoch_fields']
        self.gps_offset = None
        if config.get('clock') == 'itow' and 'gps_time_ms' in self.columns:
            from .ubx import WEEK_MS
            self.gps_offset = (config['ubx_clock']['week'] or 0) * WEEK_MS
        self.conditions = {}
        rules = config.get('field_rules', [])
        if not isinstance(rules, list) or len(rules) > _MAX_RULES:
            raise ValueError(f'field_rules must be a list of at most {_MAX_RULES} rules')
        for rule in rules:
            if not isinstance(rule, dict):
                raise ValueError('Each field rule must be an object')
            name = rule.get('field_name')
            if not isinstance(name, str) or (name != 'time' and name not in self.columns):
                raise ValueError(f'Condition field {name!r} must be an extracted column')
            if name in self.conditions:
                raise ValueError(f'Duplicate condition for {name!r}')
            kind = rule.get('value_type', 'number')
            if (name == 'time' and kind not in ('number', 'timestamp')) or (name != 'time' and kind not in ('text', 'number')):
                raise ValueError(f'Invalid field type for {name!r}')
            check = _field_condition(rule, kind, 's', ignore_case=True)
            if check:
                self.conditions[name] = check

    def __call__(self, text: str, *, dlt_clock: str | None = None) -> dict[str, Any] | None:
        return self.project(json.loads(text))

    def project(self, epoch: dict) -> dict[str, Any] | None:
        if self.gps_offset is not None and epoch['timestamp'] is not None:
            epoch['gps_time_ms'] = self.gps_offset + round(epoch['timestamp'] * 1000)
        for name, passes in self.conditions.items():
            if not passes(epoch.get('timestamp' if name == 'time' else name)):
                return None
        row = {"time": epoch["timestamp"]}
        for key in self.columns:
            row[key] = epoch.get(key)
        return row


class Matcher:
    """Compile a guided or advanced regex extraction config into a line callable."""

    def __init__(self, config: dict[str, Any]) -> None:
        if not isinstance(config, dict):
            raise ValueError("Matcher configuration must be a dict")

        mode = config.get("mode", "guided")
        if not isinstance(mode, str) or mode not in _VALID_MODES:
            raise ValueError(f"Unsupported matcher mode: {mode!r}")

        unit = config.get("unit", "auto")
        if not isinstance(unit, str) or unit not in VALID_UNITS:
            raise ValueError(f"Unsupported timestamp unit: {unit!r}")
        self._unit = unit

        timeout = config.get("timeout", DEFAULT_TIMEOUT)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(float(timeout)) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        self._timeout = float(timeout)

        used_names: set[str] = set()

        if mode == "guided":
            pattern, flags_str = self._build_guided(config, used_names)
        else:
            raw_regex = config.get("regex", "")
            if not isinstance(raw_regex, str):
                raise ValueError("regex must be a string")
            pattern = raw_regex if raw_regex else r"^.*$"
            flags_str = config.get("flags", "")

        flags_norm, flag_bits = _compile_flags(flags_str)
        try:
            compiled = regex.compile(pattern, flag_bits)
        except regex.error as exc:
            raise ValueError(f"Invalid regular expression: {exc}") from exc

        for gname in compiled.groupindex:
            if gname in RESERVED_FIELDS:
                raise ValueError(f"Capture group name {gname!r} is reserved")
            used_names.add(gname)

        binary = _validate_binary_rules(config.get("binary"), used_names)
        self._someip = _validate_someip_filter(config.get("someip"))
        ignore_case = bool(flag_bits & regex.IGNORECASE)
        self._binary = [(*entry, _field_condition(rule, "number", self._unit, ignore_case))
                        for entry, rule in zip(binary, config.get("binary") or [])]
        self._rx = compiled
        self.pattern: str = pattern
        self.flags: str = flags_norm

        self._list_groups, self._hex_groups, self._ts_groups, self._text_groups = _inspect_pattern_groups(pattern)

        ts_field = config.get("timestamp_field", "")
        if ts_field is None:
            ts_field = ""
        if not isinstance(ts_field, str):
            raise ValueError("timestamp_field must be a string")
        ts_field = ts_field.strip()
        if ts_field:
            if ts_field.startswith("$"):
                if not ts_field[1:].isdigit():
                    raise ValueError(f"Invalid timestamp_field: {ts_field!r}")
                idx = int(ts_field[1:])
                if idx < 1 or idx > compiled.groups:
                    raise ValueError(f"timestamp_field {ts_field!r} exceeds capture count {compiled.groups}")
            elif ts_field not in compiled.groupindex:
                raise ValueError(f"timestamp_field {ts_field!r} does not match any capture group")
        self._timestamp_field = ts_field

        # Build group index mapping: numbered unnamed groups become $N, named keep name.
        named_indices = {idx: name for name, idx in compiled.groupindex.items()}
        captures = {named_indices.get(idx, f"${idx}"): idx for idx in range(1, compiled.groups + 1)}
        conditions = {}
        rules = config.get("field_rules") or []
        if not isinstance(rules, list) or len(rules) > _MAX_RULES:
            raise ValueError(f"field_rules must be a list of at most {_MAX_RULES} rules")
        for rule in rules:
            if not isinstance(rule, dict):
                raise ValueError("Each field rule must be an object")
            if rule.get("condition") is None:
                continue
            name = rule.get("field_name")
            if not isinstance(name, str) or name.strip() not in captures:
                raise ValueError(f"Field {name!r} is not captured. Restore the capture or remove its condition.")
            kind = rule.get("value_type", "number")
            if not isinstance(kind, str) or kind not in _VALID_VALUE_TYPES:
                raise ValueError(f"Invalid field type for {name!r}")
            conditions[name.strip()] = _field_condition(rule, kind, self._unit, ignore_case)
        self._group_keys = [(idx, name, conditions.get(name)) for name, idx in captures.items()]

    def _build_guided(self, config: dict[str, Any], used_names: set[str]) -> tuple[str, str]:
        criteria = config.get("criteria") or []
        field_rules = config.get("field_rules") or []
        if not isinstance(criteria, list) or not isinstance(field_rules, list):
            raise ValueError("criteria and field_rules must be lists")
        if len(criteria) > _MAX_RULES or len(field_rules) > _MAX_RULES:
            raise ValueError(f"A maximum of {_MAX_RULES} criteria and field_rules is supported")

        criteria_mode = config.get("criteria_mode", "all")
        if not isinstance(criteria_mode, str) or criteria_mode not in _VALID_CRITERIA_MODES:
            raise ValueError(f"criteria_mode must be 'all' or 'any', got {criteria_mode!r}")

        crit_parts = [_criterion_assertion(item) for item in criteria]
        if not crit_parts:
            crit_prefix = ""
        elif criteria_mode == "all":
            crit_prefix = "".join(crit_parts)
        else:
            crit_prefix = "(?:" + "|".join(crit_parts) + ")"

        left_to_right = config.get("left_to_right", False)
        if not isinstance(left_to_right, bool):
            raise ValueError("left_to_right must be a boolean")

        field_parts: list[str] = []
        for idx, rule in enumerate(field_rules, start=1):
            if not isinstance(rule, dict):
                raise ValueError(f"field_rule {idx} must be an object")
            fname = _validate_field_name(rule.get("field_name"), f"field_rule {idx}", used_names)
            vtype = rule.get("value_type", "number")
            if not isinstance(vtype, str) or vtype not in _VALID_VALUE_TYPES:
                raise ValueError(f"Unsupported value_type for {fname!r}: {vtype!r}")
            field = _guided_field_pattern(rule, fname, vtype, left_to_right)
            # A missing column is a blank cell, not a line filter. Never backtrack out of a successful capture.
            field_parts.append(rf"(?:{field})?+" if left_to_right else rf"(?={field})?+")

        case_sensitive = config.get("case_sensitive", False)
        if not isinstance(case_sensitive, bool):
            raise ValueError("case_sensitive must be a boolean")
        flags = "" if case_sensitive else "i"
        pattern = "^" + crit_prefix + "".join(field_parts) + ".*$"
        return pattern, flags

    def __call__(self, text: str, *, dlt_clock: str | None = None) -> dict[str, Any] | None:
        if not isinstance(text, str):
            return None
        if self._someip and not _someip_matches(text, self._someip):
            return None
        try:
            m = self._rx.search(text, timeout=self._timeout)
        except TimeoutError as exc:
            raise ValueError("Regex matching timed out") from exc
        if m is None:
            return None

        out: dict[str, Any] = {}
        raw_groups: dict[str, str] = {}
        ts_group_raw: str | None = None

        for idx, key, passes in self._group_keys:
            raw = m.group(idx)
            if raw is None:
                if passes and not passes(None):
                    return None
                continue
            raw_groups[key] = raw
            if key in self._ts_groups and ts_group_raw is None:
                ts_group_raw = raw
            val = _coerce_value(
                raw,
                is_list=key in self._list_groups,
                is_hex=key in self._hex_groups,
                is_ts=key in self._ts_groups,
                is_text=key in self._text_groups,
            )
            if passes and not passes(val):
                return None
            if isinstance(val, list):
                for item_idx, item in enumerate(val):
                    out[f"{key}_{item_idx}"] = item
            else:
                out[key] = val

        if self._binary:
            payload = _extract_payload_bytes(text, self._timeout) or b""
            for fname, offset, st, scale, values, passes in self._binary:
                raw_val = None
                scaled = None
                if offset + st.size <= len(payload):
                    raw_val = st.unpack_from(payload, offset)[0]
                    if scale == 1.0 and isinstance(raw_val, int):
                        scaled = raw_val
                    else:
                        value = raw_val * scale
                        if math.isfinite(value):
                            scaled = int(value) if value.is_integer() and abs(value) < 1e15 else value
                if passes and not passes(scaled):
                    return None
                if scaled is not None:
                    out[fname] = scaled
                    if values is not None and isinstance(raw_val, int):
                        label = values.get(raw_val)
                        if label is not None:
                            out[f"{fname}_label"] = label

        dlt_info = json.loads(dlt_clock) if dlt_clock else None
        if self._timestamp_field:
            raw_ts = raw_groups.get(self._timestamp_field)
            ts_val = parse_timestamp(raw_ts, self._unit) if raw_ts is not None else None
        elif ts_group_raw is not None:
            ts_val = parse_timestamp(ts_group_raw, self._unit)
        elif dlt_info is not None:
            ts_val = dlt_info[2]
        else:
            try:
                ts_val = detect_timestamp(text, unit=self._unit, timeout=self._timeout)
            except TimeoutError as exc:
                raise ValueError("Timestamp detection timed out") from exc

        result: dict[str, Any] = {"time": ts_val}
        result.update(out)
        if dlt_info is not None:
            client_utc, ticks, _, lifecycle = dlt_info[:4]
            if client_utc is not None and "dlt_client_time" not in result:
                result["dlt_client_time"] = client_utc
            if ticks is not None and "dlt_monotonic_time" not in result:
                result["dlt_monotonic_time"] = ticks / 10000
            if lifecycle is not None and "dlt_lifecycle" not in result:
                result["dlt_lifecycle"] = lifecycle
        return result


def _classify_json_value(key: str, val: Any) -> tuple[str, str]:
    key_low = key.strip().lower()
    if isinstance(val, list) and val and all(
        isinstance(x, (int, float)) and not isinstance(x, bool) for x in val
    ):
        sample = ", ".join(str(x) for x in val)
        return "number_list", sample
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if key_low in _TS_KEY_NAMES:
            return "timestamp", str(val)
        return "number", str(val)
    if isinstance(val, str):
        s = val.strip()
        if key_low in _TS_KEY_NAMES and parse_timestamp(s) is not None:
            return "timestamp", s
        if _STRICT_HEX_PREFIX_RX.match(s):
            return "hex", s
        if key_low != "payload_hex" and _STRICT_NUMBER_RX.match(s):
            return "number", s
        if _STRICT_NUMBER_LIST_RX.match(s):
            return "number_list", s
        return "text", s
    return "text", str(val)


def _candidates_from_json(text: str) -> list[dict[str, Any]] | None:
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return None
    try:
        obj = json.loads(stripped)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None

    used: set[str] = set()
    rules: list[dict[str, Any]] = []
    for key, val in obj.items():
        if val is None or isinstance(val, (dict, bool)):
            continue
        if isinstance(val, list) and not (
            val and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val)
        ):
            continue
        vtype, sample = _classify_json_value(key, val)
        fname = sanitize_field_name(key, used)
        rules.append({
            "source_label": key,
            "field_name": fname,
            "value_type": vtype,
            "sample": sample,
        })
    return rules


def _classify_text_value(label: str, raw: str, sep: str) -> tuple[str, str] | None:
    unquoted, was_quoted = _unquote(raw)
    if was_quoted:
        if _STRICT_HEX_PREFIX_RX.match(unquoted):
            return "hex", unquoted
        if label.lower() != "payload_hex" and _STRICT_NUMBER_RX.match(unquoted):
            return "number", unquoted
        return "text", unquoted
    if label.lower() in _TS_KEY_NAMES and parse_timestamp(raw) is not None:
        return "timestamp", raw
    if regex.fullmatch(rf"{ISO_PATTERN}|{ANDROID_PATTERN}|{CLOCK_PATTERN}", raw) and parse_timestamp(raw) is not None:
        return "timestamp", raw
    if _STRICT_HEX_PREFIX_RX.match(raw):
        return "hex", raw
    if _STRICT_NUMBER_LIST_RX.match(raw):
        return "number_list", raw
    if _STRICT_NUMBER_RX.match(raw):
        return "number", raw
    if ":" in sep or "=" in sep:
        return "text", raw
    return None


def candidates(text: str) -> list[dict[str, Any]]:
    """Auto-detect candidate extraction rules with ``sample`` previews from a log line."""
    if not isinstance(text, str) or not text.strip():
        return []

    json_rules = _candidates_from_json(text)
    if json_rules is not None:
        return json_rules

    used: set[str] = set()
    entries: list[tuple[int, dict[str, Any]]] = []
    consumed_spans: list[tuple[int, int]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in consumed_spans)

    # 1. Detect unlabelled primary timestamp (skip if it belongs to a key=val pair).
    ts_found = detect_timestamp_match(text, timeout=DEFAULT_TIMEOUT)
    if ts_found is not None:
        _, ts_raw, (ts_s, ts_e) = ts_found
        before = text[:ts_s].rstrip(" \t[{(<\"'")
        if not before.endswith((":", "=")):
            fname = sanitize_field_name("timestamp", used)
            entries.append((ts_s, {
                "source_label": "",
                "field_name": fname,
                "value_type": "timestamp",
                "sample": ts_raw,
            }))
            consumed_spans.append((ts_s, ts_e))

    # 2. Detect labelled values (preserving repeated-label occurrences).
    label_counts: dict[str, int] = {}
    for m in _CANDIDATE_LABEL_RX.finditer(text, timeout=DEFAULT_TIMEOUT):
        if overlaps(m.start(), m.end()):
            continue
        label = m.group("label") or m.group("plabel")
        val = m.group("val") if m.group("val") is not None else m.group("val2")
        sep = m.group("sep") if m.group("sep") is not None else m.group("sep2")
        if m.group("plabel") and m.group("sep") is None:
            continue
        classified = _classify_text_value(label, val, sep)
        if classified is None:
            continue
        vtype, sample = classified
        key = label.lower()
        occ = label_counts.get(key, 0) + 1
        label_counts[key] = occ
        fname = sanitize_field_name(label, used)
        rule: dict[str, Any] = {
            "source_label": label,
            "field_name": fname,
            "value_type": vtype,
            "sample": sample,
        }
        if occ > 1:
            rule["occurrence"] = occ
        entries.append((m.start(), rule))
        consumed_spans.append((m.start(), m.end()))

    # 3. Detect unlabelled positional numbers (1-based ordinal across all numeric tokens).
    for ordinal, m in enumerate(_POS_TOKEN_RX.finditer(text, timeout=DEFAULT_TIMEOUT), start=1):
        if overlaps(m.start(), m.end()):
            continue
        fname = sanitize_field_name(f"col_{ordinal}", used)
        entries.append((m.start(), {
            "source_label": "",
            "field_name": fname,
            "value_type": "number",
            "position": ordinal,
            "sample": m.group(0),
        }))

    entries.sort(key=lambda item: item[0])
    return [rule for _, rule in entries]

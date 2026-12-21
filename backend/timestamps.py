"""Timestamp parsing and automatic detection for automotive logs."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import regex

VALID_UNITS = frozenset({"auto", "s", "ms", "us", "ns"})
_UNIT_SCALES = {"s": 1.0, "ms": 1e3, "us": 1e6, "ns": 1e9}

ISO_PATTERN = (
    r"\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}"
    r"(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?"
)
ANDROID_PATTERN = r"\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?"
CLOCK_PATTERN = r"\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?"
NUMBER_PATTERN = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
TIMESTAMP_CAPTURE_PATTERN = rf"{ISO_PATTERN}|{ANDROID_PATTERN}|{CLOCK_PATTERN}|{NUMBER_PATTERN}"

_ISO_RX = regex.compile(
    r"^(?P<Y>\d{4})[-/](?P<m>\d{2})[-/](?P<d>\d{2})[T ]"
    r"(?P<H>\d{2}):(?P<M>\d{2}):(?P<S>\d{2})"
    r"(?:[.,](?P<f>\d{1,9}))?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?$"
)
_ANDROID_RX = regex.compile(
    r"^(?P<m>\d{2})-(?P<d>\d{2})\s+(?P<H>\d{2}):(?P<M>\d{2}):(?P<S>\d{2})"
    r"(?:[.,](?P<f>\d{1,9}))?$"
)
_CLOCK_RX = regex.compile(
    r"^(?P<H>\d{2}):(?P<M>\d{2}):(?P<S>\d{2})(?:[.,](?P<f>\d{1,9}))?$"
)
_NUM_RX = regex.compile(rf"^{NUMBER_PATTERN}$")

_LABEL_KEY = (
    r"(?:timestamp|time_stamp|time_utc|time_sec|time_ms|time_us|time_ns|"
    r"epoch_ms|epoch_us|epoch_ns|epoch|utc_time|datetime|date_time|time|ts)"
)
_DETECT_ISO_RX = regex.compile(rf"(?<![0-9A-Za-z_])({ISO_PATTERN})(?![0-9A-Za-z_])")
_DETECT_ANDROID_RX = regex.compile(rf"(?<![0-9A-Za-z_/-])({ANDROID_PATTERN})(?![0-9A-Za-z_:])")
_DETECT_CLOCK_RX = regex.compile(rf"(?<![0-9A-Za-z_:-])({CLOCK_PATTERN})(?![0-9A-Za-z_:])")
_DETECT_LABELED_RX = regex.compile(
    rf'(?:(?<![A-Za-z0-9_])"{_LABEL_KEY}"\s*:\s*'
    rf"|(?<![A-Za-z0-9_]){_LABEL_KEY}(?![A-Za-z0-9_])\s*[:=]\s*)"
    rf'(?:[\[\{{\(<]\s*)?["\']?({TIMESTAMP_CAPTURE_PATTERN})["\']?(?:\s*[\]\}}\)>])?(?![0-9A-Za-z_])',
    regex.IGNORECASE,
)
_DETECT_LEADING_RX = regex.compile(
    rf"^\s*(?:[\[\(\{{]\s*)?(\d+(?:\.\d+)?)(?![A-Za-z0-9_:])(?:\s*[\]\)\}}])?(?=\s|$|[,\];\)\}}])"
)
_DETECT_EPOCH_RX = regex.compile(r"(?<![A-Za-z0-9_./:-])(\d{10,19}(?:\.\d+)?)(?![A-Za-z0-9_:])")

_EPOCH_2000 = datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp()


def _fraction(raw: str | None) -> float:
    return float(f"0.{raw}") if raw else 0.0


def _scale_numeric(raw: str, unit: str) -> float | None:
    if raw.lower().startswith(("0x", "+0x", "-0x")):
        return None
    if "." not in raw and "e" not in raw.lower():
        iv = int(raw)
        val = float(iv)
    else:
        iv = None
        val = float(raw)
    if not math.isfinite(val):
        return None
    if unit == "auto":
        av = abs(val)
        if av >= 1e17:
            return (iv / 1e9) if iv is not None else val / 1e9
        if av >= 1e14:
            return (iv / 1e6) if iv is not None else val / 1e6
        if av >= 1e11:
            return (iv / 1e3) if iv is not None else val / 1e3
        return val
    scale = _UNIT_SCALES[unit]
    return (iv / scale) if iv is not None else val / scale


def parse_timestamp(value: str | int | float, unit: str = "auto") -> float | None:
    """Convert a timestamp token or numeric value into seconds (float), or None."""
    if unit not in VALID_UNITS:
        raise ValueError(f"Unsupported timestamp unit: {unit!r}")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return None
        return _scale_numeric(str(value), unit)
    if not isinstance(value, str):
        return None

    s = value.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    if not s:
        return None

    m = _ISO_RX.match(s)
    if m:
        try:
            tz_str = m["tz"]
            if not tz_str or tz_str == "Z":
                tz = timezone.utc
            else:
                sign = 1 if tz_str[0] == "+" else -1
                digits = tz_str[1:].replace(":", "")
                tz = timezone(timedelta(hours=sign * int(digits[:2]), minutes=sign * int(digits[2:])))
            dt = datetime(
                int(m["Y"]), int(m["m"]), int(m["d"]),
                int(m["H"]), int(m["M"]), int(m["S"]),
                tzinfo=tz,
            )
        except ValueError:
            return None
        return dt.timestamp() + _fraction(m["f"])

    m = _ANDROID_RX.match(s)
    if m:
        try:
            dt = datetime(
                2000, int(m["m"]), int(m["d"]),
                int(m["H"]), int(m["M"]), int(m["S"]),
                tzinfo=timezone.utc,
            )
        except ValueError:
            return None
        return (dt.timestamp() - _EPOCH_2000) + _fraction(m["f"])

    m = _CLOCK_RX.match(s)
    if m:
        h, mi, se = int(m["H"]), int(m["M"]), int(m["S"])
        if h > 23 or mi > 59 or se > 59:
            return None
        return h * 3600 + mi * 60 + se + _fraction(m["f"])

    if _NUM_RX.match(s):
        return _scale_numeric(s, unit)

    return None


def detect_timestamp_match(
    text: str,
    unit: str = "auto",
    timeout: float | None = None,
) -> tuple[float, str, tuple[int, int]] | None:
    """Detect the primary timestamp on a log line.

    Returns ``(seconds, raw_token, (start, end))`` or ``None``.
    """
    if unit not in VALID_UNITS:
        raise ValueError(f"Unsupported timestamp unit: {unit!r}")
    for rx in (
        _DETECT_ISO_RX,
        _DETECT_ANDROID_RX,
        _DETECT_CLOCK_RX,
        _DETECT_LABELED_RX,
        _DETECT_LEADING_RX,
        _DETECT_EPOCH_RX,
    ):
        for m in rx.finditer(text, timeout=timeout):
            raw = m.group(1)
            sec = parse_timestamp(raw, unit)
            if sec is not None:
                return sec, raw, m.span(1)
    return None


def detect_timestamp(
    text: str,
    unit: str = "auto",
    timeout: float | None = None,
) -> float | None:
    """Auto-detect a timestamp in ``text`` and return seconds, or ``None``."""
    found = detect_timestamp_match(text, unit=unit, timeout=timeout)
    return found[0] if found is not None else None

"""Bounded text summary of an extracted profile, so the model reads numbers rather than pixels."""
from __future__ import annotations

import math
from collections import Counter
from typing import Any, Iterable

from ..numbers import is_finite_number
from ..stats import Moments

MAX_FIELDS = 24
MAX_CATEGORIES = 40
MAX_CHARS = 14_000
_RESERVED = {"line", "time", "text", "@id"}


def _value(value: Any, limit: int = 60) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.10g}"
    text = " ".join(str(value).split())
    return text[:limit] + "…" if len(text) > limit else text


def _time(value: Any) -> str:
    return f"{value:.3f}" if is_finite_number(value) else "?"


def summarize(rows: Iterable[dict[str, Any]], fields: list[str], max_samples: int, raw_text: bool) -> str:
    wanted = [field for field in dict.fromkeys(fields) if field not in _RESERVED][:MAX_FIELDS]
    inferred = not wanted
    numbers: dict[str, dict[str, Any]] = {}
    categories: dict[str, Counter] = {}
    samples: list[dict[str, Any]] = []
    stride, count = 1, 0
    first_time = last_time = previous = None
    gap, gap_at = 0.0, None

    for row in rows:
        if inferred and len(wanted) < MAX_FIELDS:
            wanted.extend([key for key in row if key not in _RESERVED and key not in wanted][:MAX_FIELDS - len(wanted)])
        time = row.get("time")
        if is_finite_number(time):
            first_time = time if first_time is None else min(first_time, time)
            last_time = time if last_time is None else max(last_time, time)
            if previous is not None and time - previous > gap:
                gap, gap_at = time - previous, previous
            previous = time
        for field in wanted:
            value = row.get(field)
            if is_finite_number(value):
                item = numbers.get(field)
                if item is None:
                    item = numbers[field] = {"moments": Moments(), "first": value, "min_at": time, "max_at": time}
                moments = item["moments"]
                if value < moments.minimum:
                    item["min_at"] = time
                if value > moments.maximum:
                    item["max_at"] = time
                moments.add(float(value))
                item["last"] = value
            elif value not in (None, ""):
                counter = categories.setdefault(field, Counter())
                key = _value(value)
                if key in counter or len(counter) < MAX_CATEGORIES:
                    counter[key] += 1
        # Keep an evenly spaced sample without knowing the row count in advance.
        if count % stride == 0:
            samples.append(row)
            if len(samples) >= 2 * max_samples:
                samples, stride = samples[::2], stride * 2
        count += 1

    if not count:
        return "No rows match this window."
    if len(samples) > max_samples:
        samples = samples[::math.ceil(len(samples) / max_samples)]

    lines = [f"Rows: {count}"]
    if first_time is not None:
        lines.append(f"Time: {_time(first_time)} to {_time(last_time)} s"
                     + (f"; largest gap {gap:.3f} s after t={_time(gap_at)}" if gap_at is not None else ""))
    if numbers:
        lines.append("\nfield | count | min (at t) | max (at t) | mean | std | first | last")
        for field, item in numbers.items():
            m = item["moments"]
            lines.append(
                f"{field} | {m.n} | {m.minimum:.10g} ({_time(item['min_at'])}) | {m.maximum:.10g} ({_time(item['max_at'])}) "
                f"| {m.mean:.10g} | {m.std:.6g} | {_value(item['first'])} | {_value(item['last'])}"
            )
    for field, counter in categories.items():
        values = ", ".join(f"{value!r} ×{n}" for value, n in counter.most_common(8))
        lines.append(f"{field} (text): {values}" + (" …" if len(counter) > 8 else ""))

    columns = [field for field in wanted if field in numbers or field in categories]
    show_text = raw_text or not columns
    header = ["line", "time", *columns, *(["log text"] if show_text else [])]
    lines.append(f"\nSampled rows ({len(samples)} of {count}):\n{' | '.join(header)}")
    size = sum(len(line) + 1 for line in lines)
    for row in samples:
        cells = [_value(row.get("line")), _time(row.get("time")), *(_value(row.get(field)) for field in columns)]
        if show_text:
            cells.append(_value(row.get("text"), 200))
        line = " | ".join(cells)
        size += len(line) + 1
        if size > MAX_CHARS:
            lines.append("[Sample truncated]")
            break
        lines.append(line)
    return "\n".join(lines)

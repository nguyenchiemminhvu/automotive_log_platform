"""Out-of-core external merge sort for arbitrarily large extracted log profiles.

Splits rows into bounded in-memory chunks, writes sorted run files on disk,
and performs a k-way heap merge so sorting never requires holding the entire
dataset in RAM.
"""
from __future__ import annotations

import heapq
import json
import math
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator

from . import config


def _extract_sort_value(row: dict[str, Any], sort_field: str) -> Any:
    if sort_field in ("line", "line_no"):
        return row.get("line", 0)
    if sort_field == "time":
        return row.get("time")
    if sort_field == "text":
        return row.get("text", "")
    return row.get(sort_field)


def _sort_key_tuple(value: Any, line_no: int, descending: bool) -> tuple:
    """Return a total-order comparable key with nulls always sorted last."""
    is_null = value is None or value == "" or (isinstance(value, float) and not math.isfinite(value))
    if is_null:
        return (1, 0, 0.0, "", line_no)

    if isinstance(value, bool):
        num = 1.0 if value else 0.0
        return (0, 0, -num if descending else num, "", line_no)

    if isinstance(value, (int, float)):
        num = float(value)
        return (0, 0, -num if descending else num, "", line_no)

    # Numeric strings sort numerically when possible.
    text = str(value).strip()
    try:
        num = float(text)
        if math.isfinite(num):
            return (0, 0, -num if descending else num, "", line_no)
    except ValueError:
        pass

    lowered = text.lower()
    if descending:
        # Invert code points for descending lexicographic order inside heapq.
        inv = tuple(-ord(ch) for ch in lowered) + (1,)
        return (0, 1, 0.0, inv, line_no)
    return (0, 1, 0.0, lowered, line_no)


def _read_run(path: Path) -> Iterator[tuple[tuple, dict[str, Any]]]:
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            item = json.loads(line)
            yield item


def external_merge_sort(
    rows: Iterator[dict[str, Any]],
    sort_field: str,
    descending: bool = False,
    chunk_size: int | None = None,
    tmp_dir: Path | None = None,
    check: Callable[[], None] | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream rows sorted by `sort_field` using external chunked merge sort."""
    limit = max(1, chunk_size or config.SORT_CHUNK_SIZE)
    base_tmp = tmp_dir or (config.DATA_DIR / "tmp")
    base_tmp.mkdir(parents=True, exist_ok=True)

    run_paths: list[Path] = []
    chunk: list[tuple[tuple, dict[str, Any]]] = []

    def flush_chunk() -> None:
        nonlocal chunk
        if not chunk:
            return
        chunk.sort(key=lambda pair: pair[0])
        fd, raw_path = tempfile.mkstemp(prefix="extsort_", suffix=".jsonl", dir=str(base_tmp))
        run_path = Path(raw_path)
        run_paths.append(run_path)
        with open(fd, "w", encoding="utf-8") as out:
            for _key, row in chunk:
                out.write(json.dumps(row, ensure_ascii=False))
                out.write("\n")
        chunk = []

    try:
        for idx, row in enumerate(rows):
            if check and (idx & 0x3FF) == 0:
                check()
            val = _extract_sort_value(row, sort_field)
            line_no = int(row.get("line", idx))
            key = _sort_key_tuple(val, line_no, descending)
            chunk.append((key, row))
            if len(chunk) >= limit:
                flush_chunk()

        # Fast path: single in-memory chunk when dataset fits in one chunk.
        if not run_paths:
            chunk.sort(key=lambda pair: pair[0])
            for _key, row in chunk:
                yield row
            return

        flush_chunk()

        # K-way heap merge over sorted run files on disk.
        handles = [path.open("r", encoding="utf-8") for path in run_paths]
        try:
            heap: list[tuple[tuple, int, dict[str, Any]]] = []
            for run_idx, fh in enumerate(handles):
                line = fh.readline()
                if line:
                    row = json.loads(line)
                    val = _extract_sort_value(row, sort_field)
                    key = _sort_key_tuple(val, int(row.get("line", 0)), descending)
                    heapq.heappush(heap, (key, run_idx, row))

            emitted = 0
            while heap:
                if check and (emitted & 0x3FF) == 0:
                    check()
                _key, run_idx, row = heapq.heappop(heap)
                yield row
                emitted += 1
                next_line = handles[run_idx].readline()
                if next_line:
                    next_row = json.loads(next_line)
                    next_val = _extract_sort_value(next_row, sort_field)
                    next_key = _sort_key_tuple(
                        next_val, int(next_row.get("line", 0)), descending
                    )
                    heapq.heappush(heap, (next_key, run_idx, next_row))
        finally:
            for fh in handles:
                fh.close()
    finally:
        for path in run_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

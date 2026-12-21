"""Source-order analysis of a filtered log stream. Times are seconds, intervals ms."""

import math
import sqlite3
import statistics
from collections.abc import Callable, Iterable

from . import analysis_defaults
from .sketches import sketch_report
from .stats import Moments, Points, Ranks, integer, number, option, statistics_report

_CHECK_STRIDE = 4096
_MAX_FAILURES = 200
_JITTER_THRESHOLDS_MS = (5, 17.5, 35)


def analyze(rows: Iterable[dict], count: int, config: dict, db: sqlite3.Connection,
            check: Callable[[], None]) -> dict:
    kind = config.get("kind")
    if kind not in ("statistics", "jitter", "sketch"):
        raise ValueError("Choose statistics, jitter or sketch analysis.")
    field = config.get("field") or ("time" if kind == "jitter" else None)
    if not isinstance(field, str) or not field:
        raise ValueError("Choose a field to analyze.")
    if not count:
        raise ValueError("No rows match this filter.")
    check()
    if kind == "sketch":
        return sketch_report(rows, count, field, config)

    # Keep sorting on disk and never commit the caller's transaction. A rollback
    # also discards the scratch table if extraction or analysis is cancelled.
    db.execute("SAVEPOINT log_analysis")
    try:
        if kind == "jitter":
            db.execute("CREATE TEMP TABLE jitter_samples (j REAL, nonzero INTEGER)")
            return _timing(rows, count, field, config, db, check)
        db.execute("CREATE TEMP TABLE stat_samples (value REAL, radius REAL)")
        return statistics_report(rows, count, field, config, db, check)
    finally:
        if db.in_transaction:  # SQLite may already have rolled back on interrupt.
            db.execute("ROLLBACK TO log_analysis")
            db.execute("RELEASE log_analysis")


def _jitter_stats(db, n, nonzero, check):
    def samples():
        for i, (jitter,) in enumerate(db.execute("SELECT j FROM temp.jitter_samples")):
            if i % _CHECK_STRIDE == 0:
                check()
            yield jitter

    mean = statistics.mean(samples())
    deviation = statistics.stdev(samples()) if n > 1 else None
    p95 = int(0.95 * (n - 1))
    ranks = Ranks(nonzero, (68, 95, 99.7)) if nonzero else None
    offset = 0
    sql = "SELECT abs(j), count(*), sum(nonzero) FROM temp.jitter_samples GROUP BY abs(j) ORDER BY abs(j)"
    for i, (value, total, moving) in enumerate(db.execute(sql)):
        if i % _CHECK_STRIDE == 0:
            check()
        if offset <= p95 < offset + total:
            lower = value
        offset += total
        if ranks and moving:
            ranks.add(value, moving)
    return mean, deviation, lower, ranks


def _timing(rows, count, field, config, db, check):
    period = option(config, "period", analysis_defaults.DEFAULT_ANALYSIS_PERIOD_MS)
    tolerance = option(config, "tolerance", analysis_defaults.DEFAULT_ANALYSIS_TOLERANCE_MS)
    debounce = option(config, "debounce", 0)
    if period <= 0 or tolerance < 0 or debounce < 0:
        raise ValueError("Period must be positive; tolerance and debounce cannot be negative (ms).")
    counter = config.get("counter", "")
    if not isinstance(counter, str):
        raise ValueError("Choose a counter field or leave it empty.")
    modulus = integer(config, "modulus", analysis_defaults.DEFAULT_JITTER_MODULUS, 2, 2**53) if counter else None
    previous = previous_line = last_counter = previous_lifecycle = None
    valid = samples = reboots = duplicates = reversals = gaps = drops = early = outside = 0
    wraps = jumps = repeated = resets = counter_drops = invalid = 0
    failures, failed = [], 0
    periods, absolute = Moments(), Moments()
    thresholds = dict.fromkeys(sorted({*_JITTER_THRESHOLDS_MS, tolerance}), 0)
    points = Points()
    smallest, largest = math.inf, -math.inf
    insert = db.cursor()
    for row in rows:
        line = row["line"]
        now = number(row.get(field))
        lifecycle = number(row.get("dlt_lifecycle"))
        rebooted = (
            now is not None
            and previous is not None
            and lifecycle is not None
            and previous_lifecycle is not None
            and lifecycle != previous_lifecycle
        )
        issues = []
        elapsed = jitter = None
        missed = 0
        if rebooted:
            reboots += 1
        if now is None:
            issues.append("Missing timestamp")
        elif previous is not None and not rebooted:
            elapsed = (now - previous) * 1000.0
            jitter = period - elapsed
            if not math.isfinite(jitter):
                raise ValueError(f"Timestamp interval at line {line} is too large.")
            magnitude = abs(jitter)
            # Binary epoch timestamps lose sub-microsecond precision. Allow one
            # timestamp ULP at inclusive boundaries, never round the samples.
            epsilon = max(math.ulp(now), math.ulp(previous)) * 1000 + math.ulp(elapsed)
            if magnitude > tolerance + epsilon:
                outside += 1
                issues.append("Outside tolerance")
            if elapsed == 0:
                duplicates += 1
                issues.append("Duplicate timestamp")
            elif elapsed < 0:
                reversals += 1
                issues.append("Out of order")
            elif elapsed + epsilon < debounce:
                early += 1
                issues.append("Debounce")
            if elapsed > 1.5 * period + epsilon:
                intervals = elapsed / period
                if not math.isfinite(intervals):
                    raise ValueError("Period is too small for these timestamps.")
                missed = math.floor(intervals + 0.5) - 1
                gaps += 1
                drops += missed
                issues.append("Drop gap")
            # Performance metrics exclude zero periods, unlike the signed
            # jitter script which measures every consecutive timestamp pair.
            if elapsed != 0:
                periods.add(elapsed)
                absolute.add(magnitude)
                for limit in thresholds:
                    if magnitude <= limit + epsilon:
                        thresholds[limit] += 1
            samples += 1
            smallest, largest = min(smallest, jitter), max(largest, jitter)
            insert.execute("INSERT INTO temp.jitter_samples VALUES (?,?)", (jitter, elapsed != 0))
            timestamp = number(row.get("time"))
            points.add(samples, jitter, row, time=now if timestamp is None else timestamp, period=elapsed)

        current = step = None
        if counter:
            value = number(row.get(counter))
            if value is None or not value.is_integer() or not 0 <= value < modulus:
                invalid += 1
                issues.append("Invalid counter")
            else:
                current = int(value)
                if last_counter is not None and not rebooted:
                    step = (current - last_counter) % modulus
                    if step == 0:
                        repeated += 1
                        issues.append("Repeated counter")
                    elif 2 * step > modulus:
                        # A large backward/reset discontinuity is not evidence
                        # of nearly an entire counter cycle of lost messages.
                        resets += 1
                        issues.append("Counter reversal or reset")
                    else:
                        wraps += current < last_counter
                        if step > 1:
                            jumps += 1
                            counter_drops += step - 1
                            issues.append("Counter jump")
        if issues:
            failed += 1
            if len(failures) < _MAX_FAILURES:
                failure = {"line": line, "previous line": previous_line, "time": now,
                           "period (ms)": elapsed, "jitter (ms)": jitter, "estimated drops": missed,
                           "issues": "; ".join(issues)}
                if "@id" in row:
                    failure["@id"] = row["@id"]
                if counter:
                    failure.update({"previous counter": last_counter, "counter": current, "step": step})
                failures.append(failure)
        last_counter = current
        if now is not None:
            valid += 1
            previous, previous_line, previous_lifecycle = now, line, lifecycle

    if samples < 1:
        raise ValueError(f"Jitter requires at least two numeric timestamps in seconds in '{field}'.")
    if counter and invalid == count:
        raise ValueError(f"No integer counters in '{counter}' between 0 and {modulus - 1}.")
    n = samples
    if not math.isfinite(periods.m2) or not math.isfinite(absolute.m2):
        raise ValueError("Time differences are too large for interval statistics.")
    mean, deviation, p95, ranks = _jitter_stats(db, n, periods.n, check)
    metrics = {
        "Samples": n, "Missing timestamps": count - valid, "Expected period (ms)": period,
        "Mean jitter (ms)": mean, "Std deviation (ms)": deviation,
        "Maximum jitter (ms)": largest, "Minimum jitter (ms)": smallest,
        "Max abs jitter (ms)": max(abs(smallest), abs(largest)), "P95 abs jitter (ms)": p95,
        "Tolerance (±ms)": tolerance, "Outside tolerance": outside,
        "Within tolerance (%)": 100 * (n - outside) / n,
        "Nonzero periods": periods.n, "Duplicate timestamps": duplicates, "Out of order": reversals,
        "Debounce (ms)": debounce, "Debounce violations": early,
        "Debounce violation rate (%)": 100 * early / (valid + gaps),
        "Drop gaps (>1.5 periods)": gaps, "Suspected gap rate (%)": 100 * gaps / (valid + gaps),
        "Estimated drops": drops, "Estimated loss (%)": 100 * drops / (valid + drops),
        "Failures": failed,
    }
    if reboots:
        metrics["Lifecycle transitions"] = reboots
    if counter:
        metrics.update({"Counter wraps": wraps, "Counter jumps": jumps,
                        "Counter jump rate (%)": 100 * jumps / (valid + gaps),
                        "Counter duplicates": repeated, "Counter reversals / resets": resets,
                        "Invalid counters": invalid, "Counter-estimated drops": counter_drops})
    tables = {f"Failures (first {_MAX_FAILURES})": failures} if failures else {}
    if ranks:
        metrics.update({"Mean period (ms)": periods.mean,
                        "Period std deviation (ms)": periods.std, "Min period (ms)": periods.minimum,
                        "Max period (ms)": periods.maximum})
        tables["Absolute jitter · nonzero periods (ms)"] = [{
            "mean": absolute.mean, "population std": absolute.std,
            **{f"P{p}": ranks.linear(p) for p in (68, 95, 99.7)},
        }]
        tables["Jitter thresholds · nonzero periods"] = [
            {"limit (±ms)": limit, "within": hits, "outside": periods.n - hits,
             "within (%)": 100 * hits / periods.n} for limit, hits in thresholds.items()
        ]
    sampled = points.rows("jitter")
    return {"metrics": metrics, "tables": tables, "plots": {
        "Jitter": {"x": "index", "ys": ["jitter"], "rows": sampled},
        "Periods": {"x": "index", "ys": ["period"], "rows": sampled},
    }}

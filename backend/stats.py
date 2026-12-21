"""Online moments and trends, with exact order statistics from SQLite's external sort."""

import math
import statistics
from bisect import bisect_right, insort
from collections import deque

from . import analysis_defaults

_CHECK_STRIDE = 4096
_MAX_FAILURES = 200


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def option(config, key, default):
    value = number(config.get(key, default))
    if value is None:
        raise ValueError(f"{key.capitalize()} must be a finite number.")
    return value


def integer(config, key, default, low, high):
    value = option(config, key, default)
    if not value.is_integer() or not low <= value <= high:
        raise ValueError(f"{key.capitalize()} must be an integer from {low} to {high}.")
    return int(value)


class Points:
    """First, last, and the two extrema of each source-order bucket."""

    def __init__(self):
        self.width, self.limit = 1, 2500
        self.bucket = -1
        self.points = []
        self.first = self.last = None

    def _emit(self):
        if self.minimum is self.maximum:
            self.points.append(self.minimum)
        else:
            self.points.extend(sorted((self.minimum, self.maximum)))

    def add(self, index, value, source, **extra):
        extra["line"] = source["line"]
        if "@id" in source:
            extra["@id"] = source["@id"]
        if extra.get("time") is None:
            extra.pop("time", None)
        if index > self.limit:
            # The filter count includes rows without this field. Only compact
            # when the *valid* samples outgrow the plot, retaining each peak.
            self._emit()
            old, self.points = self.points, []
            self.width = max(4, self.width * 2)
            self.limit = self.width * 1249  # reserve two endpoints
            self.bucket = -1
            for point in old:
                self._collect(point)
        self.last = (index, value, extra)
        if self.first is None:
            self.first = self.last
        self._collect(self.last)

    def _collect(self, point):
        index, value, _ = point
        bucket = (index - 1) // self.width
        if bucket != self.bucket:
            if self.bucket >= 0:
                self._emit()
            self.bucket = bucket
            self.minimum = self.maximum = point
        elif value < self.minimum[1]:
            self.minimum = point
        elif value >= self.maximum[1]:
            self.maximum = point

    def rows(self, key):
        self._emit()
        if self.first is not self.points[0]:
            self.points.insert(0, self.first)
        if self.last is not self.points[-1]:
            self.points.append(self.last)
        return [{"index": i, key: v, **extra} for i, v, extra in self.points]


class Moments:
    """Welford updates relative to a fixed origin (notably for epoch times)."""

    def __init__(self):
        self.n = 0
        self.origin = self.offset = self.m2 = 0.0
        self.minimum, self.maximum = math.inf, -math.inf

    def add(self, value):
        if not self.n:
            self.origin = value
        self.n += 1
        delta = (value - self.origin) - self.offset
        self.offset += delta / self.n
        self.m2 += delta * ((value - self.origin) - self.offset)
        self.minimum = min(self.minimum, value)
        self.maximum = max(self.maximum, value)
        return delta

    @property
    def mean(self):
        return self.origin + self.offset

    @property
    def std(self):
        return math.sqrt(self.m2 / self.n)


class Ranks:
    """Keep only requested order statistics as sorted runs pass by."""

    def __init__(self, count, percentages):
        self.positions = {}
        targets = set()
        for p in percentages:
            # Percentages are specified to one decimal; avoid crossing a rank
            # due to a rounded product, e.g. 0.68 * 100.
            per_mille = round(p * 10)
            lower, remainder = divmod(per_mille * (count - 1), 1000)
            nearest = max(0, (per_mille * count - 1) // 1000)
            upper = lower + bool(remainder)
            self.positions[p] = lower, upper, remainder / 1000, nearest
            targets.update((lower, upper, nearest))
        self.targets = sorted(targets, reverse=True)
        self.values = {}
        self.seen = 0

    def add(self, value, weight):
        self.seen += weight
        while self.targets and self.targets[-1] < self.seen:
            self.values[self.targets.pop()] = value

    def linear(self, p):
        lower, upper, fraction, _ = self.positions[p]
        start = self.values[lower]
        return start + fraction * (self.values[upper] - start)

    def nearest(self, p):
        return self.values[self.positions[p][3]]


class P2:
    """Jain & Chlamtac's five-marker streaming quantile estimator."""

    def __init__(self, p):
        self.q = []
        self.pos = [0, 1, 2, 3, 4]
        self.prob = (0, p / 2, p, (1 + p) / 2, 1)

    def add(self, value):
        q, pos = self.q, self.pos
        if len(q) < 5:
            insort(q, value)
            return
        k = bisect_right(q, value)
        if k == 0:
            q[0], k = value, 1
        elif k == 5:
            q[4], k = value, 4
        for i in range(k, 5):
            pos[i] += 1
        for i in (1, 2, 3):
            delta = self.prob[i] * pos[4] - pos[i]
            if abs(delta) < 1:
                continue
            direction = 1 if delta > 0 else -1
            if abs(pos[i + direction] - pos[i]) < 2:
                continue
            left, right = pos[i] - pos[i - 1], pos[i + 1] - pos[i]
            up = (q[i + 1] - q[i]) / right
            down = (q[i] - q[i - 1]) / left
            step = ((left + direction) * up + (right - direction) * down) / (left + right)
            prediction = q[i] + direction * step
            if not q[i - 1] < prediction < q[i + 1]:
                prediction = q[i] + (up if direction > 0 else -down)
            q[i] = prediction
            pos[i] += direction

    def estimate(self):
        if self.pos[4] == 4:
            return _quantile(self.q, self.prob[2])
        return self.q[2]


def _quantile(values, fraction):
    position = fraction * (len(values) - 1)
    lower = int(position)
    return values[lower] + (position - lower) * (values[math.ceil(position)] - values[lower])


def _density(groups, start, end, steps, h, n, check):
    rows = []
    for i in range(steps + 1):
        check()
        x = start + (end - start) * (i / steps)
        gaussian = uniform = triangle = epanechnikov = 0.0
        for value, weight in groups:
            u = abs((x - value) / h)
            gaussian += weight * math.exp(-0.5 * u * u)
            if u <= 1:
                uniform += weight * 0.5
                triangle += weight * (1 - u)
                epanechnikov += weight * 0.75 * (1 - u * u)
        scale = n * h
        rows.append({"value": x, "gaussian": gaussian / (scale * math.sqrt(math.tau)),
                     "uniform": uniform / scale, "triangular": triangle / scale,
                     "epanechnikov": epanechnikov / scale})
    return {"x": "value", "ys": ["gaussian", "triangular", "epanechnikov", "uniform"], "rows": rows}


def _distribution(db, moments, window, bins, metrics, tables, plots, check):
    n, low, high = moments.n, moments.minimum, moments.maximum
    std = moments.std
    percentages = (1, 5, 10, 25, 50, 68, 75, 90, 95, 99, 99.7)
    ranks = Ranks(n, percentages)
    if low == high:
        bins = 1
    width = (high - low) / bins
    counts, recent = [0] * bins, [0] * bins

    def bucket(v):
        return min(bins - 1, int((v - low) / width)) if width else 0

    for v in window:
        recent[bucket(v)] += 1
    best = distinct = 0
    skew = kurtosis = 0.0
    # Exact kernel input for small samples. For large streams merge runs
    # into a fine grid so evaluation does not take n * plot_width operations.
    kernels = {}
    sql = "SELECT value, count(*) FROM temp.stat_samples GROUP BY value ORDER BY value"
    for i, (value, weight) in enumerate(db.execute(sql)):
        if i % _CHECK_STRIDE == 0:
            check()
        distinct += 1
        ranks.add(value, weight)
        if weight > best:
            mode, best = value, weight
        counts[bucket(value)] += weight
        if std:
            z = ((value - moments.origin) - moments.offset) / std
            cube = z * z * z * weight
            skew += cube
            kurtosis += cube * z
            key = i if n <= 4096 else int(4096 * ((value - low) / (high - low)))
            old, size = kernels.get(key, (value, 0))
            kernels[key] = old + (value - old) * (weight / (weight + size)), weight + size
    metrics.update({"Distinct values": distinct, "Mode": mode, "Mode count": best,
                    "Median": ranks.linear(50), "P95": ranks.linear(95),
                    "Interquartile range": ranks.linear(75) - ranks.linear(25),
                    "Skewness": skew / n if std else None,
                    "Excess kurtosis": kurtosis / n - 3 if std else None})
    tables["Exact percentiles"] = [{"percentile": p, "linear": ranks.linear(p),
                                    "nearest rank": ranks.nearest(p)} for p in percentages]
    hist = [{"midpoint": low + (i + 0.5) * width, "count": counts[i], "recent": recent[i]}
            for i in range(bins)]
    plots["Histogram"] = {"x": "midpoint", "ys": ["count", "recent"], "rows": hist}
    if std:
        h = 1.06 * math.sqrt(moments.m2 / (n - 1)) * n ** -0.2
        metrics["KDE bandwidth"] = h
        metrics["KDE input"] = "Binned" if len(kernels) < distinct else "Exact"
        plots["Density"] = _density(kernels.values(), low, high, max(40, bins), h, n, check)
    return ranks


def _cep(db, count, ranks, paired, check):
    percentages = (50, 68, 90, 95, 99)
    if ranks is None:
        ranks = Ranks(count, percentages)
        sql = """SELECT coalesce(radius, abs(value)), count(*) FROM temp.stat_samples
                 WHERE radius IS NOT NULL OR ? GROUP BY 1 ORDER BY 1"""
        for i, (radius, weight) in enumerate(db.execute(sql, (not paired,))):
            if i % _CHECK_STRIDE == 0:
                check()
            ranks.add(radius, weight)
    return [{"containment (%)": p, "radius": ranks.linear(p), "nearest rank": ranks.nearest(p)}
            for p in percentages]


def statistics_report(rows, count, field, config, db, check):
    size = integer(config, "window", analysis_defaults.DEFAULT_STAT_WINDOW, 1, 100000)
    bins = integer(config, "bins", analysis_defaults.DEFAULT_STAT_BINS, 1, 250)
    alpha = option(config, "alpha", analysis_defaults.DEFAULT_STAT_ALPHA)
    if not 0 < alpha <= 1:
        raise ValueError("EWMA alpha must be greater than 0 and at most 1.")
    low = option(config, "low", None) if config.get("low") is not None else -math.inf
    high = option(config, "high", None) if config.get("high") is not None else math.inf
    if low > high:
        raise ValueError("Low threshold cannot exceed high threshold.")
    x = config.get("x") or "line"
    if not isinstance(x, str):
        raise ValueError("Choose a numeric regression field.")
    paired = x not in ("time", "line") and x != field
    moments, predictor, response = Moments(), Moments(), Moments()
    moving = Points()
    running_p95 = P2(0.95)
    window = deque()
    cross = total = ewma = variance = 0.0
    failures = []
    above = below = within = 0
    insert = db.cursor()
    for row in rows:
        value = number(row.get(field))
        if value is None:
            continue
        moments.add(value)
        running_p95.add(value)
        if value < low or value > high:
            below += value < low
            above += value > high
            if len(failures) < _MAX_FAILURES:
                failures.append({"line": row["line"], "time": row.get("time"), "value": value,
                                 "failure": "Below minimum" if value < low else "Above maximum"})
                if "@id" in row:
                    failures[-1]["@id"] = row["@id"]
        other = number(row.get(x))
        if other is not None:
            dx = predictor.add(other)
            dy = response.add(value)
            cross += dx * dy * ((predictor.n - 1) / predictor.n)
        # Scalar radii are derivable in SQL; only store a second value for
        # horizontal residuals. A missing component excludes that pair.
        radius = math.hypot(other, value) if paired and other is not None else None
        if high < math.inf:
            within += (radius is not None and radius <= high) if paired else abs(value) <= high
        insert.execute("INSERT INTO temp.stat_samples VALUES (?,?)", (value, radius))
        if moments.n == 1 or alpha == 1:
            ewma = value
        else:
            diff = value - ewma
            ewma += alpha * diff
            variance = (1 - alpha) * (variance + diff * alpha * diff)
        if len(window) == size:
            total -= window.popleft()
        window.append(value)
        total += value
        if not math.isfinite(total):
            raise ValueError("Moving window sum exceeds the numeric range.")
        if moments.n % size == 0:  # bound drift from repeated subtraction
            total = math.fsum(window)
        moving.add(moments.n, value, row, time=number(row.get("time")),
                   moving=total / len(window), ewma=ewma)

    n = moments.n
    if not n:
        raise ValueError(f"No finite numeric values in '{field}'.")
    if not all(map(math.isfinite, (moments.mean * n, moments.m2, predictor.m2, cross, variance))):
        raise ValueError("Values are too large for numeric statistics.")
    sample = moments.m2 / (n - 1) if n > 1 else None
    metrics = {
        "Samples": n, "Skipped rows": count - n, "Minimum": moments.minimum,
        "Maximum": moments.maximum, "Range": moments.maximum - moments.minimum,
        "Mean": moments.mean, "Sum": moments.mean * n, "RMS": math.hypot(moments.mean, moments.std),
        "Population variance": moments.m2 / n, "Population std deviation": moments.std,
        "Sample variance": sample, "Sample std deviation": math.sqrt(sample) if n > 1 else None,
        "P² P95 estimate": running_p95.estimate(), "EWMA": ewma,
        "EWMA variance": variance, "EWMA std deviation": math.sqrt(variance),
    }
    tables, plots = {}, {}
    if math.isfinite(low) or math.isfinite(high):
        metrics.update({"Below minimum": below, "Above maximum": above, "Failures": above + below,
                        "Within thresholds (%)": 100 * (n - above - below) / n})
        if failures:
            tables[f"Failures (first {_MAX_FAILURES})"] = failures
    plots["Moving statistics"] = {"x": "index", "ys": ["value", "moving", "ewma"],
                                  "rows": moving.rows("value")}
    check()
    ordered = sorted(window)
    tables["Latest window"] = [{
        "samples": len(window), "oldest": window[0], "newest": window[-1],
        "mean": math.fsum(window) / len(window), "std deviation": statistics.pstdev(window),
        "min": ordered[0], "median": _quantile(ordered, 0.5), "P95": _quantile(ordered, 0.95),
        "max": ordered[-1],
    }]
    pairs = predictor.n
    slope = cross / predictor.m2 if predictor.m2 else None
    correlation = cross / math.sqrt(predictor.m2) / math.sqrt(response.m2) if predictor.m2 and response.m2 else None
    if correlation is not None:
        correlation = max(-1.0, min(1.0, correlation))
    metrics.update({"Regression pairs": pairs, "Regression x": x, "Slope": slope,
                    "Intercept": response.mean - slope * predictor.mean if slope is not None else None,
                    "Pearson r": correlation, "R²": correlation * correlation if correlation is not None else None,
                    "Population covariance": cross / pairs if pairs else None,
                    "Sample covariance": cross / (pairs - 1) if pairs > 1 else None})
    ranks = _distribution(db, moments, window, bins, metrics, tables, plots, check)
    radial_count = pairs if paired else n
    if radial_count:
        if paired or moments.minimum < 0:
            ranks = None
        metrics["CEP radius"] = f"hypot({x}, {field})" if paired else f"abs({field})"
        tables["Circular error probable"] = _cep(db, radial_count, ranks, paired, check)
        if math.isfinite(high) and high >= 0:
            metrics["Within radius ≤ high (%)"] = 100 * within / radial_count
    return {"metrics": metrics, "tables": tables, "plots": plots}

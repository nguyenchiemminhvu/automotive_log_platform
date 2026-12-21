"""Fixed-memory frequency, membership, cardinality, and quantile sketches."""

import heapq
import math
import struct
from array import array
from bisect import bisect_right
from hashlib import blake2b

from . import analysis_defaults
from .stats import integer, number


def _hash(text):
    # Use disjoint bits of one stable digest, not process-randomized hash().
    return struct.unpack("<QQIIII", blake2b(text.encode(), digest_size=32).digest())


class HyperLogLog:
    precision = 14

    def __init__(self):
        self.registers = bytearray(1 << self.precision)

    def add(self, key):
        bucket = key & (len(self.registers) - 1)
        rank = 65 - self.precision - (key >> self.precision).bit_length()
        if rank > self.registers[bucket]:
            self.registers[bucket] = rank

    def estimate(self):
        m = len(self.registers)
        raw = 0.7213 / (1 + 1.079 / m) * m * m / sum(2.0 ** -r for r in self.registers)
        empty = self.registers.count(0)
        return round(m * math.log(m / empty) if empty and raw <= 2.5 * m else raw)


class Bloom:
    hashes = 7

    def __init__(self):
        self.bits = bytearray(1 << 20)
        self.set_bits = 0

    def visit(self, first, second, insert=False):
        found = True
        mask = len(self.bits) * 8 - 1
        for _ in range(self.hashes):
            index, bit = divmod(first & mask, 8)
            flag = 1 << bit
            if not self.bits[index] & flag:
                if not insert:
                    return False
                self.bits[index] |= flag
                self.set_bits += 1
                found = False
            first += second | 1
        return found


class Cuckoo:
    """Four-slot buckets; failed relocations never discard an existing key."""

    def __init__(self, expected):
        buckets = 1 << min(18, max(4, ((expected - 1) // 3).bit_length()))
        self.mask = buckets - 1
        self.slots = array("H", [0]) * (4 * buckets)
        self.used = self.skipped = 0

    def _other(self, bucket, fingerprint):
        return bucket ^ ((fingerprint * 0x5BD1E995 & self.mask) or 1)

    def visit(self, key, insert=False):
        first, fingerprint = key & self.mask, (key >> 48) or 1
        second = self._other(first, fingerprint)
        empty = None
        for bucket in (first, second):
            for index in range(4 * bucket, 4 * bucket + 4):
                stored = self.slots[index]
                if stored == fingerprint:
                    return True
                if not stored and empty is None:
                    empty = index
        if not insert:
            return False
        if empty is not None:
            self.slots[empty] = fingerprint
            self.used += 1
            return False
        if self.used < 0.95 * len(self.slots):
            moves = []
            bucket = first
            for kick in range(64):
                index = bucket * 4 + ((key + kick) & 3)
                moves.append((index, self.slots[index]))
                fingerprint, self.slots[index] = self.slots[index], fingerprint
                bucket = self._other(bucket, fingerprint)
                for slot in range(4 * bucket, 4 * bucket + 4):
                    if not self.slots[slot]:
                        self.slots[slot] = fingerprint
                        self.used += 1
                        return False
            for index, old in reversed(moves):
                self.slots[index] = old
        self.skipped += 1
        return False


class CountMin:
    width = 8192

    def __init__(self):
        self.rows = [array("Q", [0]) * self.width for _ in range(4)]

    def add(self, key):
        for row, code in zip(self.rows, key[2:]):
            row[code % self.width] += 1

    def estimate(self, key):
        return min(row[code % self.width] for row, code in zip(self.rows, key[2:]))


class SpaceSaving:
    """Track more heavy-hitter candidates than displayed. Bound stale heap entries."""

    def __init__(self, k):
        self.capacity = max(64, 4 * k)
        self.candidates = {}
        self.heap = []

    def add(self, key, text):
        current = self.candidates.get(key)
        if current:
            count, error, label = current
        else:
            count = 0
            if len(self.candidates) == self.capacity:
                while True:
                    count, victim = heapq.heappop(self.heap)
                    if victim in self.candidates and self.candidates[victim][0] == count:
                        del self.candidates[victim]
                        break
            error = count
            label = text if len(text) <= 160 else text[:144] + f"… #{key[0] & 0xffffffff:08x}"
        self.candidates[key] = count + 1, error, label
        heapq.heappush(self.heap, (count + 1, key))
        if len(self.heap) > 2 * self.capacity:
            self.heap = [(entry[0], k) for k, entry in self.candidates.items()]
            heapq.heapify(self.heap)

    def top(self, k, cms):
        keys = sorted(self.candidates, key=lambda key: (-self.candidates[key][0], self.candidates[key][2]))
        rows = []
        for key in keys[:k]:
            count, error, label = self.candidates[key]
            rows.append({"value": label, "estimate": count, "guaranteed": count - error,
                         "max error": error, "Count-Min": cms.estimate(key)})
        return rows


def _blend(left, right, fraction):
    # Opposite signs can overflow the difference even though a convex
    # combination of two finite observations is itself finite.
    if left < 0 < right:
        return left * (1 - fraction) + right * fraction
    return left + (right - left) * fraction


class TDigest:
    """Merging t-digest with the arcsine (k1) scale and exact endpoints."""

    capacity = 256

    def __init__(self):
        self.entries = []
        self.n = 0
        self.minimum, self.maximum = math.inf, -math.inf

    def add(self, value):
        self.n += 1
        self.minimum = min(value, self.minimum)
        self.maximum = max(value, self.maximum)
        self.entries.append((value, 1))
        if len(self.entries) == 1024:
            self.compress()

    def compress(self):
        merged = []
        before = 0
        limit = 0
        self.entries.sort()
        for value, weight in self.entries:
            if not merged or (before + merged[-1][1] + weight > limit and len(merged) < self.capacity):
                if merged:
                    before += merged[-1][1]
                angle = math.asin(2 * before / self.n - 1) + math.tau / (self.capacity - 1)
                limit = self.n * (math.sin(min(math.pi / 2, angle)) + 1) / 2
                merged.append((value, weight))
            else:
                mean, size = merged[-1]
                mean = _blend(mean, value, weight / (size + weight))
                merged[-1] = mean, size + weight
        self.entries = merged

    def report(self, metrics, plots, probe):
        self.compress()
        values, ranks = [self.minimum], [0.0]
        before = 0
        for mean, size in self.entries:
            values.append(mean)
            ranks.append(before + size / 2)
            before += size
        values.append(self.maximum)
        ranks.append(self.n)

        def interpolate(x, xs, ys):
            i = bisect_right(xs, x)
            if not i or i == len(xs):
                return ys[0] if not i else ys[-1]
            left, right = xs[i - 1], xs[i]
            if not math.isfinite(right - left):
                left, x, right = left / 2, x / 2, right / 2
            return _blend(ys[i - 1], ys[i], (x - left) / (right - left))

        points = [{"percentile": p, "value": interpolate(self.n * p / 100, ranks, values)} for p in range(101)]
        plots["t-digest percentiles"] = {"x": "percentile", "ys": ["value"], "rows": points}
        metrics.update({f"t-digest P{p}": points[p]["value"] for p in (0, 50, 68, 90, 95, 99, 100)})
        if probe is not None:
            metrics["t-digest CDF at probe (%)"] = 100 * interpolate(probe, values, ranks) / self.n


def sketch_report(rows, count, field, config):
    k = integer(config, "k", analysis_defaults.DEFAULT_SKETCH_K, 1, 100)
    probe = config.get("probe", "")
    if not isinstance(probe, str):
        raise ValueError("Probe must be text.")
    hll, bloom, cuckoo = HyperLogLog(), Bloom(), Cuckoo(count)
    cms, top, digest = CountMin(), SpaceSaving(k), TDigest()
    seen = repeats = 0
    for row in rows:
        raw = row.get(field)
        if raw is None or raw == "":
            continue
        text = str(raw)
        key = _hash(text)
        seen += 1
        hll.add(key[0])
        repeats += bloom.visit(key[0], key[1], insert=True)
        cuckoo.visit(key[1], insert=True)
        cms.add(key)
        top.add(key, text)
        value = number(raw)
        if value is not None:
            digest.add(value)
    if not seen:
        raise ValueError(f"No values in '{field}' to summarize.")
    occupancy = bloom.set_bits / (8 * len(bloom.bits))
    metrics = {
        "Samples": seen, "Skipped rows": count - seen,
        "HyperLogLog distinct estimate": hll.estimate(),
        "HyperLogLog relative std error (%)": 104 / math.sqrt(len(hll.registers)),
        "Bloom probable repeats": repeats, "Bloom fill (%)": occupancy * 100,
        "Bloom estimated false positives (%)": occupancy ** bloom.hashes * 100,
        "Cuckoo fill (%)": 100 * cuckoo.used / len(cuckoo.slots),
        "Cuckoo skipped inserts": cuckoo.skipped,
        "Count-Min error bound (98% confidence)": math.ceil(math.e * seen / cms.width),
        "t-digest numeric samples": digest.n,
    }
    if probe:
        key = _hash(probe)
        metrics["Count-Min probe frequency"] = cms.estimate(key)
        metrics["Bloom probe"] = "Possibly present" if bloom.visit(key[0], key[1]) else "Absent"
        if cuckoo.visit(key[1]):
            metrics["Cuckoo probe"] = "Possibly present"
        else:
            metrics["Cuckoo probe"] = "Inconclusive (capacity)" if cuckoo.skipped else "Absent"
    plots = {}
    if digest.n:
        digest.report(metrics, plots, number(probe))
    return {"metrics": metrics, "tables": {"Top K · Space-Saving": top.top(k, cms)}, "plots": plots}

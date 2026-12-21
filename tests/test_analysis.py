import json
import math
import sqlite3
import statistics
import unittest

from backend.analysis import analyze


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("PRAGMA temp_store = FILE")
        self.addCleanup(self.db.close)

    def report(self, rows, kind="statistics", field="value", **config):
        source = ({"line": i * 10, "time": None, **row} for i, row in enumerate(rows, 1))
        result = analyze(source, len(rows), dict(kind=kind, field=field, **config), self.db, lambda: None)
        json.dumps(result, allow_nan=False)
        return result

    def test_reference_jitter_signed_and_lower_percentile(self):
        times = [37.5190, 38.5190, 39.5187, 40.5190, 41.5190, 42.5189, 43.5191, 44.5190]
        js = [1000 - (b - a) * 1000 for a, b in zip(times, times[1:])]
        result = self.report([{"time": t} for t in times], "jitter", "time")
        m = result["metrics"]
        self.assertEqual(m["Mean jitter (ms)"], statistics.mean(js))
        self.assertEqual(m["Std deviation (ms)"], statistics.stdev(js))
        self.assertEqual(m["Maximum jitter (ms)"], max(js))
        self.assertEqual(m["Minimum jitter (ms)"], min(js))
        self.assertEqual(m["Max abs jitter (ms)"], max(map(abs, js)))
        self.assertEqual(m["P95 abs jitter (ms)"], sorted(map(abs, js))[int(0.95 * (len(js) - 1))])
        plot = result["plots"]["Jitter"]
        self.assertEqual([(r[plot["x"]], r["jitter"], r["time"]) for r in plot["rows"]],
                         [(i, j, times[i]) for i, j in enumerate(js, 1)])

    def test_order_debounce_gaps_and_modular_counters(self):
        rows = [{"time": t, "seq": seq} for t, seq in zip(
            [0, 1, 1, 0.5, 0.625, 4.625, 5.625], [14, 15, 0, 0, 3, 2, 5])]
        result = self.report(rows, "jitter", "time", counter="seq", modulus=16, debounce=200)
        m = result["metrics"]
        self.assertEqual(m["Samples"], 6)
        self.assertEqual(m["Nonzero periods"], 5)
        self.assertEqual(m["Duplicate timestamps"], 1)
        self.assertEqual(m["Out of order"], 1)
        self.assertEqual(m["Debounce violations"], 1)
        self.assertEqual(m["Estimated drops"], 3)
        self.assertEqual(m["Suspected gap rate (%)"], 12.5)
        self.assertEqual(m["Counter wraps"], 1)
        self.assertEqual(m["Counter duplicates"], 1)
        self.assertEqual(m["Counter jumps"], 2)
        self.assertEqual(m["Counter-estimated drops"], 4)
        self.assertEqual(m["Counter reversals / resets"], 1)
        self.assertEqual(m["P95 abs jitter (ms)"], 1500)
        absolute = result["tables"]["Absolute jitter · nonzero periods (ms)"][0]
        self.assertAlmostEqual(absolute["P95"], 2700)
        failures = result["tables"]["Failures (first 200)"]
        self.assertEqual([r["line"] for r in failures], [30, 40, 50, 60, 70])
        self.assertEqual(failures[2]["previous counter"], 0)
        self.assertEqual(failures[2]["step"], 3)
        self.assertIn("Debounce", failures[2]["issues"])

    def test_timing_boundaries_missing_and_single_interval(self):
        result = self.report([{"value": t} for t in (0, None, 1.5, 2.5)], "jitter",
                             tolerance=500, debounce=1000)
        m = result["metrics"]
        self.assertEqual(m["Missing timestamps"], 1)
        self.assertEqual(m["Outside tolerance"], 0)
        self.assertEqual(m["Debounce violations"], 0)
        self.assertEqual(m["Estimated drops"], 0)
        self.assertEqual(m["P95 abs jitter (ms)"], 0)
        dup = self.report([{"value": 0}, {"value": 0}], "jitter", period=250)
        self.assertIsNone(dup["metrics"]["Std deviation (ms)"])
        self.assertEqual(dup["metrics"]["Mean jitter (ms)"], 250)

    def test_plot_decimation_does_not_change_exact_results_or_hide_extremes(self):
        times = list(range(6021))
        times[2929] += 101
        rows = [{"time": t} for t in times]
        result = self.report(rows, "jitter", "time")
        m, sample = result["metrics"], result["plots"]["Jitter"]["rows"]
        self.assertLessEqual(len(sample), 2500)
        self.assertEqual((sample[0]["index"], sample[-1]["index"]), (1, 6020))
        self.assertEqual({r["jitter"] for r in sample}, {0, -101000, 101000})
        self.assertEqual(m["Samples"], 6020)
        self.assertEqual(m["Std deviation (ms)"], statistics.stdev([0] * 6018 + [101000, -101000]))

    def test_sparse_stream_preserves_every_usable_observation(self):
        rows = [{}] * 30000 + [{"value": t} for t in range(10)]
        moving = self.report(rows)["plots"]["Moving statistics"]["rows"]
        self.assertEqual([p["value"] for p in moving], list(range(10)))
        jitter = self.report(rows, "jitter")["plots"]["Jitter"]["rows"]
        self.assertEqual([p["time"] for p in jitter], list(range(1, 10)))
        self.assertEqual(jitter[0]["line"], 300020)

    def test_numeric_overflow_reports_invalid_input_not_invalid_json(self):
        with self.assertRaisesRegex(ValueError, "numeric range"):
            self.report([{"value": 1e308}, {"value": 1e308}])
        with self.assertRaisesRegex(ValueError, "too large"):
            self.report([{"value": t} for t in [0, 1e200, 0]], "jitter")

    def test_exact_distribution_window_smoothing_and_regression(self):
        rows = [{"value": str(i), "time": 1_700_000_000 + (i - 1) / 2} for i in range(1, 6)]
        result = self.report(rows, x="time", alpha=0.5, window=3, bins=2, low=2, high=4)
        m = result["metrics"]
        self.assertAlmostEqual(m["Mean"], 3)
        self.assertAlmostEqual(m["Population variance"], 2)
        self.assertAlmostEqual(m["Sample variance"], 2.5)
        self.assertAlmostEqual(m["Excess kurtosis"], -1.3)
        self.assertAlmostEqual(m["P95"], 4.8)
        self.assertAlmostEqual(m["P² P95 estimate"], 4.8)
        self.assertAlmostEqual(m["Slope"], 2)
        self.assertAlmostEqual(m["Intercept"], -3_399_999_999)
        self.assertAlmostEqual(m["Pearson r"], 1)
        self.assertEqual(m["EWMA"], 4.0625)
        self.assertEqual([r["line"] for r in result["tables"]["Failures (first 200)"]], [10, 50])
        self.assertEqual(result["tables"]["Latest window"][0]["median"], 4)
        self.assertEqual([r["moving"] for r in result["plots"]["Moving statistics"]["rows"]],
                         [1, 1.5, 2, 3, 4])
        histogram = result["plots"]["Histogram"]["rows"]
        self.assertEqual([(r["count"], r["recent"]) for r in histogram], [(2, 0), (3, 3)])
        density = result["plots"]["Density"]["rows"][0]
        h = 1.06 * math.sqrt(2.5) * 5 ** -0.2
        self.assertAlmostEqual(density["gaussian"],
                               sum(math.exp(-0.5 * (i / h) ** 2) for i in range(5)) / (5 * h * math.sqrt(math.tau)))

    def test_paired_residuals_and_incomplete_rows(self):
        rows = [{"value": y, "east": x} for x, y in [(3, 4), (0, 2), (8, 6), (None, 100), (1, "nan")]]
        result = self.report(rows, x="east", high=5)
        self.assertEqual(result["metrics"]["Samples"], 4)
        self.assertEqual(result["metrics"]["Regression pairs"], 3)
        self.assertAlmostEqual(result["metrics"]["Within radius ≤ high (%)"], 200 / 3)
        radii = result["tables"]["Circular error probable"]
        self.assertEqual(radii[0]["radius"], 5)
        self.assertAlmostEqual(radii[3]["radius"], 9.5)
        self.assertEqual(radii[3]["nearest rank"], 10)

    def test_constant_singleton_and_tied_mode(self):
        lone = self.report([{"value": -2}])
        self.assertIsNone(lone["metrics"]["Sample variance"])
        self.assertIsNone(lone["metrics"]["Slope"])
        self.assertEqual(lone["tables"]["Circular error probable"][0]["radius"], 2)
        self.assertEqual(lone["plots"]["Histogram"]["rows"][0]["count"], 1)
        tied = self.report([{"value": i} for i in (2, -2, -2, 2)])
        self.assertEqual(tied["metrics"]["Mode"], -2)
        self.assertEqual(tied["metrics"]["Median"], 0)

    def test_sketches_text_membership_and_heavy_hitters_after_eviction(self):
        values = ["fault"] * 150 + [f"id{i}" for i in range(400)] + ["fault"] * 10
        result = self.report([{"value": v} for v in values], "sketch", probe="fault", k=2)
        m = result["metrics"]
        self.assertEqual(m["Bloom probe"], "Possibly present")
        self.assertEqual(m["Cuckoo probe"], "Possibly present")
        self.assertGreaterEqual(m["Count-Min probe frequency"], 160)
        self.assertAlmostEqual(m["HyperLogLog distinct estimate"], 401, delta=15)
        top = result["tables"]["Top K · Space-Saving"][0]
        self.assertEqual(top["value"], "fault")
        self.assertLessEqual(top["guaranteed"], 160)
        self.assertGreaterEqual(top["estimate"], 160)
        self.assertEqual(m["t-digest numeric samples"], 0)
        absent = self.report([{"value": "ok"}], "sketch", probe="fault")["metrics"]
        self.assertEqual(absent["Bloom probe"], "Absent")
        self.assertEqual(absent["Cuckoo probe"], "Absent")

    def test_digest_interpolation_with_extreme_opposite_signs(self):
        result = self.report([{"value": -1e308}, {"value": 1e308}], "sketch", probe="0")
        self.assertEqual(result["metrics"]["t-digest P50"], 0)
        self.assertEqual(result["metrics"]["t-digest CDF at probe (%)"], 50)

    def test_compressed_numeric_digest_and_streaming_percentile(self):
        values = [{"value": i} for i in range(1, 6001)]
        result = self.report(values, "sketch", probe="3000")
        m = result["metrics"]
        self.assertEqual(m["t-digest P0"], 1)
        self.assertEqual(m["t-digest P100"], 6000)
        self.assertAlmostEqual(m["t-digest P50"], 3000.5, delta=10)
        self.assertAlmostEqual(m["t-digest P99"], 5940, delta=5)
        self.assertAlmostEqual(m["t-digest CDF at probe (%)"], 50, delta=0.25)
        exact = self.report(values, high=0)
        self.assertAlmostEqual(exact["metrics"]["P95"], 5700.05)
        self.assertAlmostEqual(exact["metrics"]["P² P95 estimate"], 5700, delta=3)
        self.assertEqual(exact["metrics"]["Failures"], 6000)
        self.assertEqual(len(exact["tables"]["Failures (first 200)"]), 200)

    def test_invalid_config_and_empty_data(self):
        for options in ({"alpha": 0}, {"window": 0}, {"low": 2, "high": 1}, {"bins": 1.5},
                        {"kind": "jitter", "period": 0}, {"kind": "sketch", "k": -1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.report([{"value": 1}, {"value": 2}], **options)
        with self.assertRaisesRegex(ValueError, "numeric"):
            self.report([{"value": "inf"}, {"value": "n/a"}])
        with self.assertRaisesRegex(ValueError, "two"):
            self.report([{"value": 1}], "jitter")

    def test_cancelled_sort_preserves_callers_transaction_and_reuse(self):
        self.db.execute("CREATE TABLE notes (text)")
        self.db.execute("INSERT INTO notes VALUES ('unsaved')")
        calls = 0

        def cancel():
            nonlocal calls
            calls += 1
            if calls > 1:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            analyze(iter([{"line": 1, "time": 1}, {"line": 2, "time": 2}]), 2,
                    {"kind": "jitter", "field": "time"}, self.db, cancel)
        result = self.report([{"time": 3}, {"time": 4}], "jitter", "time")
        self.assertEqual(result["metrics"]["Samples"], 1)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT * FROM notes").fetchall(), [("unsaved",)])

    def test_jitter_skips_dlt_lifecycle_transitions(self):
        rows = [
            {"time": 10.0, "dlt_lifecycle": 1, "seq": 1},
            {"time": 11.0, "dlt_lifecycle": 1, "seq": 2},
            {"time": 12.0, "dlt_lifecycle": 1, "seq": 3},
            # Reboot: axis offset is 12.0001 + 0.5, counter resets to 0.
            {"time": 12.5001, "dlt_lifecycle": 2, "seq": 0},
            {"time": 13.5001, "dlt_lifecycle": 2, "seq": 1},
            {"time": 14.5001, "dlt_lifecycle": 2, "seq": 2},
        ]
        result = self.report(rows, "jitter", "time", period=1000, tolerance=5, counter="seq", modulus=256)
        metrics = result["metrics"]
        self.assertEqual(metrics["Samples"], 4)
        self.assertEqual(metrics["Lifecycle transitions"], 1)
        self.assertEqual(metrics["Failures"], 0)
        self.assertEqual(metrics["Drop gaps (>1.5 periods)"], 0)
        self.assertEqual(metrics["Counter reversals / resets"], 0)
        self.assertAlmostEqual(metrics["Mean period (ms)"], 1000.0, places=4)

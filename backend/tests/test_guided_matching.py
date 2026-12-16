import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.processing import match_record
from app.parsers import iter_dlt


class GuidedMatchingTests(unittest.TestCase):
    def test_simple_contains_creates_presence_event(self):
        rx = re.compile(r"GNSS\ shutdown", re.I)
        self.assertEqual(match_record(rx, "[GNSS] GNSS shutdown requested"), {"event": 1})
        self.assertIsNone(match_record(rx, "[GNSS] GNSS started"))

    def test_simple_not_contains(self):
        rx = re.compile(r"^(?!.*DEBUG).*$", re.I)
        self.assertEqual(match_record(rx, "INFO GNSS initialized"), {"event": 1})
        self.assertIsNone(match_record(rx, "DEBUG GNSS initialized"))

    def test_unnamed_capture_groups_keep_numbered_field_names(self):
        self.assertEqual(match_record(re.compile(r"id=(\d+)"), "id=42"), {"group_1": 42})

    def test_guided_numeric_fields_supports_wrappers_and_lists(self):
        rx = re.compile(
            r"(?=.*?(?<![A-Za-z0-9_])LAT(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)(?:[\[\{\(<]\s*)?(?P<lat>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?:\s*[\]\}\)>])?)"
            r"(?=.*?(?<![A-Za-z0-9_])LON(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)(?:[\[\{\(]\s*)?(?P<lon>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?:\s*[\]\}\)])?)"
            r"(?=.*?(?<![A-Za-z0-9_])cpu_of_threads(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)(?:[\[\{\(]\s*)?(?P<cpu_of_threads>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?(?:\s*,\s*[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)*)(?:\s*[\]\}\)])?).*",
            re.I,
        )
        data = match_record(rx, "LAT: <16.0544> LON={108.2022} cpu_of_threads: 3.0, 2.5, 1.0")
        self.assertAlmostEqual(data["lat"], 16.0544)
        self.assertAlmostEqual(data["lon"], 108.2022)
        self.assertEqual(data["cpu_of_threads"], [3.0, 2.5, 1.0])

    def test_guided_text_token_strips_quotes(self):
        rx = re.compile(
            r"(?=.*?(?<![A-Za-z0-9_])state(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)(?:[\[\{\(]\s*)?(?P<state>(?:\"[^\"]*\"|'[^']*'|[^\s,;\]\}\)]+))(?:\s*[\]\}\)])?).*",
            re.I,
        )
        self.assertEqual(match_record(rx, 'state: "DRIVING"'), {"state": "DRIVING"})
        self.assertEqual(match_record(rx, "state: [PARKED]"), {"state": "PARKED"})

    def test_gnss_preset_matches_uploaded_dlt_fixture(self):
        fixture = Path(__file__).parent / "fixtures" / "gnss_positioning.dlt"
        rows = list(iter_dlt(fixture))
        rx = re.compile(
            r"(?=.*?(?<![A-Za-z0-9_])LAT(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)(?:[\[\{\(<]\s*)?(?P<lat>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?:\s*[\]\}\)>])?)"
            r"(?=.*?(?<![A-Za-z0-9_])LON(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)(?:[\[\{\(]\s*)?(?P<lon>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?:\s*[\]\}\)])?)"
            r"(?=.*?(?<![A-Za-z0-9_])ALT_M(?![A-Za-z0-9_])\s*(?:[:=]\s*|\s+)(?:[\[\{\(]\s*)?(?P<alt_m>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?:\s*[\]\}\)])?).*",
            re.I,
        )
        extracted = [match_record(rx, text) for text, _meta in rows]
        self.assertEqual(len(extracted), 5)
        self.assertTrue(all(row is not None for row in extracted))
        self.assertAlmostEqual(extracted[0]["lat"], 16.0544)
        self.assertAlmostEqual(extracted[0]["lon"], 108.2022)
        self.assertAlmostEqual(extracted[0]["alt_m"], 12.4)


if __name__ == "__main__":
    unittest.main()

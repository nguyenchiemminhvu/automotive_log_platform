import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.guided import build_guided_matcher
from app.processing import match_record
from app.parsers import iter_dlt


class GuidedMatcherBuilderTests(unittest.TestCase):
    def compile(self, config):
        regex, flags = build_guided_matcher(config)
        return re.compile(regex, re.I if "i" in flags else 0)

    def test_all_criteria_require_same_line_to_contain_gnss_and_fix(self):
        rx = self.compile({
            "mode": "guided",
            "criteria_mode": "all",
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "contains"},
            ],
        })
        self.assertEqual(match_record(rx, "[GNSS] FIX acquired"), {"event": 1})
        self.assertIsNone(match_record(rx, "[GNSS] searching"))
        self.assertIsNone(match_record(rx, "[FIX] acquired"))

    def test_any_criteria_uses_or(self):
        rx = self.compile({
            "criteria_mode": "any",
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "contains"},
            ],
        })
        self.assertIsNotNone(match_record(rx, "GNSS starting"))
        self.assertIsNotNone(match_record(rx, "FIX acquired"))
        self.assertIsNone(match_record(rx, "CAN active"))

    def test_whole_word_avoids_partial_word_match(self):
        rx = self.compile({
            "criteria_mode": "all",
            "criteria": [{"text": "FIX", "operator": "whole_word"}],
        })
        self.assertIsNotNone(match_record(rx, "GNSS FIX acquired"))
        self.assertIsNone(match_record(rx, "GNSS NOFIX acquired"))

    def test_not_contains_combines_with_contains(self):
        rx = self.compile({
            "criteria_mode": "all",
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "DEBUG", "operator": "not_contains"},
            ],
        })
        self.assertIsNotNone(match_record(rx, "GNSS ready"))
        self.assertIsNone(match_record(rx, "GNSS DEBUG ready"))

    def test_fields_can_be_mapped_to_friendly_output_names(self):
        rx = self.compile({
            "criteria_mode": "all",
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "contains"},
            ],
            "field_rules": [
                {"source_label": "LAT", "field_name": "latitude", "value_type": "number"},
                {"source_label": "LON", "field_name": "longitude", "value_type": "number"},
            ],
        })
        data = match_record(rx, "[GNSS] FIX LAT: <16.0544> LON=[108.2022]")
        self.assertAlmostEqual(data["latitude"], 16.0544)
        self.assertAlmostEqual(data["longitude"], 108.2022)
        self.assertNotIn("lat", data)

    def test_number_list_and_text_fields(self):
        rx = self.compile({
            "field_rules": [
                {"source_label": "cpu_of_threads", "field_name": "cpu_loads", "value_type": "number_list"},
                {"source_label": "state", "field_name": "vehicle_state", "value_type": "text"},
            ],
        })
        data = match_record(rx, 'cpu_of_threads: 3.0, 2.5, 1.0 state: "DRIVING"')
        self.assertEqual(data["cpu_loads"], [3.0, 2.5, 1.0])
        self.assertEqual(data["vehicle_state"], "DRIVING")

    def test_gnss_and_fix_with_ui_selected_columns_on_real_dlt_fixture(self):
        fixture = Path(__file__).parent / "fixtures" / "gnss_positioning.dlt"
        config = {
            "mode": "guided",
            "criteria_mode": "all",
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "contains"},
            ],
            "field_rules": [
                {"source_label": "LAT", "field_name": "latitude", "value_type": "number"},
                {"source_label": "LON", "field_name": "longitude", "value_type": "number"},
                {"source_label": "ALT_M", "field_name": "altitude_m", "value_type": "number"},
            ],
        }
        rx = self.compile(config)
        rows = [match_record(rx, text) for text, _meta in iter_dlt(fixture)]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row is not None for row in rows))
        self.assertAlmostEqual(rows[0]["latitude"], 16.0544)
        self.assertAlmostEqual(rows[0]["longitude"], 108.2022)
        self.assertAlmostEqual(rows[0]["altitude_m"], 12.4)

    def test_legacy_field_rule_label_remains_supported(self):
        rx = self.compile({"field_rules": [{"label": "LAT", "valueType": "number"}]})
        data = match_record(rx, "LAT=10.5")
        self.assertEqual(data["lat"], 10.5)

    def test_requires_at_least_one_criterion_or_field(self):
        with self.assertRaisesRegex(ValueError, "at least one"):
            build_guided_matcher({"criteria": [], "field_rules": []})

    def test_rejects_invalid_value_type(self):
        with self.assertRaisesRegex(ValueError, "Unsupported value type"):
            build_guided_matcher({"field_rules": [{"source_label": "LAT", "field_name": "lat", "value_type": "date"}]})


class DltTimestampGuidedMatcherTests(unittest.TestCase):
    def test_dlt_header_timestamp_is_a_first_class_guided_field(self):
        fixture = Path(__file__).parent / "fixtures" / "gnss_positioning.dlt"
        config = {
            "mode": "guided",
            "criteria_mode": "all",
            "include_dlt_timestamp": True,
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "contains"},
            ],
            "field_rules": [
                {"source_label": "LAT", "field_name": "latitude", "value_type": "number"},
                {"source_label": "LON", "field_name": "longitude", "value_type": "number"},
            ],
        }
        regex, flags = build_guided_matcher(config)
        self.assertIn(r"(?P<timestamp>\d{4}-\d{2}-\d{2}T", regex)
        self.assertEqual(flags, "i")
        rx = re.compile(regex, re.I)
        rows = [match_record(rx, text) for text, _meta in iter_dlt(fixture)]
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["timestamp"], "2026-12-17T04:01:15.000000Z")
        self.assertAlmostEqual(rows[0]["latitude"], 16.0544)
        self.assertAlmostEqual(rows[0]["longitude"], 108.2022)
        self.assertEqual(rows[-1]["timestamp"], "2026-12-17T04:01:19.000000Z")

    def test_dlt_timestamp_can_be_selected_without_other_rules(self):
        regex, _flags = build_guided_matcher({"mode": "guided", "include_dlt_timestamp": True})
        rx = re.compile(regex)
        data = match_record(rx, "2026-12-17T04:01:15.000000Z [DLT] [GNSS] ready")
        self.assertEqual(data, {"timestamp": "2026-12-17T04:01:15.000000Z"})
        self.assertIsNone(match_record(rx, "[DLT] [GNSS] timestamp missing"))

    def test_dlt_timestamp_field_name_is_reserved_to_avoid_duplicate_columns(self):
        regex, _flags = build_guided_matcher({
            "include_dlt_timestamp": True,
            "field_rules": [{"source_label": "TIME_LABEL", "field_name": "timestamp", "value_type": "text"}],
        })
        self.assertIn("(?P<timestamp_2>", regex)
        data = match_record(re.compile(regex), "2026-12-17T04:01:15.000000Z TIME_LABEL: ready")
        self.assertIn("timestamp", data)
        self.assertIn("timestamp_2", data)

    def test_compile_endpoint_returns_the_exact_guided_regex_for_ui_preview(self):
        from app import main

        config = {
            "mode": "guided",
            "include_dlt_timestamp": True,
            "criteria_mode": "all",
            "criteria": [{"text": "GNSS", "operator": "contains"}],
            "field_rules": [{"source_label": "LAT", "field_name": "latitude", "value_type": "number"}],
        }
        result = main.compile_matcher(main.MatcherCompileIn(matcher_config=config))
        expected_regex, expected_flags = build_guided_matcher(config)
        self.assertEqual(result, {"regex": expected_regex, "flags": expected_flags})
        self.assertIn("(?P<timestamp>", result["regex"])


if __name__ == "__main__":
    unittest.main()

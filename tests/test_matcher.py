import json
import struct
import unittest

from backend.matcher import Matcher, candidates, timeline_events


def advanced(pattern, **config):
    return Matcher(dict(mode="regex", regex=pattern, **config))


def fields(sample):
    return {rule["field_name"]: rule for rule in candidates(sample)}


class MatcherTests(unittest.TestCase):
    def assert_transfer(self, rules, line, expected, **config):
        matcher = Matcher(dict(config, field_rules=rules))
        self.assertEqual(matcher(line), expected)
        self.assertEqual(advanced(matcher.pattern, flags=matcher.flags)(line), expected)

    def test_presence_and_literal_criteria(self):
        line = "1700000000400 [GNSS] GNSS shutdown"
        self.assertEqual(Matcher({})(line), {"time": 1700000000.4})
        self.assertEqual(advanced("GNSS shutdown")(line), {"time": 1700000000.4})
        matcher = Matcher({"criteria": [
            {"operator": "contains", "text": "[GNSS]"},
            {"operator": "whole_word", "text": "FIX"},
            {"operator": "not_contains", "text": "DEBUG"},
        ]})
        self.assertEqual(matcher("[gnss] fix acquired"), {"time": None})
        for other in ("GNSS FIX", "[GNSS] NOFIX", "[GNSS] FIX DEBUG", line):
            self.assertIsNone(matcher(other))

    def test_any_and_case_sensitive(self):
        matcher = Matcher({"case_sensitive": True, "criteria_mode": "any", "criteria": [
            {"operator": "starts_with", "text": "Start"},
            {"operator": "ends_with", "text": "End"},
            {"operator": "exact_line", "text": "Reset"},
        ]})
        for line in ("Start GNSS", "GNSS End", "Reset"):
            self.assertEqual(matcher(line), {"time": None})
        for line in ("start GNSS", "Reset now", "End GNSS Start"):
            self.assertIsNone(matcher(line))

    def test_gnss_reordered_and_wrapped_measurements(self):
        sample = "1700000000100 [GNSS] lat: 37.421998 lon: -122.084000 hMSL: 12.4 (m) velocity: 1.2"
        rules = fields(sample)
        self.assertEqual(rules["timestamp"]["value_type"], "timestamp")
        self.assertEqual(rules["lat"]["sample"], "37.421998")
        selected = [rules["lat"], rules["lon"], dict(rules["hMSL"], field_name="height"), rules["velocity"]]
        line = "1700000000200 [GNSS] lon=[<-122.08>] hMSL: {<13.1>} lat (+37.5) velocity: .5e1"
        self.assert_transfer(selected, line, {"time": 1700000000.2, "lat": 37.5, "lon": -122.08, "height": 13.1, "velocity": 5})
        self.assert_transfer([rules["lat"]], "flat=1.25", {"time": None})

    def test_exclusions_use_only_the_selected_value_after_line_criteria(self):
        config = {"criteria": [{"text": "GNSS_DR"}, {"text": "GPS"}], "criteria_mode": "any"}
        field = {"source_label": "postype", "field_name": "fix", "value_type": "number"}
        base = Matcher(dict(config, field_rules=[field]))
        self.assertEqual(base("GNSS_DR postype:[0]")["fix"], 0)
        self.assertEqual(base("GNSS_DR no fix"), {"time": None})
        rule = dict(field, condition={"mode": "exclude", "operator": "eq", "value": "0"})
        filtered = Matcher(dict(config, field_rules=[rule]))
        self.assertEqual(filtered.pattern, base.pattern)
        for match in (filtered, advanced(filtered.pattern, flags=filtered.flags, field_rules=[rule])):
            self.assertIsNone(match("OTHER postype:[3]"))
            self.assertIsNone(match("GPS postype:[-0.0] flags:[3]"))
            self.assertIsNone(match('GNSS_DR {"postype":"0"}'))
            self.assertEqual(match("GNSS_DR postype:[10] flags:[0]")["fix"], 10)
            self.assertEqual(match("GNSS_DR postype:[3] postype:[0]")["fix"], 3)
            self.assertEqual(match("GNSS_DR no fix"), {"time": None})
        self.assertIsNotNone(advanced(filtered.pattern, flags=filtered.flags)("GPS postype:[0]"))

    def test_required_field_boundary_missing_and_combined_exclusion(self):
        fix = {"source_label": "postype", "field_name": "fix", "value_type": "number",
               "condition": {"mode": "require", "operator": "gte", "value": "3"}}
        state = {"source_label": "state", "field_name": "state", "value_type": "text",
                 "condition": {"mode": "exclude", "operator": "eq", "value": "invalid"}}
        matcher = Matcher({"criteria": [{"text": "GNSS_DR"}], "field_rules": [fix, state]})
        for line in ("OTHER postype:3", "GNSS_DR missing", "GNSS_DR postype:[bad]", "GNSS_DR postype:2.999",
                     "GNSS_DR postype:0", "GNSS_DR postype:3 state:INVALID"):
            with self.subTest(line=line):
                self.assertIsNone(matcher(line))
        self.assertEqual(matcher("GNSS_DR postype:[3]")["fix"], 3)
        self.assertEqual(matcher("GNSS_DR postype:[10] state:good")["fix"], 10)
        state["condition"] = {"mode": "require", "operator": "ne", "value": "invalid"}
        both = Matcher({"field_rules": [fix, state]})
        self.assertIsNone(both("postype:3"))
        self.assertIsNone(both("postype:2 state:good"))
        self.assertEqual(both("postype:3 state:good")["state"], "good")
        with self.assertRaisesRegex(ValueError, 'require or exclude'):
            Matcher({"field_rules": [dict(fix, condition={"mode": "unknown"})]})

    def test_typed_exclusions_are_independent_and_check_decoded_values(self):
        def rule(name, kind, op, value):
            return {"field_name": name, "source_label": name, "value_type": kind,
                    "condition": {"mode": "exclude", "operator": op, "value": value}}

        rules = [rule("state", "text", "contains", "bad"), rule("flags", "hex", "eq", "0x0A"),
                 rule("loads", "number_list", "gte", "10"), rule("ts", "timestamp", "lt", "00:00:10")]
        match = Matcher({"field_rules": rules})
        for sample in ('state="BAD value"', 'flags=0xa', 'loads=[3, 10]', 'ts=00:00:09.999'):
            with self.subTest(sample=sample):
                self.assertIsNone(match(sample))
        self.assertEqual(match('state="OK" flags=0xB loads=[2,9] ts=00:00:10')["loads_1"], 9)
        self.assertEqual(Matcher({"case_sensitive": True, "field_rules": rules})('state=BAD')["state"], 'BAD')
        binary = {"field_name": "speed", "type": "u8", "offset": 0, "scale": .5,
                  "condition": {"mode": "exclude", "operator": "lte", "value": "3"}}
        self.assertIsNone(Matcher({"binary": [binary]})("payload_hex=06"))
        self.assertEqual(Matcher({"binary": [binary]})("payload_hex=07")["speed"], 3.5)
        binary['condition']['mode'] = 'require'
        required = Matcher({"binary": [binary]})
        self.assertIsNone(required("missing"))
        self.assertIsNone(required("payload_hex=07"))
        self.assertEqual(required("payload_hex=06")["speed"], 3)
        for op, value in (("eq", ""), ("lt", "nan"), ("eq", "1e400"), ("other", "4"), ("contains", "9")):
            with self.subTest(op=op, value=value), self.assertRaisesRegex(ValueError, 'Condition'):
                Matcher({"field_rules": [rule("n", "number", op, value)]})
        with self.assertRaisesRegex(ValueError, 'not captured'):
            advanced('(?P<speed>.+)', field_rules=[rule('postype', 'number', 'eq', '0')])

    def test_dlt_candidate_extracts_full_timestamp(self):
        line = "2026-12-17T04:01:15.000000Z [DLT] [GNSS] FIX LAT=16.0544 LON=108.2022"
        rule = fields(line)["timestamp"]
        self.assert_transfer([rule], "1970-01-01T00:01:03.250Z [DLT] ready",
                             {"time": 63.25, "timestamp": "1970-01-01T00:01:03.250Z"})
        self.assert_transfer([rule], "[DLT] LAT=16", {"time": None})

    def test_repeated_label_and_unlabelled_positions(self):
        rules = candidates("3.5 8 8 8 axis=2 axis=2")
        positions = [r for r in rules if r.get("position")]
        axes = [r for r in rules if r["source_label"] == "axis"]
        self.assertEqual([r["position"] for r in positions], [2, 3, 4])
        self.assertEqual(len({r["field_name"] for r in rules}), 6)
        self.assert_transfer([dict(positions[1], field_name="middle"), dict(axes[1], field_name="y")],
                             "4.5 -3 2.5e1 9 axis=5 axis=-7", {"time": 4.5, "middle": 25, "y": -7})

    def test_left_to_right_repeated_gnss_fields_with_mixed_separators(self):
        line = ("[NAD][GNSS] SVC:[1] usedInFix:[0] , GPS Num:[8] CN0:[41.5] , SBAS Num[2] CN0[26.0] , "
                "GLONASS Num[5] CN0:[34.2] , GALILEO Num:[6] CN0:[37.6] , BEIDOU Num:[3] CN0:[32.3] , "
                "QZSS Num:[1] CN0:[29.1] , NAVIC Num:[0] CN0:[0.0]")
        rules = []
        expected = {"time": None}
        for system, count, cn0 in [("GPS", 8, 41.5), ("SBAS", 2, 26), ("GLONASS", 5, 34.2), ("GALILEO", 6, 37.6),
                                   ("BEIDOU", 3, 32.3), ("QZSS", 1, 29.1), ("NAVIC", 0, 0)]:
            rules.append({"source_label": f"{system} Num", "field_name": f"{system}_Num"})
            rules.append({"source_label": "CN0", "field_name": f"{system}_CN0"})
            expected[f"{system}_Num"] = count
            expected[f"{system}_CN0"] = cn0
        self.assert_transfer(rules, line, expected, left_to_right=True)
        self.assertEqual(Matcher({"field_rules": rules})(line)["GLONASS_CN0"], 41.5)

    def test_left_to_right_skips_missing_fields_without_reusing_earlier_matches(self):
        line = "early=4 CN0:[41] CN0[26] CN0:[34]"
        rules = fields(line)
        selected = [rules["CN0"], rules["early"], rules["CN0_2"], rules["CN0_3"],
                    {"source_label": "CN0", "field_name": "extra"}]
        self.assert_transfer(selected, line, {"time": None, "CN0": 41, "CN0_2": 26, "CN0_3": 34},
                             left_to_right=True, criteria=[{"text": "early"}])
        self.assert_transfer([rules["CN0_2"]], line, {"time": None, "CN0_2": 26})

    def test_number_lists_are_independent_columns(self):
        cpu = fields("1700000000500 cpu_of_threads: 3.0, 2.5, 1.0, 0.0")["cpu_of_threads"]
        self.assertEqual(cpu["value_type"], "number_list")
        self.assert_transfer([cpu], "cpu_of_threads: [-2.1, 1e1, .5] state=OK",
                             {"time": None, "cpu_of_threads_0": -2.1, "cpu_of_threads_1": 10, "cpu_of_threads_2": .5})
        self.assert_transfer([cpu], "cpu_of_threads: 1.2", {"time": None, "cpu_of_threads_0": 1.2})
        self.assertEqual(advanced(r"cpu=(.*)")("cpu=1, 2, -3"), {"time": None, "$1_0": 1, "$1_1": 2, "$1_2": -3})

    def test_raw_text_quoted_and_hex(self):
        rules = fields('state: "DRIVE MODE" flag=0xFF id:\'0042\'')
        self.assert_transfer([rules["state"], rules["flag"], rules["id"]],
                             'state="ROAD TEST" flag: [0x18] id: "0043"',
                             {"time": None, "state": "ROAD TEST", "flag": 24, "id": 43})
        self.assert_transfer([{"source_label": "serial", "field_name": "code", "value_type": "text"}],
                             'serial="001"', {"time": None, "code": "001"})
        self.assert_transfer([{"source_label": "serial", "field_name": "code", "value_type": "text"}],
                             "serial=001", {"time": None, "code": "001"})

    def test_space_separated_labels_after_words_and_wrapped_timestamps(self):
        rules = fields("INFO FIX lat 37.5 lon -122.0")
        self.assertIn("lat", rules)
        self.assertIn("lon", rules)
        self.assert_transfer([rules["lat"], rules["lon"]], "WARN READY lat 12.25 lon 45.5",
                             {"time": None, "lat": 12.25, "lon": 45.5})
        ts_rules = fields("ts: [1700000000100] val=42")
        self.assertEqual(ts_rules["ts"]["value_type"], "timestamp")
        self.assert_transfer([ts_rules["ts"], ts_rules["val"]], "ts: [1700000000250] val=99",
                             {"time": 1700000000.25, "ts": 1700000000250, "val": 99})
        many = " ".join(str(i) for i in range(25))
        self.assert_transfer([{"source_label": "", "field_name": "p26", "value_type": "number", "position": 26}],
                             many, {"time": 0})
        self.assert_transfer([{"source_label": "ver", "field_name": "ver", "value_type": "number"}],
                             "ver=1.2.3", {"time": None})

    def test_json_csv_and_pcap_columns(self):
        sample = json.dumps({"time": "2.25", "speed (km/h)": "1.25", "service_id": "0x12ab",
                             "payload_hex": "00112233", "state": "ready", "loads": [1, 2]})
        rules = candidates(sample)
        self.assertEqual(len(rules), 6)
        speed = next(rule for rule in rules if rule["source_label"] == "speed (km/h)")
        row = json.dumps({"state": 'say "go"', "payload_hex": "00331100", "loads": [3, 4],
                          "service_id": "0x42", "speed (km/h)": "-8.2", "time": "3.5"})
        self.assert_transfer(rules, row, {"time": 3.5, "timestamp": 3.5, speed["field_name"]: -8.2,
                                         "service_id": 66, "payload_hex": "00331100", "state": 'say "go"',
                                         "loads_0": 3, "loads_1": 4})

    def test_numbered_mixed_and_optional_captures(self):
        matcher = advanced(r"tick=(\d+) (?P<rpm>\d+)(?: (\w+))?", flags="i", timestamp_field="$1", unit="ms")
        self.assertEqual(matcher("9 TICK=1250 1234"), {"time": 1.25, "$1": 1250, "rpm": 1234})
        self.assertEqual(matcher("tick=2000 2048 OK")["$3"], "OK")
        self.assertIsNone(matcher("IGNITION OFF"))

    def test_explicit_timestamp_wins_and_never_falls_back(self):
        matcher = advanced(r"clk=(?P<clock>\S+)", timestamp_field="clock", unit="us")
        self.assertEqual(matcher("[0.25] clk=3000000")["time"], 3)
        self.assertIsNone(matcher("[0.25] clk=invalid")["time"])
        rule = {"source_label": "tick", "field_name": "sensor_time", "value_type": "timestamp"}
        self.assert_transfer([rule], "1.5 tick=4.25", {"time": 4.25, "sensor_time": 4.25})

    def test_event_time_detection(self):
        matcher = Matcher({})
        for line, seconds in [
            ("37.5190", 37.519), ("[  0.275] GNSS shutdown", .275), ("ts=0 RESET", 0),
            ("{\"timestamp\":\"1700000000123\"}", 1700000000.123),
            (f"{1700000000_123456} GNSS", 1700000000.123456), ("1700000000500000000 GNSS", 1700000000.5),
            ("1970-01-01T02:00:01.123+02:00 started", 1.123), ("1970/01/01 00:00:02,125", 2.125),
            ("01-02 02:03:04.500 123 124 I GNSS", 86400 + 7384.5), ("[02:03:04.250] OK", 7384.25),
            ("lat: 37.5 lon: 22.4", None), ("0xFF data", None), ("25:61:79 invalid", None),
        ]:
            with self.subTest(line=line):
                self.assertEqual(matcher(line), {"time": seconds})
        self.assertEqual(Matcher({"unit": "ns"})("3500000000")["time"], 3.5)

    def test_binary_template(self):
        payload = struct.pack(">bBHif", -2, 7, 100, -1000, 1.5) + struct.pack("<hId", -12, 3_000_000_000, 2.25)
        config = [{"field_name": name, "type": kind, "offset": offset, "scale": scale,
                   "endian": "big" if offset < 12 else "little"} for name, kind, offset, scale in [
            ("a", "i8", 0, 1), ("b", "u8", 1, 1), ("c", "u16", 2, .01), ("d", "i32", 4, -1),
            ("e", "f32", 8, 2), ("f", "i16", 12, 1), ("g", "u32", 14, 1), ("h", "f64", 18, 1)]]
        matcher = Matcher({"binary": config})
        expected = {"time": None, "a": -2, "b": 7, "c": 1, "d": 1000, "e": 3, "f": -12, "g": 3_000_000_000, "h": 2.25}
        self.assertEqual(matcher(json.dumps({"payload_hex": payload.hex()})), expected)
        self.assertEqual(matcher("payload_hex=0x" + payload.hex()), expected)
        for row in ("empty", "payload_hex=" + payload.hex() + "Z"):
            self.assertEqual(matcher(row), {"time": None})
        self.assertEqual(matcher("payload_hex=11"), {"time": None, "a": 17})

    def test_invalid_configuration_and_bounded_regex(self):
        binary = {"field_name": "value", "type": "u8", "offset": 0, "endian": "big", "scale": 1}
        for config in [{"mode": "other"}, {"criteria_mode": "no"}, {"criteria": [{"text": "x", "operator": "bad"}]},
                       {"left_to_right": "false"}, {"unit": "x"}, {"mode": "regex", "regex": "("}, {"mode": "regex", "flags": "z"},
                       {"timestamp_field": "$1"}, {"field_rules": [{"source_label": "a", "field_name": "line"}]},
                       {"field_rules": [{"source_label": "a", "field_name": "x", "value_type": "unknown"}]},
                       {"binary": [binary, binary]}, {"binary": [dict(binary, endian="invalid")]},
                       {"binary": [dict(binary, offset=-1)]}, {"binary": [dict(binary, scale=float("nan"))]},
                       {"binary": [dict(binary, type="bad")]}]:
            with self.subTest(config=config), self.assertRaises(ValueError):
                Matcher(config)
        with self.assertRaisesRegex(ValueError, "timed out"):
            advanced(r"^(a|aa)+$")("a" * 100 + "!")

    def test_parenthesized_units_and_cpp_scope_candidates(self):
        line = (
            "2026-07-06T06:36:50.015000Z [DLT] [GBAM] [GMNG] [GnssDtcProxy::setDtcStatus] "
            "Position iTOW:[110227900], (degrees):[37.421, -122.084], "
            "Ellips-Height (m): [12.5], MSL-Height (m): [10.2], Velocity(km/h):[42.5]"
        )
        by_name = fields(line)
        self.assertNotIn("GnssDtcProxy", by_name)
        self.assertIn("iTOW", by_name)
        self.assertEqual(by_name["degrees"]["value_type"], "number_list")
        self.assertIn("Ellips_Height", by_name)
        self.assertIn("MSL_Height", by_name)
        self.assertIn("Velocity", by_name)
        selected = [by_name["iTOW"], by_name["degrees"], by_name["MSL_Height"], by_name["Velocity"]]
        row = Matcher({"mode": "guided", "criteria": [], "field_rules": selected})(line)
        self.assertIsNotNone(row)
        self.assertEqual(row["iTOW"], 110227900)
        self.assertAlmostEqual(row["degrees_0"], 37.421)
        self.assertAlmostEqual(row["degrees_1"], -122.084)
        self.assertAlmostEqual(row["MSL_Height"], 10.2)
        self.assertAlmostEqual(row["Velocity"], 42.5)

    def test_timeline_events_split_or_filters_in_guided_and_regex_modes(self):
        guided = {"mode": "guided", "criteria_mode": "any", "criteria": [
            {"operator": "contains", "text": "GNSS_FIX"},
            {"operator": "whole_word", "text": "RESET"},
            {"operator": "starts_with", "text": "BOOT"},
        ]}
        mg = Matcher(guided)
        labels, classify = timeline_events(guided, mg.pattern, mg.flags)
        self.assertEqual(labels, ["GNSS_FIX", "whole_word RESET", "starts_with BOOT"])
        self.assertEqual(classify("1.0 GNSS_FIX ok"), 0)
        self.assertEqual(classify("2.0 sys RESET now"), 1)
        self.assertEqual(classify("BOOT seq"), 2)

        # Backtracking, backreferences, escaped/char-class pipes, and verbose comments.
        for cfg, checks in [
            ({"mode": "regex", "regex": r"(FOO|BAR)\d+", "flags": ""}, [("FOO x BAR123", 1), ("FOO99", 0)]),
            ({"mode": "regex", "regex": r"(\w+)=(A|B)-\1", "flags": ""}, [("k=A-k", 0), ("k=B-k", 1)]),
            ({"mode": "regex", "regex": r"a\|b|[x|y]|Z", "flags": ""}, [("a|b", 0), ("|", 1), ("Z", 2)]),
            ({"mode": "regex", "regex": "FOO # a|b\n| BAR", "flags": "x"}, [("FOO", 0), ("BAR", 1)]),
            ({"mode": "regex", "regex": r"MSG (?:(ERR|WARN) )?DONE", "flags": ""}, [("MSG ERR DONE", 0), ("MSG DONE", 2)]),
        ]:
            m = Matcher(cfg)
            ev = timeline_events(cfg, m.pattern, m.flags)
            self.assertIsNotNone(ev)
            _, fn = ev
            for line, expected in checks:
                self.assertIsNotNone(m(line))
                self.assertEqual(fn(line), expected)

        # Conditional group (?(1)A|B) is not an OR filter of separate events.
        cond = {"mode": "regex", "regex": r"(x)?(?(1)A|B)", "flags": ""}
        mc = Matcher(cond)
        self.assertIsNone(timeline_events(cond, mc.pattern, mc.flags))

    def test_regex_controls_packet_selection_with_legacy_layout_metadata(self):
        payload = struct.pack(">QqB", 1 << 60, -(1 << 58), 1)
        complete = json.dumps({
            "timestamp": 1700000000.5,
            "protocol": "SOME/IP",
            "service_id": "0x4B2D",
            "method_id": "0x8C37",
            "interface_version": 4,
            "message_type": "0x02",
            "payload_hex": payload.hex(),
        })
        tp_reassembled = json.dumps({
            "timestamp": 1700000001.5,
            "protocol": "SOME/IP",
            "service_id": "0x4B2D",
            "method_id": "0x8C37",
            "interface_version": 4,
            "message_type": "0x22",
            "payload_hex": payload.hex(),
        })
        tp_partial = json.dumps({
            "timestamp": 1700000001.0,
            "protocol": "SOME/IP-TP",
            "service_id": "0x4B2D",
            "method_id": "0x8C37",
            "interface_version": 4,
            "message_type": "0x22",
            "payload_hex": payload.hex(),
        })
        wrong_version = complete.replace('"interface_version": 4', '"interface_version": 3')
        wrong_method = complete.replace('"0x8C37"', '"0x8C38"')

        m = Matcher({
            "mode": "regex", "regex": r'"protocol"\s*:\s*"SOME/IP"',
            "someip": {"service_id": 0x4B2D, "method_id": 0x8C37, "interface_version": 4, "message_type": 2},
            "binary": [
                {"field_name": "big_u64", "offset": 0, "type": "u64", "endian": "big", "scale": 1},
                {"field_name": "neg_i64", "offset": 8, "type": "i64", "endian": "big", "scale": 1},
                {"field_name": "state", "offset": 16, "type": "u8", "endian": "big", "scale": 1,
                 "values": {"0": "Idle", "1": "Active"}},
            ],
        })
        row = m(complete)
        self.assertIsNotNone(row)
        self.assertEqual(row["big_u64"], 1 << 60)
        self.assertEqual(row["neg_i64"], -(1 << 58))
        self.assertEqual(row["state"], 1)
        self.assertEqual(row["state_label"], "Active")
        self.assertEqual(m(tp_reassembled)["state_label"], "Active")
        self.assertIsNone(m(tp_partial))
        # The identity filter rejects packets that do not match the layout.
        for packet in (wrong_version, wrong_method, complete.replace('0x4B2D', '0x4B2E'), complete.replace('0x02', '0x80')):
            self.assertIsNone(m(packet))

        with self.assertRaises(ValueError):
            Matcher({"binary": [{"field_name": "x", "offset": 0, "type": "u8", "values": {"bad": "label"}}]})

    def test_someip_identity_filter(self):
        payload = struct.pack(">QqB", 1 << 60, -(1 << 58), 1)
        base = {
            "timestamp": 1700000000.5,
            "protocol": "SOME/IP",
            "service_id": "0x4B2D",
            "method_id": "0x8C37",
            "interface_version": 4,
            "message_type": "0x02",
            "payload_hex": payload.hex(),
        }
        binary = [{"field_name": "state", "offset": 16, "type": "u8", "endian": "big", "scale": 1,
                    "values": {"0": "Idle", "1": "Active"}}]
        m = Matcher({
            "mode": "regex", "regex": r'"protocol"\s*:\s*"SOME/IP"',
            "someip": {"service_id": 0x4B2D, "method_id": 0x8C37, "interface_version": 4, "message_type": 2},
            "binary": binary,
        })
        row = m(json.dumps(base))
        self.assertEqual(row["state_label"], "Active")
        # ACK and SOME/IP-TP flag bits do not change the base message type.
        for kind in ("0x42", "0x22"):
            self.assertEqual(m(json.dumps({**base, "message_type": kind}))["state"], 1)
        # Fragments, other identities, and non-SOME/IP lines never match.
        self.assertIsNone(m(json.dumps({**base, "protocol": "SOME/IP-TP"})))
        self.assertIsNone(m(json.dumps({**base, "service_id": "0x4B2E"})))
        self.assertIsNone(m(json.dumps({**base, "method_id": "0x8C38"})))
        self.assertIsNone(m(json.dumps({**base, "interface_version": 3})))
        self.assertIsNone(m(json.dumps({**base, "message_type": "0x80"})))
        self.assertIsNone(m("plain log line"))
        # A layout_id alone is provenance, not a filter.
        self.assertIsNotNone(Matcher({"someip": {"layout_id": "abc"}})(json.dumps(base)))
        # Partial identities filter only on the keys they specify.
        partial = Matcher({"someip": {"service_id": 0x4B2D}, "binary": binary})
        self.assertIsNotNone(partial(json.dumps({**base, "method_id": "0x0001"})))
        self.assertIsNone(partial(json.dumps({**base, "service_id": "0x0001"})))
        for bad in ({"service_id": "0x4B2D"}, {"service_id": 0x10000}, {"message_type": -1},
                    {"layout_id": ""}, {"unknown": 1}, "0x4B2D"):
            with self.assertRaises(ValueError):
                Matcher({"someip": bad})

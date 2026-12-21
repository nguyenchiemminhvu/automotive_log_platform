import struct
import unittest

from backend.ubx_control import decode


class ControlTests(unittest.TestCase):
    def test_inf_severity_and_text_boundaries(self):
        for severity, name in enumerate(("ERROR", "WARNING", "NOTICE", "TEST", "DEBUG")):
            with self.subTest(name=name):
                message = decode(0x0400 + severity, memoryview(b" flash full \0ignored"))
                self.assertEqual(message.name, "INF-" + name)
                self.assertEqual(message.fields, {"subtype": severity, "inf_text": " flash full "})
        self.assertEqual(decode(0x0402, memoryview(b"")).fields["inf_text"], "")
        self.assertEqual(decode(0x0401, memoryview(b"bad \xff")).fields["inf_text"], "bad \ufffd")
        self.assertIsNone(decode(0x0405, memoryview(b"unknown")))

    def test_ack_identifies_original_command(self):
        payload = memoryview(struct.pack("BB", 6, 0x8A))
        for kind, name, accepted in ((0x0500, "ACK-NAK", 0), (0x0501, "ACK-ACK", 1)):
            message = decode(kind, payload)
            self.assertEqual(message.name, name)
            self.assertEqual(message.fields, {"acked_class": 6, "acked_id": 0x8A, "accepted": accepted})
            self.assertIsNone(decode(kind, payload[:1]))
            self.assertIsNone(decode(kind, memoryview(bytes(3))))
        self.assertIsNone(decode(0x0502, payload))

    def test_reset_sections_and_sensor_test(self):
        reset = decode(0x0604, memoryview(struct.pack("<HBB", 0x8109, 8, 0xfe)))
        self.assertEqual(reset.name, "CFG-RST")
        self.assertEqual(reset.fields["nav_bbr_mask"], 0x8109)
        self.assertEqual(reset.fields["reset_mode"], 8)
        self.assertEqual({k for k, v in reset.fields.items() if k.startswith("bbr_") and v},
                         {"bbr_eph", "bbr_klob", "bbr_rtc", "bbr_aop"})
        sensor = decode(0x0664, memoryview(struct.pack("<BBHQ", 0, 0xff, 0x1234, 1)))
        self.assertEqual(sensor.name, "CFG-SPT")
        self.assertEqual(sensor.fields, {"version": 0, "sensor_id": 0x1234})
        self.assertIsNone(decode(0x0664, memoryview(b"\x01" + bytes(11))))
        for kind, size in ((0x0604, 4), (0x0664, 12)):
            for length in (0, size - 1, size + 1):
                self.assertIsNone(decode(kind, memoryview(bytes(length))))

    def test_sos_commands_and_responses_need_matching_lengths(self):
        for cmd, name in enumerate(("SAVE", "CLEAR", "ACK", "RESTORED")):
            with self.subTest(name=name):
                data = struct.pack("<B3s", cmd, b"abc")
                expected = {"cmd": cmd}
                if cmd >= 2:
                    data += struct.pack("<B3s", cmd - 1, b"def")
                    expected["response"] = cmd - 1
                message = decode(0x0914, memoryview(data))
                self.assertEqual(message.name, "UPD-SOS-" + name)
                self.assertEqual(message.fields, expected)
                for wrong_length in (len(data) - 1, len(data) + 1, 12 - len(data)):
                    self.assertIsNone(decode(0x0914, memoryview(bytes([cmd]) + bytes(wrong_length - 1))))
        self.assertIsNone(decode(0x0914, memoryview(b"")))
        self.assertIsNone(decode(0x0914, memoryview(b"\x04" + bytes(7))))


class ConfigurationTests(unittest.TestCase):
    def test_mixed_width_values_in_set_and_get_response(self):
        pairs = [(0x10230001, 1), (0x20910007, 0xfe), (0x30210001, 1000),
                 (0x40520001, 115200), (0x50000001, 0xfedcba9876543210), (0x10230001, 0)]
        body = b"".join(struct.pack("<I" + fmt, *pair) for fmt, pair in zip("BBHIQB", pairs))
        for kind, name, header, fields in (
            (0x068A, "CFG-VALSET", (0, 6, 0xffff), {"version": 0, "layers": 6, "ram": 0, "bbr": 1, "flash": 1}),
            (0x068A, "CFG-VALSET-TRANSACTION", (1, 5, 0xff82),
             {"version": 1, "layers": 5, "ram": 1, "bbr": 0, "flash": 1, "transaction": 0x82, "action": 2}),
            (0x068B, "CFG-VALGET", (1, 2, 0xabcd), {"version": 1, "layer": 2, "position": 0xabcd}),
        ):
            with self.subTest(name=name):
                message = decode(kind, memoryview(struct.pack("<BBH", *header) + body))
                self.assertEqual(message.name, name)
                self.assertEqual(message.fields, fields)
                self.assertEqual(message.blocks, [{"key_id": k, "value": v} for k, v in pairs])
                self.assertIsNone(message.itow_ms)

    def test_key_only_poll_and_deletion(self):
        keys = (0x30210001, 0x0021ffff, 0x0fffffff)
        for kind, name, header, fields in (
            (0x068B, "CFG-VALGET-POLL", (0, 7, 0x1234), {"version": 0, "layer": 7, "position": 0x1234}),
            (0x068C, "CFG-VALDEL", (0, 4, 0xaffe), {"version": 0, "layers": 4, "bbr": 0, "flash": 1}),
            (0x068C, "CFG-VALDEL-TRANSACTION", (1, 2, 0xee01),
             {"version": 1, "layers": 2, "bbr": 1, "flash": 0, "transaction": 1, "action": 1}),
        ):
            with self.subTest(name=name):
                payload = memoryview(struct.pack("<BBH3I", *header, *keys))
                message = decode(kind, payload)
                self.assertEqual(message.name, name)
                self.assertEqual(message.fields, fields)
                self.assertEqual(message.blocks, [{"key_id": key} for key in keys])
                self.assertIsNone(decode(kind, payload[:-1]))

    def test_header_only_poll_and_transaction_commit(self):
        poll = decode(0x068B, memoryview(bytes(4)))
        self.assertEqual(poll.name, "CFG-VALGET-POLL")
        self.assertIsNone(poll.blocks)
        for kind in (0x068A, 0x068C):
            commit = decode(kind, memoryview(struct.pack("<BBBx", 1, 6, 3)))
            self.assertEqual(commit.fields["action"], 3)
            self.assertIsNone(commit.blocks)

    def test_malformed_headers_and_values_discard_entire_message(self):
        for kind in (0x068A, 0x068B, 0x068C):
            for payload in (b"", bytes(3), b"\x02\0\0\0"):
                self.assertIsNone(decode(kind, memoryview(payload)))
        for kind, version in ((0x068A, 0), (0x068A, 1), (0x068B, 1)):
            first = struct.pack("<BB2xIB", version, 1, 0x10230001, 1)
            last = struct.pack("<IQ", 0x50000002, 123)
            for cut in range(1, len(last)):
                self.assertIsNone(decode(kind, memoryview(first + last[:cut])))
            for invalid_key in (1, 0x60000001, 0x90000001):
                self.assertIsNone(decode(kind, memoryview(first + struct.pack("<IB", invalid_key, 1))))

    def test_maximum_key_count(self):
        for kind, entry in ((0x068A, struct.pack("<IH", 0x30210001, 250)),
                            (0x068B, struct.pack("<I", 0x30210001))):
            full = bytes(4) + entry * 64
            self.assertEqual(len(decode(kind, memoryview(full)).blocks), 64)
            self.assertIsNone(decode(kind, memoryview(full + entry)))

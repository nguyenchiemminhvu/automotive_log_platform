import json
import socket
import struct
import tempfile
import unittest
from datetime import timezone
from pathlib import Path

from backend.parsers import SourcePosition, detect_format, iter_records, source_text
from backend.pcap import packet_text


def dlt(payload, count, flags=0x31, extra=b"\x00\x00\x27\x10", verbose=True, *,
        subtype=4, seconds=1, micros=123456, ecu=b"ECU1", counter=33, app=b"GNSS", ctx=b"POS "):
    storage = b"DLT\x01" + struct.pack("<Ii4s", seconds, micros, ecu)
    ext = struct.pack("!BB4s4s", (subtype << 4) | verbose, count, app, ctx)
    body = extra + ext + payload
    return storage + struct.pack("!BBH", flags, counter, len(body) + 4) + body


def capture(*frames, link=1, order="<", nano=False):
    magic = 0xa1b23c4d if nano else 0xa1b2c3d4
    buf = bytearray(struct.pack(order + "IHHIIII", magic, 2, 4, 0, 0, 65535, link))
    for i, packet in enumerate(frames):
        buf += struct.pack(order + "IIII", 10 - i, 250000, len(packet), len(packet)) + packet
    return bytes(buf)


def ng_section(order, data, binary_clock):
    def block(kind, body):
        body += b"\0" * (-len(body) % 4)
        length = len(body) + 12
        return struct.pack(order + "II", kind, length) + body + struct.pack(order + "I", length)

    section = block(0x0a0d0d0a, struct.pack(order + "IHHq", 0x1a2b3c4d, 1, 0, -1))
    interface = struct.pack(order + "H2xI", 101, 65535)
    opts = struct.pack(order + "HHB3xHHq", 9, 1, 0x8a if binary_clock else 9, 14, 8, -3)
    tick = 4608 if binary_clock else 4_500_000_000
    packet = struct.pack(order + "IIIII", 1, tick >> 32, tick & 0xffffffff, len(data), len(data))
    return (section + block(1, interface) + block(1, interface + opts) + block(6, packet + data)
            + block(3, struct.pack(order + "I", len(data)) + data))


def someip(data, service=0x1234, method=0x8012, kind=2):
    return struct.pack("!HHIHHBBBB", service, method, 8 + len(data), 0x4321, 9, 1, 4, kind, 0) + data


def ip(data, protocol=17, fragment=0):
    # Include a four-byte IP option; transport must not be assumed to start at byte 20.
    return struct.pack("!BBHHHBBHII4x", 0x46, 0, len(data) + 24, 7, fragment, 64, protocol,
                       0, 0x0a000001, 0x0a000002) + data


def udp(data):
    return struct.pack("!HHHH", 1921, 1922, 8 + len(data), 0) + data


def tcp(data, seq, port=30001, flags=0x18):
    return ip(struct.pack("!HHIIBBH4x", port, 3210, seq & 0xffffffff, 123,
                          0x50, flags, 4096) + data, protocol=6)


class ParserTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "upload"

    def records(self, data, fmt):
        self.path.write_bytes(data)
        progress = []
        lines = list(iter_records(self.path, fmt, progress.append))
        self.assertEqual(progress[-1], len(data))
        self.assertEqual(progress, sorted(set(progress)))
        if fmt in ("PCAP", "CSV"):
            rows = []
            for line in lines:
                self.assertNotIn("\n", line)
                row = json.loads(line)
                self.assertFalse(any(isinstance(value, (dict, list)) for value in row.values()))
                rows.append(row)
            return rows
        return lines

    def packets(self, *frames):
        return self.records(capture(*frames, link=101), "PCAP")

    def test_content_detection_and_raw_text(self):
        self.assertEqual(detect_format("file.dlt", capture()), "PCAP")
        self.assertEqual(detect_format("file.csv", b"DLT\x01"), "DLT")
        self.assertEqual(detect_format("file.UBX", b"$GPGGA,123519"), "UBX")
        self.assertEqual(detect_format("file.bin", b"\xb5\x62\x01\x07"), "UBX")
        self.assertEqual(detect_format("file.NMEA", b"$GPGGA,123519"), "NMEA")
        self.assertEqual(detect_format("file", b"$GPGGA,123519"), "TEXT")
        self.assertEqual(detect_format("file", b"time;rpm\n0;30\n"), "CSV")
        self.assertEqual(detect_format("file.log", b"value: 1, 2, 3"), "TEXT")
        self.assertEqual(self.records(b"  [x] \r\n\n$GPGGA,1,2\nlast", "TEXT"),
                         ["  [x] ", "", "$GPGGA,1,2", "last"])

    def test_cancel_while_scanning_corrupt_prefix(self):
        self.path.write_bytes(b"?" * 500000 + dlt(b"", 0))
        offsets = []

        def cancel(offset):
            offsets.append(offset)
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            next(iter_records(self.path, "DLT", cancel))
        self.assertTrue(0 < offsets[0] < 500000)

    def test_csv_quoted_rows_and_clocks(self):
        first, second = self.records(b'\xef\xbb\xbftimestamp;"note,a,b,c,d";rpm;rpm\r\n'
                                     b'1970-01-01T01:00:02.125+01:00;"1\r\n2";100;101\r\n'
                                     b'unknown;idle;0;0\r\n', "CSV")
        self.assertEqual(first["timestamp"], 2.125)
        self.assertEqual(first["note,a,b,c,d"], "1\r\n2")
        self.assertEqual((first["rpm"], first["rpm_2"]), ("100", "101"))
        self.assertIsNone(second["timestamp"])
        self.assertEqual(second["source_timestamp"], "unknown")
        self.assertEqual(self.records(b"Time [ms]\tspeed\n125\t8\n", "CSV")[0]["timestamp"], .125)
        with self.assertRaisesRegex(ValueError, "CSV"):
            self.records(b'a,b\n"unterminated,b\n', "CSV")

    def test_split_csv_calendar_and_submicrosecond_time(self):
        rows = self.records(b"Date;Time;signal\n1970/01/01;23:59:59.123456789;10\n"
                            b"1970/01/02;00:00:00.25;11\n", "CSV")
        self.assertAlmostEqual(rows[0]["timestamp"], 86399.123456789, places=9)
        self.assertEqual(rows[1]["timestamp"], 86400.25)

    def test_dlt_little_endian_string_pair_and_corrupt_recovery(self):
        args = struct.pack("<IH5sId", 0x200, 5, b"LAT=\0", 0x84, -33.5)
        valid = dlt(args, 2)
        bad = valid[:18] + b"\x00\x04"
        first, second = self.records(b"!" * 65534 + valid + bad + valid + valid[:-3], "DLT")
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("1970-01-01T00:00:01.123456Z [DLT] [GNSS] [POS] LAT=-33.5"))
        self.assertIn("message_timestamp_seconds=1.0", first)
        self.assertIn("payload_hex=" + args.hex(), first)

    def test_dlt_optional_headers_named_variable_and_array(self):
        args = struct.pack("!IHH4s2sh", 0x822, 4, 2, b"rpm\0", b"r\0", -24)
        args += struct.pack("!IHHBBB", 0x141, 1, 3, 2, 4, 6)
        head = struct.pack("!4sII", b"ECU2", 5, 90000)
        text, = self.records(dlt(args, 2, flags=0x3f, extra=head), "DLT")
        for field in ("rpm=-24 (r)", "[2, 4, 6]", "session_id=5", "ecu_id=ECU2", "message_timestamp_ticks=90000"):
            self.assertIn(field, text)

    def test_viewer_copy_with_embedded_newlines_and_missing_optional_headers(self):
        payload = b'lat=12\r\nlon=34\0'
        frame = dlt(struct.pack('<IH', 0x200, len(payload)) + payload, 1, flags=0x21, extra=b'')
        self.assertEqual(source_text(frame, 'DLT', timezone.utc),
                         '1970/01/01 00:00:01.123456 33 ECU1 GNSS POS log info verbose 1\n\nlat=12\r\nlon=34')
        self.assertIn(r'lat=12\r\nlon=34', self.records(frame, 'DLT')[0])

    def test_dlt_deduplicates_matching_info_debug_pairs(self):
        arg = lambda text: struct.pack("<IH", 0x200, len(text) + 1) + text.encode() + b"\0"
        same = arg("LAT=16.05")
        other = arg("OTHER=1")
        raw_nv = struct.pack("<I", 7) + b"fix\0"
        frames = [
            # 1-2: INFO before DEBUG with different counter, ECU ticks, and WTMS presence.
            dlt(same, 1, flags=0x31, extra=struct.pack("!I", 10000), subtype=4, seconds=10, micros=0, counter=1),
            dlt(same, 1, flags=0x21, extra=b"", subtype=5, seconds=10, micros=0, counter=2),
            # 3: non-overlapping 10 Hz DEBUG stays.
            dlt(same, 1, subtype=5, seconds=10, micros=100000, counter=3),
            # 4-6: DEBUG before INFO with an interleaved record in between -> keeps 5 and 6.
            dlt(same, 1, extra=struct.pack("!I", 20000), subtype=5, seconds=11, micros=0, counter=4),
            dlt(other, 1, subtype=5, seconds=11, micros=0, counter=5),
            dlt(same, 1, extra=struct.pack("!I", 20002), subtype=4, seconds=11, micros=0, counter=6),
            # 7-8: 1 microsecond apart -> distinct timestamps, both stay.
            dlt(same, 1, subtype=4, seconds=12, micros=0, counter=7),
            dlt(same, 1, subtype=5, seconds=12, micros=1, counter=8),
            # 9-10: same-level repeats stay.
            dlt(same, 1, subtype=5, seconds=13, micros=0, counter=9),
            dlt(same, 1, subtype=5, seconds=13, micros=0, counter=10),
            # 11-13: two DEBUGs + one INFO -> drops one DEBUG, keeps one DEBUG and INFO.
            dlt(same, 1, subtype=5, seconds=14, micros=0, counter=11),
            dlt(same, 1, subtype=5, seconds=14, micros=0, counter=12),
            dlt(same, 1, subtype=4, seconds=14, micros=0, counter=13),
            # 14-16: one INFO + two DEBUGs -> keeps INFO and second DEBUG.
            dlt(same, 1, subtype=4, seconds=15, micros=0, counter=14),
            dlt(same, 1, subtype=5, seconds=15, micros=0, counter=15),
            dlt(same, 1, subtype=5, seconds=15, micros=0, counter=16),
            # 17-18: WARN + INFO and different context stay.
            dlt(same, 1, subtype=3, seconds=16, micros=0, counter=17),
            dlt(same, 1, subtype=4, seconds=16, micros=0, counter=18),
            dlt(same, 1, subtype=5, seconds=16, micros=0, counter=19, ctx=b"ALT "),
            # 20-21: non-verbose DEBUG + INFO pair -> keeps INFO.
            dlt(raw_nv, 0, verbose=False, subtype=5, seconds=17, micros=0, counter=20),
            dlt(raw_nv, 0, verbose=False, subtype=4, seconds=17, micros=0, counter=21),
        ]
        blob = b"".join(frames)
        self.path.write_bytes(blob)
        pos = SourcePosition()
        seen = []
        for text in iter_records(self.path, "DLT", lambda _: None, position=pos):
            seen.append((pos.line_no, pos.offset, pos.size, text))
        self.assertEqual([line for line, *_ in seen],
                         [1, 3, 5, 6, 7, 8, 9, 10, 12, 13, 14, 16, 17, 18, 19, 21])
        for line, offset, size, text in seen:
            self.assertEqual(blob[offset:offset + size], frames[line - 1])
            self.assertIn(f"message_counter={line}", text)

    def test_dlt_deduplication_window_is_bounded(self):
        payload = struct.pack("<IH", 0x200, 5) + b"MSG\0\0"
        filler = struct.pack("<IH", 0x200, 40000) + b"x" * 39999 + b"\0"
        frames = [dlt(payload, 1, subtype=5, seconds=20, micros=0, counter=1)]
        frames.extend(dlt(filler, 1, subtype=4, seconds=20, micros=i + 1, counter=2) for i in range(28))
        frames.append(dlt(payload, 1, subtype=4, seconds=20, micros=0, counter=3))
        records = self.records(b"".join(frames), "DLT")
        self.assertEqual(len(records), len(frames))

    def test_dlt_unknown_argument_and_nonverbose(self):
        raw = struct.pack("<I", 14) + b"power on\0"
        bad, plain = self.records(dlt(b"\x00\x02\x00\x00\xff\x7f", 1) + dlt(raw, 0, verbose=False), "DLT")
        self.assertIn("decode_error=truncated_argument", bad)
        self.assertIn("message_id=14", plain)
        self.assertIn("power on", plain)
        self.assertIn(raw.hex(), plain)

    def test_dlt_sorts_by_client_utc_then_monotonic_and_tracks_lifecycles(self):
        arg = lambda text: struct.pack("<IH", 0x200, len(text) + 1) + text.encode() + b"\0"
        frames = [
            # Boot 1: suspend/resume burst sharing identical client UTC (100.0s), arriving out of tick order.
            dlt(arg("b1_late"), 1, extra=struct.pack("!I", 452709), seconds=100, micros=0, counter=1),
            dlt(arg("b1_early"), 1, extra=struct.pack("!I", 442709), seconds=100, micros=0, counter=2),
            # Boot 2 after reboot: later client UTC (120.0s) with monotonic ticks reset near 0.
            dlt(arg("b2_second"), 1, extra=struct.pack("!I", 15000), seconds=120, micros=0, counter=3),
            dlt(arg("b2_first"), 1, extra=struct.pack("!I", 5000), seconds=120, micros=0, counter=4),
        ]
        self.path.write_bytes(b"".join(frames))
        pos = SourcePosition()
        seen = []
        for text in iter_records(self.path, "DLT", lambda _: None, position=pos):
            seen.append((pos.line_no, json.loads(pos.dlt_clock), text))

        # Sorted by client UTC first (100s before 120s), then monotonic ticks.
        self.assertEqual([line for line, _, _ in seen], [2, 1, 4, 3])
        self.assertEqual([clock[3] for _, clock, _ in seen], [1, 1, 2, 2])
        # Boot 1 uses exact monotonic seconds; boot 2 is offset monotonically after boot 1's high-water mark.
        self.assertAlmostEqual(seen[0][1][2], 44.2709, places=4)
        self.assertAlmostEqual(seen[1][1][2], 45.2709, places=4)
        self.assertAlmostEqual(seen[2][1][2], 45.2710 + 0.5000, places=4)
        self.assertAlmostEqual(seen[3][1][2], 45.2710 + 1.5000, places=4)
        # Intra-lifecycle delta in boot 2 equals exact monotonic tick delta (1.0s).
        self.assertAlmostEqual(seen[3][1][2] - seen[2][1][2], 1.0, places=4)

    def test_classic_clocks_raw_ip_and_multiple_messages(self):
        pkt = ip(udp(someip(b"abc") + someip(b"", method=1, kind=0)))
        for order in ("<", ">"):
            for nano in (False, True):
                with self.subTest(order=order, nano=nano):
                    data = capture(pkt, link=101, order=order, nano=nano)
                    self.assertEqual(detect_format("upload", data[:4]), "PCAP")
                    event, request = self.records(data, "PCAP")
                    self.assertEqual(event["timestamp"], 10.00025 if nano else 10.25)
                    self.assertEqual(event["src_ip"], "10.0.0.1")
                    self.assertEqual(event["dst_port"], 1922)
                    self.assertEqual(event["event_id"], "0x8012")
                    self.assertEqual(event["client_id"], "0x4321")
                    self.assertEqual(event["session_id"], "0x0009")
                    self.assertEqual(event["payload_hex"], "616263")
                    self.assertEqual(request["message_type_name"], "REQUEST")
                    self.assertEqual(request["payload_hex"], "")

    def test_pcapng_interfaces_sections_padding_and_simple_packets(self):
        packet = ip(udp(b"raw"))
        data = ng_section("<", packet, True) + ng_section(">", packet, False)
        self.assertEqual(detect_format("log", data[:4]), "PCAP")
        result = self.records(data, "PCAP")
        self.assertEqual([p["timestamp"] for p in result], [1.5, None, 1.5, None])
        self.assertEqual([p["interface_id"] for p in result], [1, 0, 1, 0])
        self.assertEqual([p["payload_hex"] for p in result], ["726177"] * 4)
        self.assertEqual(packet_text(result[1], timezone.utc, None), '2\t10.0.0.1:1921\t10.0.0.2:1922\tUDP\t35\traw')

    def test_interrupted_capture_keeps_decodable_data(self):
        packet = ip(udp(b"abc"))
        complete, interrupted = self.records(capture(packet, packet, link=101)[:-1], "PCAP")
        self.assertEqual(complete["payload_hex"], "616263")
        self.assertEqual(interrupted["payload_hex"], "6162")
        self.assertEqual(interrupted["truncated"], 1)
        self.assertIn("decode_error", interrupted)
        complete, interrupted = self.records(ng_section("<", packet, False)[:-2], "PCAP")
        self.assertEqual(complete["timestamp"], 1.5)
        self.assertEqual(interrupted["payload_hex"], "616263")
        self.assertIn("decode_error", interrupted)

    def test_ipv6_fragment_followed_by_destination_options(self):
        raw = struct.pack("!BB6x", 17, 0) + udp(someip(b"IPv6"))

        def fragment(bits, data):
            return struct.pack("!IHBB32xBxHI", 6 << 28, 8 + len(data), 44, 64, 60, bits, 99) + data

        rows = self.packets(fragment(1, raw[:24]), fragment(24, raw[24:]))
        self.assertEqual(rows[1]["ip_reassembled"], 1)
        self.assertEqual(rows[1]["method_id"], "0x8012")
        self.assertEqual(rows[1]["payload_hex"], b"IPv6".hex())

    def test_vlan_stack_ipv6_extensions_and_trailing_padding(self):
        body = struct.pack("!BB6x", 17, 0) + udp(someip(b"x"))
        addr = socket.inet_pton(socket.AF_INET6, "2001:db8::1")
        header = struct.pack("!IHBB16s16s", 6 << 28, len(body), 0, 42, addr, addr)
        vlan = struct.pack("!12xHHHHH", 0x88a8, (5 << 13) | 23, 0x9100, 42, 0x86dd)
        row, = self.records(capture(vlan + header + body + b"padding"), "PCAP")
        self.assertEqual((row["vlan_id"], row["vlan_pcp"], row["vlan_2_id"]), (23, 5, 42))
        self.assertEqual(row["dst_ip"], "2001:db8::1")
        self.assertEqual(row["payload_hex"], "78")

    def test_out_of_order_ip_fragments_and_duplicate(self):
        data = udp(someip(b"complete"))
        last = ip(data[16:], fragment=2)
        rows = self.packets(last, last, ip(data[:16], fragment=0x2000))
        decoded = [row for row in rows if "service_id" in row]
        self.assertEqual([r["packet_no"] for r in decoded], [3])
        self.assertEqual(decoded[0]["payload_hex"], b"complete".hex())

    def test_tcp_reordering_wraparound_retransmission_and_port_scope(self):
        data = someip(b"first") + someip(b"second")
        seq = 0xfffffffa
        rows = self.packets(tcp(b"", seq - 1, flags=2), tcp(data[:6], seq),
                            tcp(data[12:], seq + 12), tcp(someip(b"other"), seq, port=30002),
                            tcp(data[6:12], seq + 6), tcp(data, seq))
        decoded = [(r["packet_no"], bytes.fromhex(r["payload_hex"])) for r in rows if "service_id" in r]
        self.assertEqual(decoded, [(4, b"other"), (5, b"first"), (5, b"second")])
        self.assertEqual(rows[-1]["tcp_retransmission"], 1)
        self.assertEqual(rows[-1]["tcp_ack"], 123)

    def test_tcp_partial_overlap_then_new_connection(self):
        data = someip(b"longer payload")
        rows = self.packets(tcp(data[:17], 80), tcp(data[14:], 94), tcp(b"", 79, flags=2), tcp(data, 80))
        self.assertEqual([r["packet_no"] for r in rows if "service_id" in r], [2, 4])
        self.assertEqual(rows[1]["payload_hex"], data[16:].hex())

    def test_tcp_capture_gap_does_not_hide_later_messages(self):
        first = someip(b"lost tail")
        rows = self.packets(tcp(first[:18], 42), tcp(someip(b"received"), 42 + len(first)))
        self.assertEqual(rows[1]["tcp_gap"], len(first) - 18)
        self.assertEqual(rows[1]["protocol"], "SOME/IP")
        self.assertEqual(rows[1]["payload_hex"], b"received".hex())

    def test_someip_tp_reassembly_and_alignment(self):
        def part(offset_flags, body):
            return ip(udp(someip(struct.pack("!I", offset_flags) + body, kind=0x22)))

        last, done, bad = self.packets(part(16, b"end"), part(1, b"a" * 16), part(1, b"short"))
        self.assertEqual(last["tp_offset"], 16)
        self.assertEqual(done["payload_hex"], (b"a" * 16 + b"end").hex())
        self.assertEqual(done["tp_reassembled"], 1)
        self.assertIn("fragment", bad["decode_error"])

    def test_discovery_entries_option_runs_and_unknown_option(self):
        entries = struct.pack("!BBBBHHII", 1, 0, 2, 0x21, 0x42, 7, 0x01000003, 4)
        entries += struct.pack("!BBBBHHII", 6, 0, 0, 0x10, 0x42, 7, 0x01000003, 0x00120009)
        options = struct.pack("!HBxI xBH", 9, 4, 0xc0000201, 17, 30490)
        options += struct.pack("!HBxHH", 5, 2, 4, 7) + b"\0\x02\xaa\0\x44"
        sd = struct.pack("!B3xI", 0xc0, len(entries)) + entries + struct.pack("!I", len(options)) + options
        good, bad = self.packets(*(ip(udp(someip(payload, 0xffff, 0x8100))) for payload in (sd, sd[:-1])))
        self.assertEqual(good["sd_valid"], 1)
        self.assertEqual(good["sd_entry_0_type_name"], "OfferService")
        self.assertEqual(good["sd_entry_0_ttl"], 3)
        self.assertEqual(good["sd_entry_0_option_index_2"], 2)
        self.assertEqual(good["sd_entry_1_eventgroup_id"], "0x0009")
        self.assertEqual(good["sd_entry_1_counter"], 2)
        self.assertEqual(good["sd_option_0_address"], "192.0.2.1")
        self.assertEqual(good["sd_option_0_port"], 30490)
        self.assertEqual(good["sd_option_1_weight"], 7)
        self.assertEqual(good["sd_option_2_value_hex"], "0044")
        self.assertEqual(bad["sd_valid"], 0)
        self.assertEqual(bad["payload_hex"], sd[:-1].hex())

    def test_discovery_ipv6_endpoint_configuration_and_nack(self):
        entry = struct.pack("!BBBBHHII", 7, 0, 0, 0x20, 4, 5, 0x01000000, 0x00030011)
        address = socket.inet_pton(socket.AF_INET6, "ff02::1")
        opts = struct.pack("!HBx16sxBH", 21, 0x16, address, 17, 30001)
        opts += b"\x00\x08\x01\x00\x05key=x\x00"
        payload = struct.pack("!B3xI", 0x40, len(entry)) + entry + struct.pack("!I", len(opts)) + opts
        row, = self.packets(ip(udp(someip(payload, 0xffff, 0x8100))))
        self.assertEqual(row["sd_entry_0_type_name"], "SubscribeEventgroupNack")
        self.assertEqual(row["sd_option_0_address"], "ff02::1")
        self.assertEqual(row["sd_option_1_configuration"], "key=x")

    def test_malformed_packet_and_length_recovery(self):
        invalid = bytearray(someip(b""))
        invalid[4:8] = b"\xff" * 4
        truncated, recovered = self.packets(b"\x45", ip(udp(invalid + someip(b"ok"))))
        self.assertIn("decode_error", truncated)
        self.assertEqual(recovered["payload_hex"], b"ok".hex())
        with self.assertRaisesRegex(ValueError, "oversized"):
            self.records(capture() + struct.pack("<IIII", 0, 1, 0xffffffff, 20), "PCAP")

    def test_socketcan_and_nmea_in_cooked_capture(self):
        frame = struct.pack("!IB3x8s", 0x80002345, 2, b"\x0a\x1a")
        can, = self.records(capture(frame, link=227), "PCAP")
        self.assertEqual((can["can_id"], can["can_extended"], can["payload_hex"]), (0x2345, 1, "0a1a"))
        data = b"$GNGGA,120000,3450.000,S,12330.000,W,1,12,0.7,10.5,M\r\n"
        nmea, = self.records(capture(bytes(14) + b"\x08\x00" + ip(udp(data)), link=113), "PCAP")
        self.assertAlmostEqual(nmea["lat"], -34 - 50 / 60)
        self.assertEqual(nmea["lon"], -123.5)
        self.assertEqual(nmea["altitude"], 10.5)

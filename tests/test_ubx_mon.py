import struct
import unittest

from backend.ubx_mon import decode


class MonitoringTests(unittest.TestCase):
    def message(self, kind, data, name):
        payload = memoryview(data)
        msg = decode(kind, payload)
        self.assertEqual(msg.name, name)
        self.assertIsNone(msg.itow_ms)
        if data:
            self.assertIsNone(decode(kind, payload[:-1]))
        self.assertIsNone(decode(kind, memoryview(data + b"\0")))
        return msg

    def test_io_count_inferred_without_losing_ports(self):
        empty = self.message(0x0A02, b"", "MON-IO")
        self.assertEqual(empty.fields["n_ports"], 0)
        self.assertIsNone(empty.blocks)
        data = b"".join(struct.pack("<II4HI", 0xABCDEF00 + i, 100 + i, 2, 3, 4, 500, 0xFFFFFFFF)
                        for i in range(9))
        msg = self.message(0x0A02, data, "MON-IO")
        self.assertEqual(msg.fields["n_ports"], 9)
        self.assertEqual(msg.blocks[8], {"port": 8, "rx_bytes": 0xABCDEF08, "tx_bytes": 108,
                                        "parity_errs": 2, "framing_errs": 3, "overrun_errs": 4, "break_cond": 500})

    def test_version_extensions_and_terminators(self):
        header = struct.pack("<30s10s", b"CORE 2.01\0ignored", b"0123456789")
        self.assertIsNone(self.message(0x0A04, header, "MON-VER").blocks)
        data = header + struct.pack("<30s30s30s", b"PROTVER=32.0", b"M" * 30, b"\xff")
        msg = self.message(0x0A04, data, "MON-VER")
        self.assertEqual(msg.fields, {"sw_version": "CORE 2.01", "hw_version": "0123456789"})
        self.assertEqual(msg.blocks, [{"extension": "PROTVER=32.0"}, {"extension": "M" * 30}, {"extension": "\ufffd"}])

    def test_parse_counters_are_port_major_then_skipped(self):
        data = struct.pack("<48H6I", *range(300, 348), *range(100000, 100006))
        msg = self.message(0x0A06, data, "MON-MSGPP")
        self.assertEqual([(p["port"], p["msg_0"], p["msg_7"], p["skipped"]) for p in msg.blocks],
                         [(i, 300 + 8 * i, 307 + 8 * i, 100000 + i) for i in range(6)])

    def test_buffer_arrays_and_per_target_transmit_errors(self):
        queues = struct.pack("<6H12B", *range(4096, 4102), *range(11, 17), *range(81, 87))
        rx = self.message(0x0A07, queues, "MON-RXBUF")
        self.assertEqual(rx.blocks, [{"target": i, "pending": 4096 + i, "usage": 11 + i, "peak_usage": 81 + i}
                                     for i in range(6)])
        tx_data = queues + bytes((63, 98, 0xA1, 0xFF))
        tx = self.message(0x0A08, tx_data, "MON-TXBUF")
        self.assertEqual(tx.fields, {"t_used": 63, "t_peak": 98, "errors": 0xA1, "limit": 33,
                                     "mem_error": 0, "alloc_error": 1})
        self.assertEqual([q["limit_reached"] for q in tx.blocks], [1, 0, 0, 0, 0, 1])
        self.assertEqual(tx.blocks[4]["pending"], 4100)
        self.assertIsNone(decode(0x0A08, memoryview(queues)))
        self.assertIsNone(decode(0x0A07, memoryview(tx_data)))

    def test_legacy_pin_and_antenna_status(self):
        data = bytearray(b"\xff" * 60)
        struct.pack_into("<4I2H3B", data, 0, 11, 12, 13, 14, 220, 3200, 2, 1, 0x19)
        struct.pack_into("<I17sB", data, 24, 0x80000008, bytes(range(17)), 190)
        struct.pack_into("<3I", data, 48, 101, 102, 103)
        msg = self.message(0x0A09, data, "MON-HW")
        self.assertEqual(msg.fields, {"pin_sel": 11, "pin_bank": 12, "pin_dir": 13, "pin_val": 14,
                                      "noise_per_ms": 220, "agc_cnt": 3200, "a_status": 2, "a_power": 1,
                                      "flags": 0x19, "rtc_calib": 1, "safe_boot": 0, "jamming_state": 2,
                                      "xtal_absent": 1, "used_mask": 0x80000008, "vp": bytes(range(17)).hex(),
                                      "jam_ind": 190, "pin_irq": 101, "pull_h": 102, "pull_l": 103})

    def test_legacy_radio_signed_offsets_and_configuration(self):
        data = bytearray(28)
        struct.pack_into("<bBbBB", data, 0, -128, 255, -34, 177, ord("f"))
        struct.pack_into("<I", data, 8, 0xAA000012)
        struct.pack_into("<I", data, 20, 0xBB000023)
        msg = self.message(0x0A0B, data, "MON-HW2")
        self.assertEqual(msg.fields, {"ofs_i": -128, "mag_i": 255, "ofs_q": -34, "mag_q": 177,
                                      "cfg_source": 102, "low_lev_cfg": 0xAA000012, "post_status": 0xBB000023})

    def test_awake_bit_ignores_other_flags(self):
        for flags, awake in ((0xFE, 0), (0x81, 1)):
            msg = self.message(0x0A21, bytes([flags]), "MON-RXR")
            self.assertEqual(msg.fields, {"flags": flags, "awake": awake})

    def test_patch_version_and_location(self):
        data = struct.pack("<HH8I", 0x0102, 2, 0xFFFFFFFB, 12, 123, 456, 6, 7, 0xFEDCBA98, 0xDEADBEEF)
        msg = self.message(0x0A27, data, "MON-PATCH")
        self.assertEqual(msg.fields, {"version": 0x0102, "n_entries": 2})
        self.assertEqual((msg.blocks[0]["activated"], msg.blocks[0]["location"]), (1, 1))
        self.assertEqual(msg.blocks[1], {"patch_info": 6, "activated": 0, "location": 3, "comparator": 7,
                                         "patch_address": 0xFEDCBA98, "patch_data": 0xDEADBEEF})
        self.assertIsNone(decode(0x0A27, memoryview(struct.pack("<HH", 1, 258) + data[4:])))

    def test_gnss_masks_are_independent(self):
        msg = self.message(0x0A28, struct.pack("<5B3x", 1, 15, 3, 9, 2), "MON-GNSS")
        f = msg.fields
        self.assertEqual((f["supported"], f["default_gnss"], f["enabled"], f["simultaneous"]), (15, 3, 9, 2))
        self.assertEqual((f["beidou_supported"], f["gps_default"], f["glonass_enabled"], f["galileo_enabled"]),
                         (1, 1, 0, 1))

    def test_sensor_and_result_groups_have_independent_lengths(self):
        sensors = bytes((3, 0x92, 3, 0, 15, 0x1A, 2, 65))
        results = struct.pack("<4Hi4Hi", 3, 16, 2, 0xFFFF, -123456, 0xABCD, 25, 8, 0, 1)
        msg = self.message(0x0A2F, bytes((1, 2, 2, 255)) + sensors + results, "MON-SPT")
        self.assertEqual(msg.fields, {"version": 1, "num_sensor": 2, "num_res": 2})
        first, second, offset, decision = msg.blocks
        self.assertEqual(first, {"block_type": "sensor", "sensor_id": 3, "drv_ver": 0x92, "drv_ver_maj": 2,
                                 "drv_ver_min": 9, "test_state": 3, "drv_file_name": 0})
        self.assertEqual((second["sensor_id"], second["drv_file_name"]), (15, 65))
        self.assertEqual(offset, {"block_type": "result", "sensor_id_res": 3, "sensor_type": 16,
                                  "res_type": 2, "value": -123456})
        self.assertEqual((decision["sensor_id_res"], decision["value"]), (0xABCD, 1))
        self.assertEqual(self.message(0x0A2F, bytes((1, 0, 2, 0)) + results, "MON-SPT").blocks, [offset, decision])
        self.assertEqual(self.message(0x0A2F, bytes((1, 2, 0, 0)) + sensors, "MON-SPT").blocks, [first, second])
        for counts in ((1, 2), (2, 1), (3, 2), (2, 3)):
            self.assertIsNone(decode(0x0A2F, memoryview(bytes((1, *counts, 0)) + sensors + results)))

    def test_spectrum_keeps_all_bins_and_path_metadata(self):
        bins = bytes(range(256))
        first = bins + struct.pack("<IIIB3x", 128000000, 500000, 1575420000, 35)
        second = bins[::-1] + struct.pack("<IIIB3x", 32000000, 125000, 0xABCDEF01, 27)
        msg = self.message(0x0A31, bytes((0, 2, 255, 255)) + first + second, "MON-SPAN")
        self.assertEqual(msg.fields["num_rf_blocks"], 2)
        self.assertEqual(msg.blocks, [{"spectrum": bins.hex(), "span": 128000000, "res": 500000,
                                       "center": 1575420000, "pga": 35},
                                      {"spectrum": bins[::-1].hex(), "span": 32000000, "res": 125000,
                                       "center": 0xABCDEF01, "pga": 27}])

    def test_communication_slots_follow_header_protocol_order(self):
        data = bytearray(88)
        data[:8] = bytes((0, 2, 0x82, 255, 5, 1, 0, 255))
        struct.pack_into("<H", data, 8, 0x100)
        struct.pack_into("<HHIBB", data, 48, 0x200, 300, 0xAABBCCDD, 11, 18)
        struct.pack_into("<HIBBH", data, 58, 400, 0xEEFF0011, 22, 33, 512)
        struct.pack_into("<4H", data, 68, 101, 202, 303, 404)
        struct.pack_into("<I", data, 84, 65539)
        msg = self.message(0x0A36, data, "MON-COMMS")
        self.assertEqual(msg.fields, {"version": 0, "n_ports": 2, "tx_errors": 0x82, "tx_error_mem": 0,
                                      "tx_error_alloc": 1, "prot_ids_0": 5, "prot_ids_1": 1,
                                      "prot_ids_2": 0, "prot_ids_3": 255})
        self.assertEqual(msg.blocks[0]["port_id"], 0x100)
        self.assertEqual(msg.blocks[1], {"port_id": 0x200, "tx_pending": 300, "tx_bytes": 0xAABBCCDD,
                                         "tx_usage": 11, "tx_peak_usage": 18, "rx_pending": 400,
                                         "rx_bytes": 0xEEFF0011, "rx_usage": 22, "rx_peak_usage": 33,
                                         "overrun_errs": 512, "msgs_0": 101, "msgs_1": 202, "msgs_2": 303,
                                         "msgs_3": 404, "skipped": 65539})

    def test_pin_masks_and_header_flags(self):
        header = struct.pack("<3B10s9x", 0, 2, 6, b"HW9\0junk")
        pins = struct.pack("<HHBxHHBx", 8, 0x0150, 13, 0x1234, 0x82AB, 37)
        msg = self.message(0x0A37, header + pins, "MON-HW3")
        self.assertEqual(msg.fields, {"version": 0, "n_pins": 2, "flags": 6, "hw_version": "HW9",
                                      "rtc_calib": 0, "safe_boot": 1, "xtal_absent": 1})
        self.assertEqual(msg.blocks[0]["pio_pull_high"], 1)
        self.assertEqual(msg.blocks[1], {"pin_id": 0x1234, "pin_mask": 0x82AB, "vp": 37, "periph_pio": 1,
                                         "pin_bank": 5, "direction": 0, "value": 1, "vp_manager": 0,
                                         "pio_irq": 1, "pio_pull_high": 0, "pio_pull_low": 1})

    def test_radio_paths_include_signed_iq_and_unsigned_magnitudes(self):
        data = bytearray(4 + 3 * 24)
        data[1] = 3
        struct.pack_into("<4BI", data, 52, 2, 0xFD, 3, 1, 0xABCD1234)
        struct.pack_into("<HHBbBbB", data, 64, 456, 8191, 240, -8, 230, -127, 222)
        msg = self.message(0x0A38, data, "MON-RF")
        self.assertEqual(msg.fields["n_blocks"], 3)
        self.assertEqual(msg.blocks[2], {"block_id": 2, "flags": 0xFD, "ant_status": 3, "ant_power": 1,
                                         "post_status": 0xABCD1234, "noise_per_ms": 456, "agc_cnt": 8191,
                                         "jam_ind": 240, "ofs_i": -8, "mag_i": 230, "ofs_q": -127,
                                         "mag_q": 222, "jamming_state": 1})

    def test_empty_groups_and_whole_block_count_mismatches(self):
        for kind, name, header_size, index, stride in (
            (0x0A27, "MON-PATCH", 4, 2, 16), (0x0A2F, "MON-SPT", 4, 1, 4),
            (0x0A31, "MON-SPAN", 4, 1, 272), (0x0A36, "MON-COMMS", 8, 1, 40),
            (0x0A37, "MON-HW3", 22, 1, 6), (0x0A38, "MON-RF", 4, 1, 24),
        ):
            with self.subTest(name=name):
                header = bytearray(header_size)
                if kind in (0x0A27, 0x0A2F):
                    header[0] = 1
                self.assertIsNone(self.message(kind, header, name).blocks)
                self.assertIsNone(decode(kind, memoryview(header + bytes(stride))))
                header[index] = 1
                self.assertIsNone(decode(kind, memoryview(header)))
                self.assertIsNone(decode(kind, memoryview(b"")))

    def test_unknown_monitor_and_wrong_class(self):
        self.assertIsNone(decode(0x0AFF, memoryview(bytes(4))))
        self.assertIsNone(decode(0x0121, memoryview(b"\x01")))

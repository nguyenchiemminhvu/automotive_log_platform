import io
import struct
import unittest

from backend.gnss import track_label
from backend.ubx import ReceiverClock, WEEK_MS, iter_epochs, iter_messages, iter_samples


def frame(kind, payload):
    body = struct.pack(">H", kind) + struct.pack("<H", len(payload)) + payload
    # CK_B is the weighted sum: the first byte contributes once per byte of the body.
    ck_b = sum(i * byte for i, byte in enumerate(reversed(body), 1))
    return b"\xb5\x62" + body + bytes((sum(body) % 256, ck_b % 256))


def pvt(tow, size=92, valid=0, fix=3, flags=1, flags3=0, month=1, nano=-125_000_000):
    data = bytearray(size)
    struct.pack_into("<IH6B", data, 0, tow, 2024, month, 1, 0, 0, 0, valid)
    struct.pack_into("<Ii4B", data, 12, 42, nano, fix, flags, 0xe0, 11)
    struct.pack_into("<4i2I", data, 24, -1220840001, 374219982, 10525, -1250, 1234, 4321)
    struct.pack_into("<5i2IH", data, 48, -3000, 4000, -125, 5000, 12567890, 80, 90500, 123)
    if size == 92:
        struct.pack_into("<H4xihH", data, 78, flags3, 18765001, -214, 37)
    return frame(0x0107, data)


def sat(tow):
    data = struct.pack("<IBB2x", tow, 1, 3)
    return frame(0x0135, data + b"".join(struct.pack("<8xI", flags) for flags in (0x0c, 0x10, 0x18)))


def ins(tow, axes):
    return frame(0x1015, struct.pack("<I4xI6i", 1 | axes << 8, tow, -1500, 1250, 375, 981, -51, 100))


def pos(tow):
    return frame(0x0102, struct.pack("<I4i2I", tow, 10000000, -20000000, 7000, 6000, 2500, 3500))


def vel(tow):
    return frame(0x0112, struct.pack("<I3i2Ii2I", tow, 300, -400, 50, 502, 500, -4700000, 25, 123000))


class UbxTests(unittest.TestCase):
    def records(self, *messages):
        return list(iter_epochs(io.BytesIO(b"".join(messages)), lambda offset: None))

    def test_signed_utc_fraction_position_velocity_and_validity(self):
        clock = ReceiverClock()
        row, = list(iter_epochs(io.BytesIO(pvt(18000, valid=0x0f, flags=0xa3)), lambda _: None, clock=clock))
        self.assertEqual(row["timestamp"], 18.0)
        self.assertEqual(row["utc_s"], 1704067199.875)
        self.assertEqual(clock.week, 2295)
        self.assertEqual((row["itow_ms"], row["utc_fraction_ns"], row["time_acc_ns"]), (18000, -125000000, 42))
        self.assertEqual((row["date_valid"], row["time_valid"], row["time_fully_resolved"]), (1, 1, 1))
        self.assertEqual((row["fix_valid"], row["fix_type"], row["carrier_solution"]), (1, 3, 2))
        self.assertEqual((row["lat"], row["lon"]), (37.4219982, -122.0840001))
        self.assertEqual((row["altitude_m"], row["height_ellipsoid_m"]), (-1.25, 10.525))
        self.assertEqual((row["h_acc_m"], row["v_acc_m"]), (1.234, 4.321))
        self.assertEqual((row["vel_n_mps"], row["vel_e_mps"], row["vel_d_mps"]), (-3, 4, -0.125))
        self.assertEqual((row["speed_mps"], row["speed_acc_mps"]), (5, 0.08))
        self.assertEqual((row["heading_deg"], row["heading_acc_deg"]), (125.6789, 0.905))
        self.assertEqual((row["heading_vehicle_deg"], row["magnetic_declination_deg"]), (187.65001, -2.14))

    def test_exact_i_tow_join_with_late_navigation_and_independent_ins_axes(self):
        dop = frame(0x0104, struct.pack("<I7H", 1000, 111, 999, 333, 444, 555, 666, 777))
        att = frame(0x0105, struct.pack("<I4x3i3I", 1000, -120000, 2000, 3100000, 12, 23, 34))
        first, second = self.records(dop, ins(1000, 0b010001), pos(1000), pvt(2000), pvt(1000), sat(1000),
                                     ins(1001, 0b111111), ins(1000, 0b100100), att, vel(1000), pvt(2000))
        self.assertEqual([first["timestamp"], second["timestamp"]], [1, 2])
        self.assertEqual((first["satellites_used"], first["satellites_visible"]), (11, 3))
        self.assertEqual([first[key] for key in ("gdop", "pdop", "tdop", "vdop", "hdop", "ndop", "edop")],
                         [1.11, 1.23, 3.33, 4.44, 5.55, 6.66, 7.77])
        self.assertEqual((first["lat"], first["vel_n_mps"]), (37.4219982, -3))
        self.assertEqual((first["roll_deg"], first["pitch_deg"], first["yaw_deg"]), (-1.2, 0.02, 31))
        self.assertEqual(first["yaw_acc_deg"], 0.00034)
        self.assertEqual((first["gyro_x_dps"], first["gyro_z_dps"]), (-1.5, 0.375))
        self.assertEqual((first["acc_y_mps2"], first["acc_z_mps2"]), (-0.51, 1))
        self.assertNotIn("gyro_y_dps", first)
        self.assertNotIn("acc_x_mps2", first)
        self.assertNotIn("gyro_x_dps", second)
        self.assertNotIn("satellites_visible", second)

    def test_high_rate_unmatched_ins_cannot_evict_pending_position(self):
        samples = b"".join(ins(t, 0x3f) for t in range(1001, 2100))
        row, = self.records(pvt(1000), samples, sat(1000), ins(1000, 0x02))
        self.assertEqual((row["satellites_visible"], row["gyro_y_dps"]), (3, 1.25))
        self.assertNotIn("acc_z_mps2", row)

    def test_invalid_pvt_cannot_be_overwritten_by_legacy_position(self):
        for options in ({"fix": 0}, {"fix": 5}, {"flags": 0}, {"flags3": 1}):
            with self.subTest(options=options):
                row, = self.records(pvt(500, **options), pos(500))
                self.assertEqual((row["fix_valid"], row["h_acc_m"], row["satellites_used"]), (0, 1.234, 11))
                self.assertTrue({"lat", "lon", "altitude_m", "height_ellipsoid_m"}.isdisjoint(row))
                if "flags3" not in options:
                    self.assertNotIn("speed_mps", row)
                self.assertNotIn("heading_vehicle_deg", row)
                self.assertNotIn("magnetic_declination_deg", row)

    def test_navigation_priority_and_external_sensor_clocks(self):
        secondary = frame(0x2907, pvt(1000)[6:-2])
        dop = frame(0x2904, struct.pack('<I7H', 1000, 100, 200, 300, 400, 500, 600, 700))
        mount = frame(0x1014, struct.pack('<IBBBxIhh', 1000, 1, 5, 0, 12345, -123, 40))
        status = frame(0x1010, struct.pack('<IB7xB2x5B', 1000, 2, 1, 1, 0xc5, 14, 100, 8))
        raw = frame(0x1003, struct.pack('<4xII', 0x85ffffff, 999))
        measurements = frame(0x1002, struct.pack('<IHHIII', 1000, 2 << 11 | 8, 7, 0x05800000, 0x06000002, 700))
        stream = secondary + dop + mount + status + raw + measurements
        row, = self.records(stream)
        self.assertEqual((row['timestamp'], row['lat'], row['hdop']), (1, 37.4219982, 5))
        self.assertEqual((row['fusion_mode'], row['mount_pitch_deg']), (1, -1.23))
        self.assertNotIn('time_tag', row)
        primary, = self.records(stream, pvt(1000, fix=0))
        self.assertEqual(primary['fix_valid'], 0)
        self.assertNotIn('lat', primary)
        sensor, sample, values = list(iter_messages(io.BytesIO(status + raw + measurements), lambda _: None))
        self.assertEqual((sensor.blocks[0]['sensor_type'], sensor.blocks[0]['frequency_hz']), (5, 100))
        self.assertEqual((sample.blocks[0]['data_type'], sample.blocks[0]['data_value']), (0x85, -1))
        self.assertEqual([r['data_value'] for r in values.blocks], [-8388608, 2])
        self.assertEqual(values.fields['calib_ttag_ms'], 700)
        self.assertIsNone(values.clock)
        bad = frame(0x1002, struct.pack('<IHHI', 12, 2 << 11, 1, 0)) + frame(0x1010, status[6:-6])
        fallback = frame(0x1002, struct.pack('<IHHI', 12, 0, 1, 0x05000003))
        valid, = iter_messages(io.BytesIO(bad + fallback), lambda _: None)
        self.assertEqual(valid.blocks, [{'data_value': 3, 'data_type': 5}])

    def test_legacy_navigation_and_no_auxiliary_only_fixes(self):
        status = frame(0x0103, struct.pack("<IBB10x", 6000, 0, 0))
        first, second = self.records(vel(5000), sat(5000), pos(5000), pos(6000), status, vel(7000),
                                     ins(8000, 0x3f), sat(9000))
        self.assertEqual((first["lat"], first["lon"], first["altitude_m"]), (-2, 1, 6))
        self.assertEqual((first["vel_e_mps"], first["speed_mps"], first["speed_3d_mps"]), (-4, 5, 5.02))
        self.assertEqual((first["heading_deg"], first["speed_acc_mps"], first["heading_acc_deg"]), (-47, .25, 1.23))
        self.assertEqual(first["satellites_used"], 2)
        self.assertEqual((second["timestamp"], second["fix_valid"]), (6, 0))
        self.assertNotIn("lat", second)

    def test_undated_week_rollover_and_late_pvt_without_clock_switch(self):
        rows = self.records(sat(250), pvt(250), pvt(604799750, size=84), ins(604799750, 0x08),
                            pvt(1250), pvt(2250), pvt(3250), pvt(4250, valid=3), pvt(250))
        self.assertEqual([r["timestamp"] for r in rows], [-0.25, 0.25, 1.25, 2.25, 3.25, 4.25])
        self.assertEqual(rows[0]["acc_x_mps2"], 9.81)
        self.assertNotIn("heading_vehicle_deg", rows[0])
        self.assertEqual((rows[1]["itow_ms"], rows[1]["satellites_visible"]), (250, 3))

    def test_tracks_follow_constellations_signals_and_sensors_not_block_order(self):
        header = struct.pack('<IBB2x', 1000, 1, 2)
        satellites = frame(0x0135, header + struct.pack('<3B9x3B9x', 0, 7, 40, 2, 7, 38))
        signals = frame(0x0143, header + struct.pack('<3B13x3B13x', 0, 7, 0, 0, 7, 3))
        sensors = frame(0x1003, struct.pack('<4x4I', 0x05000001, 10, 0x06000002, 10))
        marks = frame(0x0274, struct.pack('<BB6x48x', 0, 2))
        for raw, name, labels in [(satellites, 'NAV-SAT', ['GPS 07', 'Galileo 07']),
                                  (signals, 'NAV-SIG', ['GPS 07 · sig 0', 'GPS 07 · sig 3']),
                                  (sensors, 'ESF-RAW', ['Type 5', 'Type 6']),
                                  (marks, 'RXM-TM', ['Block 1', 'Block 2'])]:
            with self.subTest(name=name):
                rows = iter_samples(io.BytesIO(raw), lambda _: None, name)
                self.assertEqual([track_label(row) for row in rows], labels)

    def test_same_week_itow_time_for_early_late_and_repeated_observations_without_pvt(self):
        start, end = 604799750, 250
        raw = frame(0x1003, struct.pack('<4xII', 0x05ffffff, 10))
        timegps = frame(0x0120, struct.pack('<IihbBI', end, 0, 2330, 18, 7, 15))
        stream = sat(start) + pos(start) + ins(0, 63) + timegps + pos(end) + sat(end) + sat(start) + raw
        clock = ReceiverClock()
        first, second = list(iter_epochs(io.BytesIO(stream), lambda _: None, clock=clock))
        self.assertEqual((first['timestamp'], second['timestamp']), (604799.75, 604800.25))
        self.assertEqual(clock.week, 2329)
        self.assertEqual(clock.utc, 315964800 + 2329 * 604800 - 18)
        self.assertEqual((clock.week * WEEK_MS + round(first['timestamp'] * 1000),
                          clock.week * WEEK_MS + round(second['timestamp'] * 1000)),
                         (2329 * WEEK_MS + start, 2330 * WEEK_MS + end))

        def project(name):
            return list(iter_samples(io.BytesIO(stream), lambda _: None, name))

        self.assertEqual([r['timestamp'] for r in project('NAV-POSLLH')], [first['timestamp'], second['timestamp']])
        self.assertEqual([(r['itow_ms'], r['timestamp']) for r in project('NAV-SAT')],
                         [(start, first['timestamp'])] * 3 + [(end, second['timestamp'])] * 3
                         + [(start, first['timestamp'])] * 3)
        self.assertEqual(project('ESF-INS')[0]['timestamp'], 604800.0)
        self.assertIsNone(project('ESF-RAW')[0]['timestamp'])
        undated = list(iter_samples(io.BytesIO(sat(start) + sat(end)), lambda _: None, 'NAV-SAT'))
        self.assertEqual([r['timestamp'] for r in undated], [604799.75] * 3 + [604800.25] * 3)

    def test_replayed_satellites_keep_unwrapped_itow_beyond_pending_window(self):
        stream = b''.join(pos(1000 + i * 100) + sat(1000 + i * 100) for i in range(10)) + sat(1100) + sat(1900)
        epochs = self.records(stream)
        rows = list(iter_samples(io.BytesIO(stream), lambda _: None, 'NAV-SAT'))
        self.assertEqual([r['timestamp'] for r in rows[-6:]], [epochs[1]['timestamp']] * 3 + [epochs[-1]['timestamp']] * 3)

    def test_timeutc_and_timegps_populate_receiver_clock_without_changing_itow_intervals(self):
        utc = frame(0x0121, struct.pack('<IIiH6B', 1000, 10, 500000000, 2024, 1, 1, 0, 0, 0, 7))
        clock = ReceiverClock()
        row, = list(iter_epochs(io.BytesIO(utc + pos(1000)), lambda _: None, clock=clock))
        self.assertEqual(row['timestamp'], 1.0)
        self.assertEqual((clock.week, clock.utc), (2295, 1704067200))
        rows = self.records(pvt(1000, valid=3, month=13), pvt(2000, size=84, valid=3, nano=500000000), pos(3000))
        self.assertEqual([r["timestamp"] for r in rows], [1.0, 2.0, 3.0])

    def test_split_sync_bad_checksums_and_resync_inside_truncated_frame(self):
        class ByteStream(io.BytesIO):
            def read(self, size):
                return super().read(1)

        nmea = b"$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n"
        bad = pvt(1000)
        bad_a = bad[:-2] + bytes((bad[-2] ^ 1, bad[-1]))
        bad_b = bad[:-1] + bytes((bad[-1] ^ 1,))
        data = (b"noise\xb5" + bad_a + nmea + bad_b + pvt(2000) + nmea + frame(0x0a04, pvt(3000))
                + frame(0x0107, bytes(83)) + frame(0x0135, struct.pack("<IBB2x", 2000, 1, 1))
                + b"\xb5\x62\x01\x07\xff\xff" + pvt(4000) + bad[:-3])
        offsets = []
        rows = list(iter_epochs(ByteStream(data), offsets.append))
        self.assertEqual([r["timestamp"] for r in rows], [2, 4])
        self.assertNotIn("satellites_visible", rows[0])
        self.assertEqual(offsets[-1], len(data))
        self.assertEqual(offsets, sorted(set(offsets)))

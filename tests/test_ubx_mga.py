import struct
import unittest

from backend.ubx_mga import decode


class MgaTests(unittest.TestCase):
    def fixed(self, kind, payload, name, **expected):
        data = memoryview(payload)
        msg = decode(kind, data)
        self.assertIsNotNone(msg, name)
        self.assertEqual(msg.name, name)
        for key, value in expected.items():
            self.assertEqual(msg.fields[key], value, f"{name}.{key}")
        self.assertIsNone(decode(kind, data[:-1]), name)
        self.assertIsNone(decode(kind, memoryview(payload + b"\0")), name)
        self.assertIsNone(decode(kind, memoryview(bytes([payload[0], 1]) + payload[2:])), name)
        self.assertIsNone(decode(kind, memoryview(b"\xff" + payload[1:])), name)
        return msg

    def test_gps_and_qzss_share_ephemeris_and_almanac(self):
        eph = bytearray([0xa5] * 68)
        struct.pack_into("<7BbHH", eph, 0, 1, 0, 31, 0xff, 1, 9, 7, -22, 65000, 3000)
        struct.pack_into("<bhi", eph, 13, -5, -1288, -70000)
        struct.pack_into("<hhi", eph, 20, -222, 333, -123456)
        struct.pack_into("<hhII", eph, 28, -1, 2, 0xf0010203, 0xe0123456)
        struct.pack_into("<Hhihh", eph, 40, 45000, -77, -250000, -44, 55)
        struct.pack_into("<3ih", eph, 52, 123456, -234567, -345678, -1000)
        alm = struct.pack("<4BH2BhhI3ihh4x", 2, 0, 5, 63, 50000, 255, 10, -9, -100, 0xf0123456,
                          -300000, 400000, -500000, -55, 66)
        for kind, system in ((0x1300, "GPS"), (0x1305, "QZSS")):
            with self.subTest(system=system):
                msg = self.fixed(kind, eph, f"MGA-{system}-EPH", sv_id=31, fit_interval=1, ura_index=9,
                                 sv_health=7, tgd=-22, iodc=65000, toc=3000, af2=-5, af1=-1288, af0=-70000,
                                 crs=-222, delta_n=333, m0=-123456, cuc=-1, cus=2, e=0xf0010203,
                                 sqrt_a=0xe0123456, toe=45000, cic=-77, omega0=-250000, cis=-44, crc=55,
                                 i0=123456, omega=-234567, omega_dot=-345678, idot=-1000)
                self.assertIsNone(msg.itow_ms)
                self.fixed(kind, alm, f"MGA-{system}-ALM", sv_id=5, sv_health=63, e=50000, alm_wn_a=255,
                           toa=10, delta_i=-9, omega_dot=-100, sqrt_a=0xf0123456, omega0=-300000,
                           omega=400000, m0=-500000, af0=-55, af1=66)

    def test_galileo_orbit_signal_status_and_time_offset(self):
        eph = bytearray([0xff] * 76)
        struct.pack_into("<3BxHhiII", eph, 0, 1, 0, 16, 60000, -15, -80000, 0xf0000001, 0xe0000002)
        struct.pack_into("<4i", eph, 20, 99999, -77777, -33333, -22222)
        struct.pack_into("<7hH", eph, 36, -111, 222, -333, 444, -555, 666, -777, 55555)
        struct.pack_into("<iibBHh", eph, 52, -123456, 234567, -99, 219, 45000, -888)
        struct.pack_into("<4B", eph, 68, 2, 1, 3, 0)
        self.fixed(0x1302, eph, "MGA-GAL-EPH", sv_id=16, iod_nav=60000, delta_n=-15, m0=-80000,
                   e=0xf0000001, sqrt_a=0xe0000002, omega0=99999, i0=-77777, omega=-33333, omega_dot=-22222,
                   i_dot=-111, cuc=222, cus=-333, crc=444, crs=-555, cic=666, cis=-777, toe=55555,
                   af0=-123456, af1=234567, af2=-99, sisa_index_e1_e5b=219, toc=45000, bgd_e1_e5b=-888,
                   health_e1b=2, data_validity_e1b=1, health_e5b=3, data_validity_e5b=0)
        alm = struct.pack("<6BHhH7hBB4x", 2, 0, 7, 0xff, 9, 255, 555, -2, 45678,
                          -3, 4, -5, 6, -7, 8, -9, 1, 2)
        self.fixed(0x1302, alm, "MGA-GAL-ALM", sv_id=7, ioda=9, alm_wn_a=255, toa=555,
                   delta_sqrt_a=-2, e=45678, delta_i=-3, omega0=4, omega_dot=-5, omega=6,
                   m0=-7, af0=8, af1=-9, health_e1b=1, health_e5b=2)
        offset = struct.pack("<B3xhhBB2x", 3, -1234, 4321, 15, 233)
        self.fixed(0x1302, offset, "MGA-GAL-TIMEOFFSET", a0_g=-1234, a1_g=4321, t0_g=15, wn0_g=233)

    def test_beidou_orbit_uses_wide_harmonic_corrections(self):
        eph = bytearray(88)
        struct.pack_into("<6Bh", eph, 0, 1, 0, 18, 255, 1, 35, -999)
        struct.pack_into("<iiIhBB", eph, 8, -123456, 234567, 0xf0010203, -17, 9, 15)
        struct.pack_into("<3Iihh", eph, 24, 0xf1020304, 0xf2030405, 0xf3040506, -98765, 23, -41)
        struct.pack_into("<4i", eph, 44, -70000, 80000, -90000, 100000)
        struct.pack_into("<6i", eph, 60, -110000, 120000, -130000, 140000, -150000, 160000)
        self.fixed(0x1303, eph, "MGA-BDS-EPH", sv_id=18, sat_h1=1, iodc=35, a2=-999, a1=-123456,
                   a0=234567, toc=0xf0010203, tgd1=-17, urai=9, iode=15, toe=0xf1020304, sqrt_a=0xf2030405,
                   e=0xf3040506, omega=-98765, delta_n=23, idot=-41, m0=-70000, omega0=80000,
                   omega_dot=-90000, i0=100000, cuc=-110000, cus=120000, crc=-130000, crs=140000,
                   cic=-150000, cis=160000)
        alm = struct.pack("<6BhII4ihh4x", 2, 0, 29, 255, 130, 100, -23, 0xfa000001, 0xfa000002,
                          -111111, 222222, -333333, 444444, -2000, 3000)
        self.fixed(0x1303, alm, "MGA-BDS-ALM", sv_id=29, wna=130, toa=100, delta_i=-23, sqrt_a=0xfa000001,
                   e=0xfa000002, omega=-111111, m0=222222, omega0=-333333, omega_dot=444444, a0=-2000, a1=3000)

    def test_glonass_signed_channels_vectors_and_time_offsets(self):
        eph = struct.pack("<7Bb6i3bBhBbi4x", 1, 0, 17, 0xff, 8, 1, 2, -128, -100000, 200000, -300000,
                          -400000, 500000, -600000, -7, 8, -9, 90, -1024, 221, -19, -555555)
        self.fixed(0x1306, eph, "MGA-GLO-EPH", sv_id=17, ft=8, b=1, m=2, h=-128, x=-100000, y=200000,
                   z=-300000, dx=-400000, dy=500000, dz=-600000, ddx=-7, ddy=8, ddz=-9, tb=90,
                   gamma=-1024, e=221, delta_tau=-19, tau=-555555)
        alm = struct.pack("<4BHBBhHiiIibbh4x", 2, 0, 6, 0xff, 960, 1, 1, -777, 44000, -123456,
                          -234567, 0xf0010203, -456789, -35, -7, -888)
        self.fixed(0x1306, alm, "MGA-GLO-ALM", sv_id=6, n=960, m=1, c=1, tau=-777, epsilon=44000,
                   delta_i=-234567, t_lambda=0xf0010203, delta_t=-456789, delta_dt=-35, h=-7, omega=-888,
                   **{"lambda": -123456})
        offset = struct.pack("<BBHiihh4x", 3, 0, 1020, -123456, 234567, -765, 432)
        self.fixed(0x1306, offset, "MGA-GLO-TIMEOFFSET", n=1020, tau_c=-123456, tau_gps=234567, b1=-765, b2=432)

    def test_utc_models_have_distinct_week_and_reference_fields(self):
        payload = struct.pack("<B3xiib4Bb2x", 5, -70000, 90000, -3, 77, 188, 222, 6, -2)
        gps = self.fixed(0x1300, payload, "MGA-GPS-UTC", utc_a0=-70000, utc_a1=90000, utc_dt_ls=-3,
                         utc_tot=77, utc_wn_t=188, utc_wn_lsf=222, utc_dn=6, utc_dt_lsf=-2)
        self.assertIsNone(gps.itow_ms)
        self.fixed(0x1302, payload, "MGA-GAL-UTC", a0=-70000, a1=90000, dt_ls=-3, tot=77, wnt=188,
                   wn_lsf=222, dn=6, dt_lsf=-2)
        bds = self.fixed(0x1303, payload, "MGA-BDS-UTC", a0_utc=-70000, a1_utc=90000, dt_ls=-3,
                         wn_rec=188, wn_lsf=222, dn=6, dt_lsf=-2)
        self.assertNotIn("tot", bds.fields)
        self.assertIsNone(decode(0x1305, memoryview(payload)))

    def test_ionosphere_signed_coefficients(self):
        payload = struct.pack("<B3x8b4x", 6, -128, 22, -33, 44, -55, 66, -77, 127)
        self.fixed(0x1300, payload, "MGA-GPS-IONO", iono_alpha0=-128, iono_alpha1=22, iono_alpha2=-33,
                   iono_alpha3=44, iono_beta0=-55, iono_beta1=66, iono_beta2=-77, iono_beta3=127)
        self.fixed(0x1303, payload, "MGA-BDS-IONO", alpha0=-128, alpha1=22, alpha2=-33, alpha3=44,
                   beta0=-55, beta1=66, beta2=-77, beta3=127)

    def test_health_preserves_raw_codes_and_masks_each_satellite(self):
        for kind, system, count, fmt, upper, start, padding in (
            (0x1300, "GPS", 32, "B", 0xc0, 20, 4),
            (0x1303, "BDS", 30, "H", 0xa000, 250, 4),
            (0x1305, "QZSS", 5, "B", 0x40, 58, 3),
        ):
            with self.subTest(system=system):
                values = range(start, start + count)
                codes = b"".join(struct.pack("<" + fmt, upper | v) for v in values)
                payload = b"\x04\0\xa5\xa5" + codes + b"\xff" * padding
                msg = self.fixed(kind, payload, f"MGA-{system}-HEALTH", type=4, version=0, num_svs=count)
                self.assertEqual(msg.blocks, [{"sv_id": i, "health_code": upper | v, "sv_health": v}
                                              for i, v in enumerate(values, 1)])
        self.assertIsNone(decode(0x1300, memoryview(payload)))
        self.assertIsNone(decode(0x1302, memoryview(payload)))

    def test_initial_positions_distinguish_same_length_by_type(self):
        xyz = struct.pack("<4B3iI", 0, 0, 255, 255, -125, 200, -3000, 0x80000000)
        self.fixed(0x1340, xyz, "MGA-INI-POS-XYZ", ecef_x_m=-1.25, ecef_y_m=2, ecef_z_m=-30,
                   pos_acc_m=21474836.48)
        llh = struct.pack("<B3x3iI", 1, -374219982, 1220840001, -5125, 123)
        self.fixed(0x1340, llh, "MGA-INI-POS-LLH", lat_deg=-37.4219982, lon_deg=122.0840001,
                   alt_m=-51.25, pos_acc_m=1.23)

    def test_initial_utc_unknown_leap_and_pulse_reference(self):
        payload = struct.pack("<3BbH6BIHHI", 0x10, 0, 0x92, -128, 2026, 11, 7, 18, 44, 59, 255,
                              900000011, 50000, 65535, 123456789)
        msg = self.fixed(0x1340, payload, "MGA-INI-TIME-UTC", ref=0x92, source=2, fall=1, last=0,
                         leap_secs=-128, year=2026, month=11, day=7, hour=18, minute=44, second=59,
                         ns=900000011, t_acc_s=50000, t_acc_ns=123456789)
        self.assertIsNone(msg.itow_ms)

    def test_initial_gnss_only_exact_gps_milliseconds_identify_epochs(self):
        for gnss, tow, ns, expected in ((0, 0, 0, 0), (0, 604799, 999000000, 604799999),
                                        (0, 125, 123456789, None), (0, 604800, 0, None),
                                        (0, 1, 1000000000, None), (2, 5, 0, None), (3, 6, 0, None), (6, 7, 0, None)):
            with self.subTest(gnss=gnss, tow=tow, ns=ns):
                payload = struct.pack("<4BHHIIHHI", 0x11, 0, 0x21, gnss, 65535, 2300, tow, ns, 3, 65535, 100)
                msg = self.fixed(0x1340, payload, "MGA-INI-TIME-GNSS", ref=0x21, source=1, fall=0, last=1,
                                 gnss_id=gnss, week=2300, tow=tow, ns=ns, t_acc_s=3, t_acc_ns=100)
                self.assertEqual(msg.itow_ms, expected)
                if expected is None:
                    self.assertNotIn("itow_ms", msg.fields)
                else:
                    self.assertEqual(msg.fields["itow_ms"], expected)

    def test_clock_drift_and_external_frequency(self):
        clock = struct.pack("<4BiI", 0x20, 0, 0xff, 0xff, -12345, 0xf0000001)
        self.fixed(0x1340, clock, "MGA-INI-CLKD", clk_d=-12345, clk_d_acc=0xf0000001)
        freq = struct.pack("<4BiI", 0x21, 0, 0xff, 0x91, -1000000025, 0xf0000002)
        self.fixed(0x1340, freq, "MGA-INI-FREQ", flags=0x91, source=1, fall=1, freq_hz=-10000000.25,
                   freq_acc=0xf0000002)

    def test_ack_status_payload_prefix_and_dump_count(self):
        for info in range(7):
            payload = struct.pack("<4B4s", 0, 0, info, 0x40, b"\x10\x00\x21\x80")
            msg = self.fixed(0x1360, payload, "MGA-ACK", accepted=0, info_code=info, acked_msg_id=0x40,
                             msg_payload_start="10002180")
            self.assertNotIn("dbd_entry_count", msg.fields)
        ack = struct.pack("<4BI", 1, 0, 0, 0x80, 0xa1234567)
        self.fixed(0x1360, ack, "MGA-ACK", accepted=1, acked_msg_id=0x80, dbd_entry_count=0xa1234567,
                   msg_payload_start="674523a1")

    def test_database_skips_reserved_header_and_keeps_binary_tail(self):
        for tail in (b"", b"\x00\xff\x03", bytes(range(164))):
            msg = decode(0x1380, memoryview(b"\xa5" * 12 + tail))
            self.assertEqual(msg.name, "MGA-DBD")
            self.assertEqual(msg.fields, {"data_length": len(tail), "data": tail.hex()})
        for size in (0, 1, 11):
            self.assertIsNone(decode(0x1380, memoryview(bytes(size))))

    def test_truncated_headers_and_wrong_kinds(self):
        for kind in (0x1300, 0x1302, 0x1303, 0x1305, 0x1306, 0x1340, 0x1360):
            for header in (b"", b"\x01", b"\x01\x00"):
                self.assertIsNone(decode(kind, memoryview(header)))
        eph = memoryview(b"\x01" + bytes(67))
        for kind in (0x0100, 0x1301, 0x1303, 0x1340):
            self.assertIsNone(decode(kind, eph))

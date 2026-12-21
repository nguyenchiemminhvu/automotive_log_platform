import struct
import unittest

from backend.ubx_nav import decode


_TOW = 123_456_789


class NavigationTests(unittest.TestCase):
    def message(self, kind, name, payload):
        with self.subTest(message=name):
            self.assertIsNone(decode(kind, memoryview(payload[:-1])))
            self.assertIsNone(decode(kind, memoryview(payload + b"\xff")))
        message = decode(kind, memoryview(payload))
        self.assertEqual(message.name, name)
        self.assertEqual(message.itow_ms, _TOW)
        self.assertEqual(message.fields["itow_ms"], _TOW)
        for block in message.blocks or ():
            self.assertFalse(message.fields.keys() & block.keys())
        return message

    def test_ecef_position_and_velocity(self):
        payload = struct.pack("<IiiiI", _TOW, -125, 401, -23, 4_000_000_001)
        pos = self.message(0x0101, "NAV-POSECEF", payload).fields
        self.assertEqual((pos["ecef_x_m"], pos["ecef_y_m"], pos["ecef_z_m"], pos["p_acc_m"]),
                         (-1.25, 4.01, -0.23, 40000000.01))
        vel = self.message(0x0111, "NAV-VELECEF", payload).fields
        self.assertEqual((vel["ecef_vx_mps"], vel["ecef_vy_mps"], vel["ecef_vz_mps"], vel["s_acc_mps"]),
                         (-1.25, 4.01, -0.23, 40000000.01))

    def test_odometer_and_epoch_boundary(self):
        payload = struct.pack("<5I", 0x12345601, _TOW, 57, 4_294_967_295, 3)
        odo = self.message(0x0109, "NAV-ODO", payload).fields
        self.assertEqual((odo["version"], odo["distance_m"], odo["total_distance_m"], odo["distance_std_m"]),
                         (1, 57, 4_294_967_295, 3))
        eoe = self.message(0x0161, "NAV-EOE", struct.pack("<I", _TOW))
        self.assertEqual(eoe.fields, {"itow_ms": _TOW})
        self.assertIsNone(eoe.blocks)

    def test_high_precision_ecef_mixed_signs(self):
        payload = struct.pack("<II3i3bBI", 0, _TOW, -102, 300, 0, 3, -99, -4, 0x81, 12345)
        pos = self.message(0x0113, "NAV-HPPOSECEF", payload).fields
        self.assertEqual((pos["ecef_x_m"], pos["ecef_y_m"], pos["ecef_z_m"], pos["p_acc_m"]),
                         (-1.0197, 2.9901, -0.0004, 1.2345))
        self.assertEqual((pos["flags"], pos["invalid_ecef"]), (0x81, 1))

    def test_high_precision_geodetic_position(self):
        payload = struct.pack("<II4i4bII", 0x80000000, _TOW, -1220840001, 374219982, 10525, -1250,
                              19, -21, -2, 9, 384, 21005)
        row = self.message(0x0114, "NAV-HPPOSLLH", payload).fields
        self.assertEqual((row["lat"], row["lon"], row["llh_invalid"]), (37.421998179, -122.084000081, 0))
        self.assertEqual((row["altitude_m"], row["height_ellipsoid_m"]), (-1.2491, 10.5248))
        self.assertEqual((row["h_acc_m"], row["v_acc_m"]), (0.0384, 2.1005))

    def test_invalid_high_precision_location_cannot_become_a_map_fix(self):
        for flags, lon_hp, lat_hp in ((1, 0, 0), (0, -1, 0), (0, 0, 1)):
            with self.subTest(flags=flags, lon_hp=lon_hp, lat_hp=lat_hp):
                payload = struct.pack("<3xBIii8xbb2xII", flags, _TOW, -1800000000, 900000000,
                                      lon_hp, lat_hp, 500, 111)
                row = self.message(0x0114, "NAV-HPPOSLLH", payload).fields
                self.assertEqual((row["llh_invalid"], row["flags"], row["v_acc_m"]), (1, flags, 0.0111))
                self.assertNotIn("lat", row)
                self.assertNotIn("lon", row)

    def test_relative_position_heading_and_solution_flags(self):
        payload = struct.pack("<BBHI5iI4b7I", 1, 255, 305, _TOW, -132, 0, 231, 1234, -17340001,
                              0xFFFFFFFF, 21, -3, -9, 1, 1, 2, 3, 4, 345, 0xFFFFFFFF, 0x3B7)
        row = self.message(0x013C, "NAV-RELPOSNED", payload).fields
        self.assertEqual((row["ref_station_id"], row["rel_pos_n_m"], row["rel_pos_e_m"], row["rel_pos_d_m"]),
                         (305, -1.3179, -0.0003, 2.3091))
        self.assertEqual((row["rel_pos_length_m"], row["rel_pos_heading_deg"]), (12.3401, -173.40001))
        self.assertEqual((row["acc_n_m"], row["acc_e_m"], row["acc_d_m"], row["acc_length_m"], row["acc_heading_deg"]),
                         (0.0001, 0.0002, 0.0003, 0.0004, 0.00345))
        self.assertEqual((row["gnss_fix_ok"], row["diff_soln"], row["rel_pos_valid"], row["carr_soln"]), (1, 1, 1, 2))
        self.assertEqual((row["is_moving"], row["ref_pos_miss"], row["ref_obs_miss"], row["rel_pos_heading_valid"],
                          row["rel_pos_normalized"]), (1, 0, 1, 1, 1))
        self.assertIsNone(decode(0x013C, memoryview(bytes(40))))  # Obsolete layout.

    def test_error_ellipse_uses_full_width_in_both_classes(self):
        payload = struct.pack("<IBBHII", _TOW, 2, 255, 15347, 4_000_001, 73_001)
        for kind, name in ((0x013D, "NAV-EELL"), (0x293D, "NAV2-EELL")):
            row = self.message(kind, name, payload).fields
            self.assertEqual((row["version"], row["err_orient_deg"], row["err_maj_m"], row["err_min_m"]),
                             (2, 153.47, 4000.001, 73.001))

    def test_covariances_preserve_finite_terms_and_matrix_order(self):
        payload = struct.pack("<IBBB9x12f", _TOW, 0, 1, 0, 10, -1.25, 3, 4, 5, 6,
                              7, float("nan"), 9, float("inf"), -0.5, 12)
        row = self.message(0x0136, "NAV-COV", payload).fields
        self.assertEqual((row["pos_cov_valid"], row["vel_cov_valid"]), (1, 0))
        self.assertEqual((row["pos_cov_ne_m2"], row["pos_cov_dd_m2"], row["vel_cov_nn_m2ps2"],
                          row["vel_cov_ed_m2ps2"], row["vel_cov_dd_m2ps2"]), (-1.25, 6, 7, -0.5, 12))
        self.assertNotIn("vel_cov_ne_m2ps2", row)
        self.assertNotIn("vel_cov_ee_m2ps2", row)

    def test_gps_week_fraction_and_validity_in_both_classes(self):
        payload = struct.pack("<IihbBI", _TOW, -125000, 2398, -7, 5, 123)
        for kind, name in ((0x0120, "NAV-TIMEGPS"), (0x2920, "NAV2-TIMEGPS")):
            row = self.message(kind, name, payload).fields
            self.assertEqual((row["time_of_week_s"], row["f_tow_ns"], row["week"], row["leap_s"]),
                             (123456.788875, -125000, 2398, -7))
            self.assertEqual((row["tow_valid"], row["week_valid"], row["leap_s_valid"], row["time_acc_ns"]),
                             (1, 0, 1, 123))

    def test_constellation_week_never_replaces_epoch_itow(self):
        payload = struct.pack("<IIihbBI", _TOW, 18000, -432000000, -2, 19, 2, 47)
        for kind, name in ((0x0124, "NAV-TIMEBDS"), (0x0125, "NAV-TIMEGAL"), (0x0127, "NAV-TIMEQZSS")):
            row = self.message(kind, name, payload).fields
            self.assertEqual((row["time_of_week_s"], row["tow_s"], row["f_tow_ns"], row["week"], row["leap_s"]),
                             (17999.568, 18000, -432000000, -2, 19))
            self.assertEqual((row["tow_valid"], row["week_valid"], row["leap_s_valid"]), (0, 1, 0))

    def test_glonass_day_and_interval(self):
        payload = struct.pack("<IIiHBBI", _TOW, 57, -400000000, 1461, 8, 2, 1024)
        row = self.message(0x0123, "NAV-TIMEGLO", payload).fields
        self.assertEqual((row["tod_s"], row["f_tod_ns"], row["time_of_day_s"]), (57, -400000000, 56.6))
        self.assertEqual((row["nt"], row["n4"], row["tod_valid"], row["date_valid"]), (1461, 8, 0, 1))

    def test_utc_leap_second_and_standard(self):
        payload = struct.pack("<IIiH6B", _TOW, 99, -12345, 2016, 12, 31, 23, 59, 60, 0x95)
        row = self.message(0x0121, "NAV-TIMEUTC", payload).fields
        self.assertEqual((row["year"], row["month"], row["day"], row["hour"], row["minute"], row["second"]),
                         (2016, 12, 31, 23, 59, 60))
        self.assertEqual((row["utc_fraction_ns"], row["time_acc_ns"], row["utc_standard"]), (-12345, 99, 9))
        self.assertEqual((row["valid_tow"], row["valid_wkn"], row["valid_utc"]), (1, 0, 1))
        self.assertIsNone(decode(0x2921, memoryview(payload)))

    def test_leap_event_signed_change_and_unknown_sources(self):
        payload = struct.pack("<IIBbBbiHH3xB", _TOW, 0, 255, 18, 0xBB, -1, -90123, 2256, 4, 2)
        row = self.message(0x0126, "NAV-TIMELS", payload).fields
        self.assertEqual((row["src_of_curr_ls"], row["curr_ls"], row["src_of_ls_change"], row["ls_change"]),
                         (255, 18, 0xBB, -1))
        self.assertEqual((row["time_to_ls_event_s"], row["date_of_ls_gps_wn"], row["date_of_ls_gps_dn"]),
                         (-90123, 2256, 4))
        self.assertEqual((row["valid_curr_ls"], row["valid_time_to_ls_event"]), (0, 1))

    def test_clock_signed_offsets_and_unsigned_accuracies(self):
        payload = struct.pack("<IiiII", _TOW, -4321, -56, 30, 0xFFFFFFFF)
        row = self.message(0x0122, "NAV-CLOCK", payload).fields
        self.assertEqual((row["clk_b_ns"], row["clk_d_ns_per_s"], row["time_acc_ns"], row["f_acc_ps_per_s"]),
                         (-4321, -56, 30, 4294967295))

    def test_satellite_blocks_feed_epoch_counts(self):
        payload = (struct.pack("<IBBH", _TOW, 1, 2, 0xFFFF)
                   + struct.pack("<BBBbhhI", 6, 9, 47, -12, 283, -73, 0x805A2B6D)
                   + struct.pack("<BBBbhhI", 2, 31, 19, 44, -1, 35, 0x80))
        message = self.message(0x0135, "NAV-SAT", payload)
        self.assertEqual((message.fields["satellites_visible"], message.fields["satellites_used"]), (2, 1))
        first, second = message.blocks
        self.assertEqual(first, {
            "gnss_id": 6, "sv_id": 9, "cno_dbhz": 47, "elev_deg": -12, "azim_deg": 283, "pr_res_m": -7.3,
            "flags": 0x805A2B6D, "quality_ind": 5, "sv_used": 1, "health": 2, "diff_corr": 1, "smoothed": 0,
            "orbit_source": 3, "eph_avail": 1, "alm_avail": 0, "ano_avail": 1, "aop_avail": 0,
            "sbas_corr_used": 0, "rtcm_corr_used": 1, "slas_corr_used": 0, "spartn_corr_used": 1,
            "pr_corr_used": 1, "cr_corr_used": 0, "do_corr_used": 1,
        })
        self.assertEqual((second["sv_id"], second["azim_deg"], second["sv_used"], second["smoothed"]), (31, -1, 0, 1))

    def test_signal_usage_is_not_satellite_usage(self):
        payload = (struct.pack("<IBB2x", _TOW, 0, 2)
                   + struct.pack("<4Bh4BHI", 6, 9, 2, 10, -13, 51, 5, 7, 8, 0x156, 0xFFFFFFFF)
                   + struct.pack("<4Bh4BHI", 6, 9, 3, 10, 31, 22, 4, 0, 1, 0x28, 0))
        message = self.message(0x0143, "NAV-SIG", payload)
        self.assertEqual(message.fields["num_sigs"], 2)
        first, second = message.blocks
        self.assertEqual((first["sig_id"], first["freq_id"], first["pr_res_m"], first["cno_dbhz"],
                          first["qual_ind"], first["corr_source"], first["iono_model"]), (2, 10, -1.3, 51, 5, 7, 8))
        self.assertEqual((first["health"], first["pr_smoothed"], first["pr_used"], first["cr_used"],
                          first["do_used"], first["pr_corr_used"], first["cr_corr_used"], first["do_corr_used"]),
                         (2, 1, 0, 1, 0, 1, 0, 1))
        self.assertEqual((second["sig_id"], second["pr_used"], second["do_used"]), (3, 1, 1))

    def test_orbit_source_and_usability(self):
        payload = struct.pack("<IBB2x6B", _TOW, 1, 1, 2, 31, 0x0D, 0x41, 0x3F, 0x5E)
        sv, = self.message(0x0134, "NAV-ORB", payload).blocks
        self.assertEqual((sv["gnss_id"], sv["sv_id"], sv["health"], sv["visibility"]), (2, 31, 1, 3))
        self.assertEqual((sv["eph_source"], sv["eph_usability"], sv["alm_source"], sv["alm_usability"],
                          sv["other_orb_type"], sv["ano_aop_usability"]), (2, 1, 1, 31, 2, 30))

    def test_sbas_keeps_header_and_sv_services_separate(self):
        payload = (struct.pack("<IBBbBBBH", _TOW, 120, 3, -1, 9, 1, 0x8A, 0xFFFF)
                   + struct.pack("<BBBbBBhHh", 8, 0x61, 2, -1, 0x16, 0xFF, -234, 0xFFFF, 56))
        message = self.message(0x0132, "NAV-SBAS", payload)
        row = message.fields
        self.assertEqual((row["geo"], row["mode"], row["sys"], row["integrity_used"]), (120, 3, -1, 2))
        self.assertEqual((row["ranging"], row["corrections"], row["integrity"], row["test_mode"], row["bad"]),
                         (1, 0, 0, 1, 0))
        sv, = message.blocks
        self.assertEqual((sv["svid"], sv["sv_sys"], sv["flags"], sv["udre"], sv["prc_m"], sv["ic_m"]),
                         (8, -1, 0x61, 2, -2.34, 0.56))
        self.assertEqual((sv["sv_ranging"], sv["sv_corrections"], sv["sv_integrity"], sv["sv_test_mode"], sv["sv_bad"]),
                         (0, 1, 1, 0, 1))

    def test_slas_station_and_corrections(self):
        payload = (struct.pack("<IIii4B", _TOW, 0, 140025, -35004, 4, 195, 5, 2)
                   + struct.pack("<BBIhBBIh", 5, 2, 0xFFFFFFFF, 112, 0, 25, 0, -8))
        message = self.message(0x0142, "NAV-SLAS", payload)
        row = message.fields
        self.assertEqual((row["gms_lon_deg"], row["gms_lat_deg"], row["gms_code"], row["qzss_sv_id"]),
                         (140.025, -35.004, 4, 195))
        self.assertEqual((row["gms_available"], row["qzss_sv_available"], row["test_mode"]), (1, 0, 1))
        self.assertEqual(message.blocks, [{"gnss_id": 5, "sv_id": 2, "prc_m": 1.12},
                                          {"gnss_id": 0, "sv_id": 25, "prc_m": -0.08}])

    def test_geofence_keeps_each_state_and_id(self):
        payload = struct.pack("<I8B", _TOW, 0, 1, 2, 1, 2, 13, 1, 54)
        message = self.message(0x0139, "NAV-GEOFENCE", payload)
        self.assertEqual((message.fields["status"], message.fields["comb_state"]), (1, 1))
        self.assertEqual(message.blocks, [{"state": 2, "id": 13}, {"state": 1, "id": 54}])

    def test_group_counts_are_exact_including_empty_groups(self):
        for kind, header_len, count_offset, record_len in (
                (0x0132, 12, 8, 12), (0x0134, 8, 5, 6), (0x0135, 8, 5, 12),
                (0x0139, 8, 6, 2), (0x0142, 20, 19, 8), (0x0143, 8, 5, 16)):
            with self.subTest(kind=hex(kind)):
                header = bytearray(header_len)
                struct.pack_into("<I", header, 0, _TOW)
                empty = decode(kind, memoryview(header))
                self.assertEqual(empty.itow_ms, _TOW)
                self.assertIsNone(empty.blocks)
                if kind == 0x0135:
                    self.assertEqual((empty.fields["satellites_visible"], empty.fields["satellites_used"]), (0, 0))
                self.assertIsNone(decode(kind, memoryview(header[:-1])))
                self.assertIsNone(decode(kind, memoryview(header + bytes(record_len))))
                header[count_offset] = 2
                self.assertIsNone(decode(kind, memoryview(header + bytes(record_len))))

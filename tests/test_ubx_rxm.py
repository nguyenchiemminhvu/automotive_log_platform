import struct
import unittest

from backend.ubx_rxm import decode


class ReceiverTests(unittest.TestCase):
    def message(self, kind, payload, name):
        result = decode(kind, memoryview(payload))
        self.assertIsNotNone(result)
        self.assertEqual(result.name, name)
        return result

    def test_measx_constellation_times_and_signed_doppler(self):
        header = struct.pack('<B3x5I5HBB8x', 1, 2345, 6000, 8100, 0xeeeeeeee, 4567,
                             24, 0xffff, 32, 0xeeee, 40, 2, 0xfe)
        first = struct.pack('<4BiiHHIBBH', 2, 7, 42, 3, -31, 123, 1022, 1000, 3 << 20, 9, 15, 0xeeee)
        second = struct.pack('<4BiiHHIBBH', 6, 5, 39, 1, 50, -75, 123, 45, 1, 2, 7, 0)
        msg = self.message(0x0214, header + first + second, 'RXM-MEASX')
        self.assertEqual((msg.itow_ms, msg.fields['itow_ms'], msg.fields['tow_set']), (2345, 2345, 2))
        self.assertEqual((msg.fields['glo_tow'], msg.fields['bds_tow'], msg.fields['qzss_tow']), (6000, 8100, 4567))
        self.assertEqual((msg.fields['gps_tow_acc_ms'], msg.fields['bds_tow_acc_ms'], msg.fields['qzss_tow_acc_ms']),
                         (1.5, 2, 2.5))
        self.assertEqual(msg.fields['glo_tow_acc_over_4s'], 1)
        self.assertNotIn('glo_tow_acc_ms', msg.fields)
        a, b = msg.blocks
        self.assertEqual(a, {'gnss_id': 2, 'sv_id': 7, 'cno': 42, 'mpath_indic': 3, 'doppler_speed_mps': -1.24,
                             'doppler_frequency_hz': 24.6, 'whole_chips': 1022, 'frac_chips': 1000,
                             'code_phase_ms': 1.5, 'int_code_phase': 9, 'pseu_range_rms_err': 15})
        self.assertEqual((b['gnss_id'], b['doppler_frequency_hz'], b['code_phase_ms']), (6, -15, 2 ** -21))
        unset = self.message(0x0214, struct.pack('<4xI36x', 2345), 'RXM-MEASX')
        self.assertIsNone(unset.itow_ms)
        self.assertNotIn('itow_ms', unset.fields)
        self.assertEqual(unset.fields['gps_tow'], 2345)

    def test_rawx_independent_observations_and_uncertainties(self):
        header = struct.pack('<dHbBBBH', 12345.625, 2300, -18, 2, 0x82, 1, 0xffff)
        first = struct.pack('<ddf4BH6B', 22111000.125, -400000.25, -12.75, 6, 9, 3, 12, 64000,
                            51, 0xa3, 0xd5, 0xc9, 0x85, 0xff)
        second = struct.pack('<ddf4BH6B', 12, 84, 125.5, 0, 8, 4, 0, 100, 18, 0, 0x1f, 0, 10, 0)
        msg = self.message(0x0215, header + first + second, 'RXM-RAWX')
        self.assertIsNone(msg.itow_ms)
        self.assertEqual(msg.fields, {'rcv_tow': 12345.625, 'week': 2300, 'leap_s': -18, 'num_meas': 2,
                                      'rec_stat': 0x82, 'version': 1, 'leap_sec': 0, 'clk_reset': 1})
        a, b = msg.blocks
        self.assertEqual((a['pr_mes'], a['cp_mes'], a['do_mes']), (22111000.125, -400000.25, -12.75))
        self.assertEqual((a['gnss_id'], a['sv_id'], a['sig_id'], a['freq_id'], a['locktime'], a['cno']),
                         (6, 9, 3, 12, 64000, 51))
        self.assertEqual((a['pr_std_m'], a['cp_std_cycles'], a['do_std_hz']), (0.08, 0.02, 1.024))
        self.assertEqual((a['pr_valid'], a['cp_valid'], a['half_cyc'], a['sub_half_cyc']), (1, 0, 1, 0))
        self.assertEqual((b['pr_valid'], b['cp_valid'], b['half_cyc'], b['sub_half_cyc']), (0, 1, 0, 1))
        self.assertEqual((b['sv_id'], b['do_mes'], b['cp_stdev'], b['cp_std_valid']), (8, 125.5, 0x1f, 0))
        self.assertNotIn('cp_std_cycles', b)

    def test_nonfinite_rawx_values_do_not_discard_other_measurements(self):
        header = struct.pack('<d3xB4x', float('nan'), 2)
        first = struct.pack('<ddfB11x', float('inf'), -1.5, float('-inf'), 3)
        second = struct.pack('<ddfB11x', 17.25, float('nan'), 234.5, 4)
        msg = self.message(0x0215, header + first + second, 'RXM-RAWX')
        self.assertNotIn('rcv_tow', msg.fields)
        a, b = msg.blocks
        self.assertNotIn('pr_mes', a)
        self.assertNotIn('do_mes', a)
        self.assertNotIn('cp_mes', b)
        self.assertEqual((a['cp_mes'], b['pr_mes'], b['do_mes']), (-1.5, 17.25, 234.5))

    def test_rxm_time_marks_direct_and_encapsulated_with_optional_crc(self):
        header = struct.pack('<BB6x', 2, 2)
        a = struct.pack('<IHHIIQ', 0x80001020, 65535, 2222, 54321, 999999999, 0xffff)
        b = struct.pack('<IHHIIQ', 3, 0, 2223, 11, 23, 42)
        payload = header + a + b
        direct = self.message(0x0274, payload, 'RXM-TM')
        self.assertEqual(direct.fields['crc_encapsulated'], 0)
        self.assertIsNone(direct.itow_ms)
        self.assertEqual(direct.blocks, [
            {'edge_info': 0x80001020, 'count': 65535, 'wno': 2222, 'tow_ms': 54321, 'tow_sub_ms': 999999999},
            {'edge_info': 3, 'count': 0, 'wno': 2223, 'tow_ms': 11, 'tow_sub_ms': 23}])
        wrapped = struct.pack('<BBHBBH', 5, 0xff, 0x2301, 2, 0x74, len(payload)) + payload
        for trailer, crc in ((b'', 0), (struct.pack('<I', 0x87654321), 0x87654321)):
            msg = self.message(0x270b, wrapped + trailer, 'RXM-TM')
            self.assertEqual(msg.blocks, direct.blocks)
            self.assertEqual(msg.fields, {'version': 2, 'num_meas': 2, 'crc_encapsulated': 1,
                                          'sec_version': 5, 'sec_counter': 0x2301,
                                          'sec_crc_present': int(bool(trailer)), 'sec_crc32': crc})

    def test_time_mark_wrapper_checks_identity_length_count_and_trailer(self):
        header = struct.pack('<4xBBH', 2, 0x74, 8)
        for cls, msg_id, length in ((1, 0x74, 8), (2, 0x15, 8), (2, 0x74, 7), (2, 0x74, 9)):
            payload = struct.pack('<4xBBH8x', cls, msg_id, length)
            self.assertIsNone(decode(0x270b, memoryview(payload)))
        for extra in (-1, 1, 2, 3, 5):
            self.assertIsNone(decode(0x270b, memoryview(header + bytes(8 + extra))))
        self.assertIsNone(decode(0x270b, memoryview(header + struct.pack('<xB6x', 1))))

    def test_variable_messages_require_exact_wire_count(self):
        for kind, name, size, offset, stride in ((0x0214, 'RXM-MEASX', 44, 34, 24),
                                                (0x0215, 'RXM-RAWX', 16, 11, 32),
                                                (0x0274, 'RXM-TM', 8, 1, 24)):
            with self.subTest(name=name):
                header = bytearray(size)
                self.assertIsNone(self.message(kind, header, name).blocks)
                self.assertIsNone(decode(kind, memoryview(header[:-1])))
                self.assertIsNone(decode(kind, memoryview(header + bytes(stride))))
                header[offset] = 1
                for length in (0, stride - 1, stride + 1, stride * 2):
                    self.assertIsNone(decode(kind, memoryview(header + bytes(length))))

    def test_rtcm_flags_and_missing_station_marker(self):
        msg = self.message(0x0232, struct.pack('<BBHHH', 2, 0xfd, 9, 0xffff, 4072), 'RXM-RTCM')
        self.assertEqual(msg.fields, {'version': 2, 'flags': 0xfd, 'sub_type': 9, 'ref_station': 0xffff,
                                      'msg_type': 4072, 'crc_failed': 1, 'msg_used': 2})

    def test_pmreq_layout_version_and_wakeup_bits(self):
        v0 = self.message(0x0241, struct.pack('<II', 12345, 6), 'RXM-PMREQ-V0')
        self.assertEqual(v0.fields, {'duration': 12345, 'flags': 6, 'backup': 1})
        payload = struct.pack('<B3sIII', 0, b'abc', 0, 4, 0xa8)
        v1 = self.message(0x0241, payload, 'RXM-PMREQ-V1')
        self.assertEqual(v1.fields, {'version': 0, 'duration': 0, 'flags': 4, 'backup': 0, 'force': 1,
                                     'wakeup_sources': 0xa8, 'wakeup_uartrx': 1, 'wakeup_extint0': 1,
                                     'wakeup_extint1': 0, 'wakeup_spics': 1})
        self.assertIsNone(decode(0x0241, memoryview(b'\x01' + payload[1:])))

    def test_rlm_parameter_width_and_big_endian_beacon(self):
        for variant, name, width, reserved in ((1, 'RXM-RLM-SHORT', 2, 1), (2, 'RXM-RLM-LONG', 12, 3)):
            with self.subTest(name=name):
                header = struct.pack('>BBBxQB', 0, variant, 17, 0xf123456789abcdef, 9)
                params = bytes(range(width))
                payload = header + params + b'\xff' * reserved
                msg = self.message(0x0259, payload, name)
                self.assertEqual(msg.fields, {'version': 0, 'type': variant, 'sv_id': 17, 'message': 9,
                                              'beacon': 'f123456789abcdef', 'beacon_id': '123456789abcdef',
                                              'params': params.hex()})
                for version, kind in ((1, variant), (0, 3 - variant), (0, 3)):
                    self.assertIsNone(decode(0x0259, memoryview(bytes((version, kind)) + payload[2:])))
                self.assertIsNone(decode(0x0259, memoryview(payload[:-1])))
                self.assertIsNone(decode(0x0259, memoryview(payload + b'\x00')))

    def test_sec_prefixes_allow_extensions_and_uniqid_preserves_order(self):
        crc = struct.pack('<BBHI', 2, 3, 0xf001, 0xdcba9876)
        sig = struct.pack('<B3xB3xB3x', 2, 0xfd, 0xfc)
        for tail in (b'', b'extension'):
            msg = self.message(0x2701, crc + tail, 'SEC-CRC')
            self.assertEqual(msg.fields, {'version': 2, 'crc_type': 3, 'reserved': 0xf001, 'crc32': 0xdcba9876})
            msg = self.message(0x2709, sig + tail, 'SEC-SIG')
            self.assertEqual(msg.fields, {'version': 2, 'jam_flags': 0xfd, 'spf_flags': 0xfc,
                                          'jam_det_enabled': 1, 'jamming_state': 2,
                                          'spf_det_enabled': 0, 'spoofing_state': 6})
        self.assertIsNone(decode(0x2701, memoryview(crc[:-1])))
        self.assertIsNone(decode(0x2709, memoryview(sig[:-1])))
        uid = self.message(0x2703, struct.pack('<B3x5B', 1, 0, 1, 2, 254, 255), 'SEC-UNIQID')
        self.assertEqual(uid.fields['unique_id'], '000102feff')

    def test_time_pulse_clock_requires_gps_reference(self):
        prefix = struct.pack('<IIiH', 1234, 1 << 31, -2345, 2234)
        gps = self.message(0x0d01, prefix + bytes((0x1a, 0xb0)), 'TIM-TP')
        self.assertEqual((gps.itow_ms, gps.fields['itow_ms']), (1234, 1234))
        self.assertEqual((gps.fields['tow_fraction_ms'], gps.fields['q_err_ns']), (0.5, -2.345))
        self.assertEqual((gps.fields['raim'], gps.fields['utc_available'], gps.fields['q_err_invalid']), (2, 1, 1))
        self.assertEqual((gps.fields['utc_standard'], gps.fields['time_ref_gnss']), (11, 0))
        for flags, ref in ((1, 0), (0, 3)):
            other = self.message(0x0d01, prefix + bytes((flags, ref)), 'TIM-TP')
            self.assertIsNone(other.itow_ms)
            self.assertNotIn('itow_ms', other.fields)
            self.assertEqual(other.fields['tow_ms'], 1234)

    def test_tm2_keeps_distinct_rising_and_falling_edges(self):
        payload = struct.pack('<BBHHHIIIII', 1, 0xd5, 350, 2345, 2344, 1000, 125, 604799999, 750, 23)
        msg = self.message(0x0d03, payload, 'TIM-TM2')
        self.assertIsNone(msg.itow_ms)
        self.assertEqual(msg.fields, {'ch': 1, 'flags': 0xd5, 'count': 350, 'wn_r': 2345, 'wn_f': 2344,
                                      'tow_ms_r': 1000, 'tow_sub_ms_r': 125, 'tow_ms_f': 604799999,
                                      'tow_sub_ms_f': 750, 'acc_est': 23, 'running': 1, 'stopped': 0,
                                      'new_falling_edge': 1, 'time_base': 2, 'utc_available': 0,
                                      'time_valid': 1, 'new_rising_edge': 1})

    def test_time_verification_signed_fields_and_source(self):
        payload = struct.pack('<iiiiHBB', 1234567, -99999, -2147483648, -25, 2024, 0xfb, 0xff)
        msg = self.message(0x0d06, payload, 'TIM-VRFY')
        self.assertEqual(msg.itow_ms, 1234567)
        self.assertEqual(msg.fields, {'itow_ms': 1234567, 'frac': -99999, 'delta_ms': -2147483648,
                                      'delta_ns': -25, 'wno': 2024, 'flags': 0xfb, 'src': 3})
        negative = self.message(0x0d06, struct.pack('<i16x', -1), 'TIM-VRFY')
        self.assertEqual(negative.fields['itow_ms'], -1)

    def test_fixed_layouts_reject_partial_and_extra_bytes(self):
        for kind, size in ((0x0232, 8), (0x0241, 8), (0x0241, 16), (0x2703, 9),
                           (0x0d01, 16), (0x0d03, 28), (0x0d06, 20)):
            with self.subTest(kind=kind, size=size):
                self.assertIsNone(decode(kind, memoryview(bytes(size - 1))))
                self.assertIsNone(decode(kind, memoryview(bytes(size + 1))))
        self.assertIsNone(decode(0x0275, memoryview(bytes(8))))

import io
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from backend.nmea import iter_epochs, iter_messages, iter_samples


def sentence(body):
    checksum = 0
    for c in body.encode("ascii"):
        checksum ^= c
    return f"${body}*{checksum:02X}\r\n".encode("ascii")


def gsa(talker, system, *satellites):
    slots = [*satellites, *([""] * (12 - len(satellites)))]
    return sentence(f"{talker}GSA,A,3,{','.join(slots)},1.2,0.8,0.9,{system}")


class NmeaTests(unittest.TestCase):
    def epochs(self, *lines):
        data = b"".join(lines)
        offsets = []
        rows = list(iter_epochs(io.BytesIO(data), offsets.append))
        self.assertEqual(offsets[-1], len(data))
        self.assertEqual(offsets, sorted(set(offsets)))
        json.dumps(rows, allow_nan=False)
        return rows

    def test_talkers_merge_time_precision_and_repeated_fragments(self):
        first, second = self.epochs(
            b"\xef\xbb\xbf" + sentence("GNGGA,123519.250,3345.000,S,15112.000,W,1,08,0.8,12.3,M,-1.2,M,,"),
            sentence("GPVTG,52.0,T,,M,3.5,N,6.5,K,A"),
            gsa("GN", 1, "01", "02"),
            sentence("GPGSV,2,1,05,01,40,135,41,02,10,090,20,03,20,161,32,04,42,250,36"),
            sentence("GPGSV,2,2,05,05,35,175,29"),
            sentence("GLGSV,1,1,01,65,25,123,33"),
            sentence("GPGST,123519.25,1.5,4.0,3.0,90.0,3.0,4.0,6.0"),
            sentence("GNRMC,123519.2500,A,3345.000,S,15112.000,W,10.0,51.5,230394,,,A"),
            sentence("GAGLL,0000.000,N,00000.000,E,123519.500,A,A"),
        )
        start = datetime(1994, 3, 23, 12, 35, 19, tzinfo=timezone.utc).timestamp()
        self.assertEqual(first["timestamp"], start + .25)
        self.assertAlmostEqual(first["lat"], -33.75)
        self.assertAlmostEqual(first["lon"], -151.2)
        self.assertEqual(first["altitude_m"], 12.3)
        self.assertAlmostEqual(first["height_ellipsoid_m"], 11.1)
        self.assertAlmostEqual(first["speed_mps"], 10 * 1852 / 3600)
        self.assertEqual(first["heading_deg"], 51.5)
        self.assertEqual((first["fix_valid"], first["fix_type"], first["fix_quality"]), (1, 3, 1))
        self.assertEqual((first["satellites_used"], first["satellites_visible"]), (8, 6))
        self.assertEqual((first["pdop"], first["hdop"], first["vdop"]), (1.2, .8, .9))
        self.assertEqual((first["h_acc_m"], first["v_acc_m"]), (5, 6))
        self.assertEqual(second, {"timestamp": start + .5, "fix_valid": 1, "gll_status": "A", "lat": 0, "lon": 0})

    def test_delayed_accuracy_joins_original_fix_across_midnight(self):
        first, second = self.epochs(
            sentence("GPGGA,235959.750,4807.038,N,01131.000,E,1,08,0.8,12.3,M,-1.2,M,,"),
            sentence("GPRMC,000000.25,A,4807.041,N,01131.001,E,2,10,010124,,,A"),
            sentence("GPGST,235959.75,1.5,4.0,3.0,90.0,3.0,4.0,6.0"),
        )
        self.assertEqual(first["h_acc_m"], 5)
        self.assertNotIn("h_acc_m", second)
        self.assertEqual(second["timestamp"] - first["timestamp"], .5)

    def test_late_date_across_midnight_and_untimed_satellite_fallback(self):
        first, second = self.epochs(
            gsa("GN", 1, "01", "02"), gsa("GP", "", "01", "02"), gsa("GN", 2, "01"),
            sentence("GNVTG,180.0,T,175.0,M,,N,36.0,K,A"),
            sentence("GNGNS,235959.750,4807.038,N,01131.000,E,AN,,1.0,-6.0,2.5,,,V"),
            sentence("GPZDA,000000.25,01,01,2024,-05,00"),
            sentence("GNGNS,000000.250,4807.041,N,01131.001,E,AA,12,0.9,25.0,5.0,,"),
            sentence("GPVTG,20.0,T,,M,4.0,N,,K"),
        )
        day = datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp()
        self.assertEqual((first["timestamp"], second["timestamp"]), (day - .25, day + .25))
        self.assertEqual((first["satellites_used"], second["satellites_used"]), (3, 12))
        self.assertAlmostEqual(first["lat"], 48.1173)
        self.assertAlmostEqual(first["lon"], 11 + 31 / 60)
        self.assertEqual(first["height_ellipsoid_m"], -3.5)
        self.assertEqual((first["speed_mps"], first["heading_deg"]), (10, 180))
        self.assertAlmostEqual(second["speed_mps"], 4 * 1852 / 3600)
        self.assertNotIn("pdop", second)

    def test_void_positions_preserve_quality_not_stale_data(self):
        rows = self.epochs(
            sentence("GPGGA,235959.5,4807.038,N,01131.000,E,0,00,99.9,100,M,12,M,,"),
            sentence("GPGSA,A,1,,,,,,,,,,,,,99.9,99.9,99.9"),
            sentence("GPVTG,20.0,T,,M,4.0,N,,K,A"),
            sentence("GPRMC,000000.5,V,4807.038,N,01131.000,E,10,90,310299,,,N"),
            sentence("GNGNS,000001,4807.038,N,01131.000,E,NN,00,99.9,12.0,5.0,,"),
            sentence("GPGLL,4807.038,N,01131.000,E,000002,A,N"),
        )
        self.assertEqual([r["timestamp"] for r in rows], [86399.5, 86400.5, 86401, 86402])
        self.assertEqual((rows[0]["fix_quality"], rows[0]["satellites_used"], rows[0]["fix_type"]), (0, 0, 1))
        self.assertEqual(rows[0]["hdop"], 99.9)
        for row in rows:
            self.assertEqual(row["fix_valid"], 0)
            self.assertFalse({"lat", "lon", "altitude_m", "speed_mps", "heading_deg"} & row.keys())

    def test_corrupt_or_missing_fields_do_not_poison_neighboring_fixes(self):
        damaged = sentence("GPGGA,120000,,,,,0,00,99.9,,,,,,").replace(b"120000", b"120001")
        first, second = self.epochs(
            b"junk\xff\n$GPGGA,246000,,,,,0\n$GPGGA,080000,,,,,0*ZZ\n",
            b"$GPGGA,115959,4860.100,N,01131.000,E,1,08,inf,NaN,M,-inf,M,,\n",
            damaged, sentence("GPVTG,90,T,,M,3.0,N,,K,A"),
            sentence("GPGLL,1000.000,N,18000.01,E,120002,A,A"),
            sentence("GPRMC,120002,A,1234.000,X,01234.000,W,1e999,NaN,,,,A"),
            b"$GPGST,120002,,,,,2.5,,3.5",
        )
        self.assertEqual((first["timestamp"], second["timestamp"]), (43199, 43202))
        for row in (first, second):
            self.assertFalse({"lat", "lon", "speed_mps", "heading_deg", "altitude_m", "hdop"} & row.keys())
        self.assertEqual((second["lat_sigma_m"], second["v_acc_m"]), (2.5, 3.5))
        self.assertNotIn("h_acc_m", second)

    def test_same_clock_on_distinct_days_and_date_only_anchor(self):
        rows = self.epochs(
            sentence("GPZDA,055959,29,02,2024,00,00"),
            sentence("GPRMC,060000,V,,,,,,,290224,,,N"),
            sentence("GPRMC,060000,V,,,,,,,010324,,,N"),
        )
        first = datetime(2024, 2, 29, 6, tzinfo=timezone.utc).timestamp()
        self.assertEqual([r["timestamp"] for r in rows], [first, first + 86400])

    def test_late_calendar_cannot_switch_an_emitted_relative_clock(self):
        lines = [sentence(f"GPGGA,00{i // 60:02}{i % 60:02},,,,,0,00,99.9,,,,,,") for i in range(120)]
        rows = self.epochs(*lines, sentence("GPRMC,000200,V,,,,,,,010124,,,N"))
        self.assertEqual([row["timestamp"] for row in rows], list(range(121)))

    def test_datum_fault_detection_and_per_satellite_measurements(self):
        lines = [sentence('GPDTM,W84,SUB,1.5,S,2.25,W,-3.0,REF'),
                 sentence('GPGBS,123519.25,1.1,2.2,3.3,07,0.1,-5.5,1.25'),
                 sentence('GPGGA,123519.25,4807.038,N,01131.000,E,2,08,0.9,12,M,1,M,3.5,1234'),
                 sentence('GPGSV,1,1,02,07,40,135,41,08,10,090,20,1'),
                 gsa('GP', '1', '07', '08')]
        row, = self.epochs(*lines)
        self.assertEqual((row['datum_code'], row['ref_datum'], row['datum_sub']), ('W84', 'REF', 'SUB'))
        self.assertEqual((row['lat_offset_min'], row['lon_offset_min'], row['alt_offset_m']), (-1.5, -2.25, -3))
        self.assertEqual((row['failed_sv_id'], row['bias_m'], row['std_dev_m']), (7, -5.5, 1.25))
        self.assertEqual((row['dgps_age_s'], row['dgps_station_id']), (3.5, 1234))
        dtm, gbs, _, sky, fix = iter_messages(io.BytesIO(b''.join(lines)), lambda _: None)
        self.assertIsNone(dtm.clock)
        self.assertEqual(gbs.clock, 45319.25)
        self.assertEqual(sky.fields['signal_id'], 1)
        self.assertEqual([b['snr_dbhz'] for b in sky.blocks], [41, 20])
        self.assertEqual([b['sv_id'] for b in fix.blocks], [7, 8])

    def test_shared_rmc_calendar_for_delayed_timed_and_adjacent_untimed_messages(self):
        stream = b''.join((gsa('GN', 1, '07'), sentence('GNGGA,235959.750,,,,,0,00,99.9,,,,,,'),
                           sentence('GPZDA,000000.25,02,01,2024,00,00'),
                           sentence('GPRMC,000000.25,V,,,,,,,010124,,,N'),
                           sentence('GPGSV,1,1,02,07,40,135,41,08,10,090,20,1'),
                           sentence('GPGST,235959.75,1.5,4.0,3.0,90.0,3.0,4.0,6.0'),
                           b'$GNGGA,000001,,,,,0*ZZ\r\n', gsa('GN', 1, '11')))
        times = [r['timestamp'] for r in self.epochs(stream)]
        self.assertEqual(times, [1704067199.75, 1704067200.25])
        for kind, expected in [('GGA', [times[0]]), ('RMC', [times[1]]), ('ZDA', [times[1]]),
                               ('GSV', [times[1]] * 2), ('GST', [times[0]]), ('GSA', [times[0], None])]:
            with self.subTest(kind=kind):
                rows = iter_samples(io.BytesIO(stream), lambda _: None, kind, iter(times))
                self.assertEqual([r['timestamp'] for r in rows], expected)

    def test_shared_clock_on_consecutive_dates_and_undated_midnight(self):
        for stream, expected in (
            (sentence('GPRMC,060000,V,,,,,,,290224,,,N') + sentence('GPRMC,060000,V,,,,,,,010324,,,N'),
             [1709186400, 1709272800]),
            (sentence('GPRMC,235959,V,,,,,,,,,,N') + sentence('GPRMC,000000,V,,,,,,,,,,N'), [86399, 86400]),
        ):
            times = [r['timestamp'] for r in self.epochs(stream)]
            rows = iter_samples(io.BytesIO(stream), lambda _: None, 'RMC', iter(times))
            self.assertEqual(times, expected)
            self.assertEqual([r['timestamp'] for r in rows], times)

    def test_non_epoch_timed_sentences_retain_shared_day_clock_across_midnight(self):
        stream = b''.join((
            sentence('GPRMC,235959.50,A,4807.038,N,01131.000,E,2,50,010124,,,A'),
            sentence('GPZDA,000000.50,,,,,'),
            sentence('GPGGA,000001.50,4807.039,N,01131.001,E,1,08,0.9,12,M,1,M,,'),
        ))
        times = [r['timestamp'] for r in self.epochs(stream)]
        day = datetime(2024, 1, 2, tzinfo=timezone.utc).timestamp()
        self.assertEqual(times, [day - 0.5, day + 1.5])
        zda = list(iter_samples(io.BytesIO(stream), lambda _: None, 'ZDA', iter(times)))
        self.assertEqual([r['timestamp'] for r in zda], [day + 0.5])

    def test_no_time_no_epoch_and_line_limit(self):
        self.assertEqual(self.epochs(gsa("GN", 1, "01"), sentence("GPGSV,1,1,00")), [])
        with patch("backend.nmea.MAX_LINE_BYTES", 32), self.assertRaisesRegex(ValueError, "byte 5 exceeds 32"):
            self.epochs(b"junk\n", b"$GPGGA," + b"1" * 26)

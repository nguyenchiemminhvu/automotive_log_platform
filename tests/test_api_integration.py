from __future__ import annotations

import json
import os
import statistics
import struct
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend import config, db, extsort, main, presence


class APIIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self._orig_data = config.DATA_DIR
        self._orig_db = config.DB_PATH
        self._orig_sort_chunk = config.SORT_CHUNK_SIZE
        config.DATA_DIR = root / "data"
        config.DB_PATH = config.DATA_DIR / "test.sqlite3"
        config.SORT_CHUNK_SIZE = 5  # force multi-run disk external merge sort!
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (config.DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)
        (config.DATA_DIR / "tmp").mkdir(parents=True, exist_ok=True)
        db.init_db()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        self.client.close()
        config.DATA_DIR = self._orig_data
        config.DB_PATH = self._orig_db
        config.SORT_CHUNK_SIZE = self._orig_sort_chunk
        self._tmp.cleanup()

    def _upload_chunked(self, sid: str, name: str, payload: bytes, fmt: str | None = None) -> dict:
        r = self.client.post(
            f"/api/sessions/{sid}/uploads/start",
            json={"name": name, "size_bytes": len(payload), "format": fmt},
        )
        self.assertEqual(r.status_code, 200, r.text)
        uid = r.json()["upload_id"]
        mid = len(payload) // 2
        for off, part in [(0, payload[:mid]), (mid, payload[mid:])]:
            cr = self.client.put(
                f"/api/uploads/{uid}/chunk?offset={off}",
                content=part,
                headers={"Content-Type": "application/octet-stream"},
            )
            self.assertEqual(cr.status_code, 200, cr.text)
        comp = self.client.post(
            f"/api/uploads/{uid}/complete",
            json={"format_override": fmt, "sync": True},
        )
        self.assertEqual(comp.status_code, 200, comp.text)
        return comp.json()["file"]

    def test_presence_counts_browsers_and_drops_left_or_silent_tabs(self) -> None:
        presence._tabs.clear()
        self.addCleanup(presence._tabs.clear)

        def beat(visitor: str, tab: str) -> int:
            return self.client.post(f"/api/presence?visitor_id={visitor}&tab_id={tab}").json()["online"]

        def leave(tab: str) -> int:
            return self.client.post(f"/api/presence/leave?tab_id={tab}").json()["online"]

        self.assertEqual(beat("alice", "a1"), 1)
        self.assertEqual(beat("alice", "a2"), 1)
        self.assertEqual(beat("bob", "b1"), 2)
        self.assertEqual(leave("a1"), 2)
        self.assertEqual(leave("a2"), 1)
        presence._tabs["b1"] = ("bob", time.monotonic() - presence.TTL_S - 1)
        self.assertEqual(beat("carol", "c1"), 1)

    def test_session_picker_lists_names_without_loading_or_touching_workspaces(self) -> None:
        created = self.client.post('/api/sessions', json={'name': 'Drive', 'description': 'Route notes'}).json()
        sid = created['id']
        self.client.patch(f'/api/sessions/{sid}', json={'layout': {'windows': [{'title': 'Speed'}]}})
        before = self.client.get('/api/sessions').json()
        choices = self.client.get('/api/sessions?names_only=true').json()
        self.assertEqual(choices, [{'id': sid, 'name': 'Drive'}])
        self.assertEqual(self.client.get('/api/sessions').json(), before)

    def test_session_lifecycle_rename_delete_retention_and_share(self) -> None:
        r = self.client.post("/api/sessions", json={"name": "Drive Test A", "description": "Highway"})
        self.assertEqual(r.status_code, 200)
        sid = r.json()["id"]

        # Rename & save layout
        r2 = self.client.patch(
            f"/api/sessions/{sid}",
            json={"name": "Drive Test A (Renamed)", "layout": {"mode": "split-h", "splitRatio": 0.42}},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["name"], "Drive Test A (Renamed)")
        self.assertEqual(r2.json()["layout"]["splitRatio"], 0.42)

        # Share link & revoke
        sr = self.client.post(f"/api/sessions/{sid}/shares", json={"permission": "view"})
        self.assertEqual(sr.status_code, 200)
        token = sr.json()["token"]
        share_id = sr.json()["id"]
        resolved = self.client.get(f"/api/share/{token}")
        self.assertEqual(resolved.status_code, 200)
        self.assertEqual(resolved.json()["id"], sid)
        self.assertEqual(resolved.json()["share_permission"], "view")
        self.assertEqual(resolved.json()["share_token"], token)

        self.client.delete(f"/api/shares/{share_id}")
        self.assertEqual(self.client.get(f"/api/share/{token}").status_code, 404)

        # Upload a file then delete session and verify file removed on disk
        f = self._upload_chunked(sid, "sample.log", b"100.0 [GNSS] lat: 37.4 lon: -122.0\n")
        file_path = Path(f["path"])
        self.assertTrue(file_path.exists())

        dr = self.client.delete(f"/api/sessions/{sid}")
        self.assertEqual(dr.status_code, 200)
        self.assertFalse(file_path.exists())
        self.assertEqual(self.client.get(f"/api/sessions/{sid}").status_code, 404)

        # Retention cleanup (>= 14 days)
        old = self.client.post("/api/sessions", json={"name": "Old Session"}).json()
        fresh = self.client.post("/api/sessions", json={"name": "Fresh Session"}).json()
        expired_ts = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        with db.connect() as con:
            con.execute("UPDATE sessions SET last_activity=? WHERE id=?", (expired_ts, old["id"]))
        res = self.client.post("/api/admin/cleanup")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["removed_sessions"], 1)
        self.assertEqual(self.client.get(f"/api/sessions/{old['id']}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/sessions/{fresh['id']}").status_code, 200)

    def test_global_patterns_survive_session_deletion_and_stay_out_of_unrelated_exports(self) -> None:
        source = self.client.post("/api/sessions", json={"name": "Source"}).json()["id"]
        other = self.client.post("/api/sessions", json={"name": "Other"}).json()["id"]
        pattern = {
            "name": "Speed", "category": "custom", "regex": r"speed=(?P<speed>\d+)", "flags": "",
            "config": {"mode": "regex", "timestamp_field": "", "unit": "ms"},
        }
        pid = self.client.post(f"/api/sessions/{source}/patterns", json=pattern).json()["id"]
        saved = self.client.get(f"/api/sessions/{other}").json()["patterns"][0]
        self.assertEqual(saved["id"], pid)
        self.assertEqual({key: saved[key] for key in pattern}, pattern)
        self.assertEqual(self.client.get(f"/api/sessions/{source}/export-config").json()["patterns"], [pattern])
        self.assertEqual(self.client.get(f"/api/sessions/{other}/export-config").json()["patterns"], [])

        self.client.delete(f"/api/sessions/{source}")
        new_session = self.client.post("/api/sessions", json={"name": "New"}).json()
        self.assertEqual(new_session["patterns"][0]["id"], pid)
        self.assertIsNone(new_session["patterns"][0]["session_id"])
        self.client.delete(f"/api/patterns/{pid}")
        self.assertEqual(self.client.get(f"/api/sessions/{other}").json()["patterns"], [])

    def test_rename_global_pattern_preserves_rules_and_export(self) -> None:
        source = self.client.post("/api/sessions", json={"name": "Source"}).json()["id"]
        other = self.client.post("/api/sessions", json={"name": "Other"}).json()["id"]
        pattern = {
            "name": "Speed", "category": "custom", "regex": r"speed=(?P<speed>\d+)", "flags": "i",
            "config": {"mode": "regex", "unit": "ms"},
        }
        pid = self.client.post(f"/api/sessions/{source}/patterns", json=pattern).json()["id"]
        path = f"/api/patterns/{pid}"
        renamed = self.client.patch(path, json={"name": "  Vehicle speed  "})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(self.client.patch(path, json={"name": "   "}).status_code, 400)
        expected = {**pattern, "name": "Vehicle speed"}
        saved, = self.client.get(f"/api/sessions/{other}").json()["patterns"]
        self.assertEqual(saved["id"], pid)
        self.assertEqual({key: saved[key] for key in expected}, expected)
        self.assertEqual(self.client.get(f"/api/sessions/{source}/export-config").json()["patterns"], [expected])
        self.client.delete(path)
        self.assertEqual(self.client.patch(path, json={"name": "Missing"}).status_code, 404)

    def test_migrate_session_patterns_before_retention_cleanup(self) -> None:
        sid = self.client.post("/api/sessions", json={"name": "Old"}).json()["id"]
        expired = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        with db.connect() as con:
            con.execute("DROP TABLE patterns")
            con.execute(
                "CREATE TABLE patterns (id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) "
                "ON DELETE CASCADE, name TEXT, category TEXT, config_json TEXT, regex TEXT, flags TEXT, created_at TEXT)"
            )
            con.execute("CREATE INDEX idx_patterns_session ON patterns(session_id)")
            con.execute(
                "INSERT INTO patterns VALUES(?,?,?,?,?,?,?,?)",
                ("original", sid, "GPS", "custom", '{"mode":"guided"}', "GNSS", "i", expired),
            )
            con.execute("UPDATE sessions SET last_activity=? WHERE id=?", (expired, sid))
        db.init_db()
        self.assertEqual(main.cleanup_expired_sessions(), 1)
        db.init_db()
        session = self.client.post("/api/sessions", json={"name": "New"}).json()
        self.assertEqual(session["patterns"], [{
            "id": "original", "session_id": None, "name": "GPS", "category": "custom",
            "config": {"mode": "guided"}, "regex": "GNSS", "flags": "i", "created_at": expired,
        }])

    def test_positioning_columns_preserve_partial_epochs_and_drive_analytics(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Route'}).json()['id']
        data = (b'$GNGGA,235959.50,,,,,0,00,99.9,,,,,,\r\n'
                b'$GPRMC,000000.50,A,3345.000,S,15112.000,E,10,90,010124,,,A\r\n'
                b'$GNGGA,000000.5,3345.000,S,15112.000,E,1,08,1.2,5.0,M,3.0,M,,\r\n'
                b'$GNGGA,000001.5,3345.001,S,15112.002,E,1,10,1.0,6.0,M,3.0,M,,\r\n'
                b'$GNVTG,89,T,,M,,N,36,K,A\r\n')
        source = self._upload_chunked(sid, 'route.NMEA', data)
        self.assertEqual((source['format'], source['indexed_records']), ('NMEA', 3))
        path = f'/api/sessions/{sid}'
        file, = self.client.get(path).json()['files']
        self.assertEqual(file['epoch_fields'], source['epoch_fields'])
        self.assertNotIn('timestamp', file['epoch_fields'])
        columns = ['lat', 'lon', 'speed_mps', 'satellites_used']
        body = {'file_id': file['id'], 'config': {'epoch_fields': columns}, 'sync': True}
        preview = self.client.post(path + '/profiles/preview', json=body).json()
        self.assertEqual(preview['matched'], 3)
        self.assertEqual(preview['fields'], ['time', *columns])
        result = self.client.post(path + '/profiles', json=body).json()
        self.assertEqual(result['profile']['numeric_fields'], ['time', *columns])
        self.assertEqual(result['profile']['match_count'], 3)
        self.assertTrue(self.client.post(path + '/profiles', json=body).json()['reused'])
        full = self.client.post(path + '/profiles', json={'file_id': file['id'], 'sync': True}).json()
        self.assertNotEqual(result['id'], full['id'])
        self.assertIn('heading_deg', full['profile']['fields'])
        url = f"/api/profiles/{result['id']}"
        rows = self.client.get(url + '/records').json()['records']
        self.assertEqual([r['time'] for r in rows], [1704067199.5, 1704067200.5, 1704067201.5])
        self.assertIsNone(rows[0]['lat'])
        self.assertNotIn('heading_deg', rows[1])
        copied = self.client.post(url + '/log-text', json={'ids': [rows[1]['@id']]}).json()
        self.assertEqual((copied['heading_deg'], copied['altitude_m']), (90, 5))
        route = self.client.get(url + '/series?chart=map&ys=lat,lon').json()['rows']
        self.assertEqual((route[1]['lat'], route[1]['satellites_used'], route[2]['speed_mps']), (-33.75, 8, 10))
        stats = self.client.post(url + '/analyze', json={'kind': 'statistics', 'field': 'speed_mps'}).json()['metrics']
        self.assertAlmostEqual(stats['Mean'], (10 * 1852 / 3600 + 10) / 2)
        self.assertEqual((stats['Samples'], stats['Skipped rows']), (2, 1))
        jitter = self.client.post(url + '/analyze', json={'kind': 'jitter', 'field': 'time'}).json()['metrics']
        self.assertEqual((jitter['Samples'], jitter['Mean period (ms)']), (2, 1000))
        header = self.client.get(url + '/export?format=csv').text.splitlines()[0]
        self.assertEqual(header.split(','), ['line', 'time', *columns])
        exported = self.client.get(url + '/export?format=json').json()
        self.assertEqual(set(exported[1]), {'line', 'time', *columns})
        for invalid in ([], ['lat', 'lat'], ['not_present'], 'lat'):
            body['config']['epoch_fields'] = invalid
            self.assertEqual(self.client.post(path + '/profiles', json=body).status_code, 400)

    def test_message_profiles_without_position_fixes_and_repeated_satellites(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Sky view'}).json()['id']
        path = f'/api/sessions/{sid}/profiles'
        source = self._upload_chunked(sid, 'sky.nmea', b'$GPGSV,1,1,02,07,40,135,41,08,10,090,21,1\n'
                                      b'$GPGSA,A,3,07,09,,,,,,,,,,,1.2,0.8,0.9,1\n')
        self.assertEqual(source['indexed_records'], 0)
        self.assertEqual(source['message_types']['GSV']['samples'], 2)
        self.assertEqual(source['message_types']['GSV']['count'], 1)
        self.assertFalse(source['message_types']['GSV']['timed'])

        def extract(name, columns):
            cfg = {'gnss_message': name, 'epoch_fields': columns}
            return self.client.post(path, json={'file_id': source['id'], 'config': cfg, 'sync': True})

        gsv = extract('GSV', ['sv_id']).json()
        gsa = extract('GSA', ['sv_id']).json()
        self.assertNotEqual(gsa['id'], gsv['id'])
        self.assertTrue(extract('GSA', ['sv_id']).json()['reused'])
        self.assertEqual(extract('GGA', ['lat']).status_code, 400)
        self.assertEqual(extract('GSA', ['snr_dbhz']).status_code, 400)
        result = extract('GSV', ['sv_id', 'block', 'snr_dbhz']).json()
        url = f"/api/profiles/{result['id']}"
        rows = self.client.get(url + '/records').json()['records']
        self.assertEqual([(r['sv_id'], r['block'], r['time']) for r in rows], [(7, 1, None), (8, 2, None)])
        copied = self.client.post(url + '/log-text', json={'ids': [rows[1]['@id']]}).json()
        self.assertEqual(copied, {'sv_id': 8, 'block': 2, 'snr_dbhz': 21, 'time': None})
        stats = self.client.post(url + '/analyze', json={'field': 'snr_dbhz', 'x': 'line'}).json()
        self.assertEqual(stats['metrics']['Mean'], 31)

    def test_gnss_conditions_filter_before_analytics_and_preserve_shared_time(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Satellite quality'}).json()['id']
        path = f'/api/sessions/{sid}/profiles'
        source = self._upload_chunked(sid, 'day.nmea', (
            b'$GPGGA,235959.75,,,,,0,00,99.9,,,,,,\n'
            b'$GPGSV,1,1,01,03,10,090,42,1\n'
            b'$GNRMC,000000.25,A,4807.038,N,01131.000,E,2,50,010124,,,A\n'
            b'$GNGSV,1,1,02,07,40,135,41,08,10,090,21,1\n'
            b'$GNRMC,000001.25,V,,,,,,,010124,,,N\n'
            b'$GNGSV,1,1,01,11,20,080,,1\n'))
        self.assertTrue(source['message_types']['GSV']['timed'])
        self.assertIn('talker', source['message_types']['GSV']['text_fields'])
        self.assertIn('rmc_status', source['epoch_text_fields'])

        def rule(name, mode, op, value, kind='number'):
            return {'field_name': name, 'value_type': kind,
                    'condition': {'mode': mode, 'operator': op, 'value': value}}

        def run(cfg):
            request = {'file_id': source['id'], 'config': cfg, 'sync': True}
            preview = self.client.post(path + '/preview', json=request).json()
            result = self.client.post(path, json=request).json()
            url = f"/api/profiles/{result['id']}"
            rows = self.client.get(url + '/records').json()['records']
            self.assertEqual((preview['matched'], preview['scanned']),
                             (result['profile']['match_count'], result['profile']['scanned_count']))
            self.assertEqual([(r['line'], r['time']) for r in preview['rows']], [(r['line'], r['time']) for r in rows])
            return result, url, rows

        base = {'epoch_fields': ['fix_valid', 'rmc_status']}
        no_void = rule('rmc_status', 'exclude', 'eq', 'v', 'text')
        _, _, epochs = run(dict(base, field_rules=[no_void]))
        self.assertEqual([r['time'] for r in epochs], [1704067199.75, 1704067200.25])
        _, _, valid = run(dict(base, field_rules=[no_void, rule('fix_valid', 'require', 'eq', '1')]))
        self.assertEqual([r['line'] for r in valid], [2])
        cfg = {'gnss_message': 'GSV', 'epoch_fields': ['snr_dbhz', 'sv_id', 'talker']}
        unfiltered, _, all_rows = run(cfg)
        self.assertEqual([r['time'] for r in all_rows], [epochs[0]['time'], epochs[1]['time'], epochs[1]['time'], 1704067201.25])
        cfg['field_rules'] = [rule('talker', 'exclude', 'contains', 'gp', 'text'),
                              rule('snr_dbhz', 'require', 'gte', '41')]
        result, url, rows = run(cfg)
        self.assertNotEqual(result['id'], unfiltered['id'])
        self.assertEqual([r['sv_id'] for r in rows], [7])
        self.assertEqual(rows[0]['time'], valid[0]['time'])
        self.assertTrue(run(cfg)[0]['reused'])
        self.assertEqual(self.client.get(url + '/series?ys=snr_dbhz').json()['rows'][0]['time'], valid[0]['time'])
        self.assertEqual(self.client.post(url + '/analyze', json={'field': 'snr_dbhz'}).json()['metrics']['Mean'], 41)
        self.assertEqual([r['sv_id'] for r in self.client.get(url + '/export?format=json').json()], [7])
        cfg['field_rules'] = [rule('time', 'require', 'gt', '2024-01-01T00:00:00.25Z', 'timestamp')]
        self.assertEqual([r['sv_id'] for r in run(cfg)[2]], [11])
        cfg['field_rules'] = [rule('sv_id', 'exclude', 'gt', '0')]
        self.assertEqual(run(cfg)[2], [])
        for bad in [rule('missing', 'require', 'eq', '1'), rule('sv_id', 'require', 'gt', 'abc'),
                    rule('sv_id', 'bad', 'eq', '1')]:
            cfg['field_rules'] = [bad]
            for endpoint in [path, path + '/preview']:
                response = self.client.post(endpoint, json={'file_id': source['id'], 'config': cfg})
                self.assertEqual(response.status_code, 400)

    def test_subpacket_charts_sample_whole_epochs_without_exporting_hidden_identity(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Sky'}).json()['id']
        stream = bytearray()
        for i in range(40):
            stream.extend(f'$GPRMC,0000{i:02}.125,V,,,,,,,010124,,,N\r\n'.encode())
            satellites = ['07,10,090,40', '09,15,180,38']
            if i % 2:
                satellites.reverse()
            stream.extend(f'$GPGSV,1,1,02,{",".join(satellites)},1\r\n'.encode())
            stream.extend(b'$GAGSV,1,1,01,07,12,135,25,A\r\n$GAGSV,1,1,01,07,20,045,0,7\r\n')
        file = self._upload_chunked(sid, 'sky.nmea', bytes(stream))
        cfg = {'gnss_message': 'GSV', 'epoch_fields': ['snr_dbhz']}
        result = self.client.post(f'/api/sessions/{sid}/profiles', json={
            'file_id': file['id'], 'config': cfg, 'sync': True,
        }).json()
        path = f"/api/profiles/{result['id']}"
        series = self.client.get(path + '/series?chart=line&ys=snr_dbhz&limit=50').json()
        self.assertTrue(series['sampled'])
        self.assertEqual(series['total'], 160)
        self.assertLessEqual(series['returned'], 50)
        times = {}
        for row in series['rows']:
            times.setdefault(row['time'], {})[row['@track']] = row['snr_dbhz']
        self.assertEqual((min(times), max(times)), (1704067200.125, 1704067239.125))
        for values in times.values():
            self.assertEqual(values, {'GP 07 · sig 1': 40, 'GP 09 · sig 1': 38,
                                      'GA 07 · sig 10': 25, 'GA 07 · sig 7': 0})
        point = series['rows'][-1]
        self.assertEqual(self.client.post(path + '/log-text', json={'ids': [point['@id']]}).json(),
                         {'time': point['time'], 'snr_dbhz': point['snr_dbhz']})
        flat = self.client.get(path + '/series?chart=line&ys=snr_dbhz&split=false').json()
        self.assertNotIn('@track', flat['rows'][0])
        self.assertEqual(self.client.get(path + '/export?format=csv').text.splitlines()[0], 'line,time,snr_dbhz')

    def test_subpacket_charts_keep_packet_numbers_after_filtering(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'No clock'}).json()['id']
        data = b'$GPGSV,1,1,02,07,10,090,40,09,15,180,38\n$GPGSV,1,1,01,09,15,180,32\n' \
               b'$GPGSV,1,1,02,09,15,180,38,07,10,090,42\n'
        file = self._upload_chunked(sid, 'untimed.nmea', data)
        cfg = {'gnss_message': 'GSV', 'epoch_fields': ['snr_dbhz', 'sv_id'],
               'field_rules': [{'field_name': 'sv_id', 'condition': {'mode': 'require', 'operator': 'eq', 'value': '7'}}]}
        result = self.client.post(f'/api/sessions/{sid}/profiles', json={
            'file_id': file['id'], 'config': cfg, 'sync': True,
        }).json()
        series = self.client.get(f"/api/profiles/{result['id']}/series?ys=snr_dbhz").json()
        self.assertEqual(series['x'], 'packet')
        self.assertEqual([(p['@track'], p['packet'], p['time'], p['snr_dbhz']) for p in series['rows']],
                         [('GP 07', 1, None, 40), ('GP 07', 3, None, 42)])

    def test_nmea_requires_its_extension_and_index_discovers_late_fields(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Mixed receiver'}).json()['id']
        path = f'/api/sessions/{sid}'
        line = b'$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n'
        mixed = self._upload_chunked(sid, 'mixed.ubx', line)
        self.assertEqual((mixed['format'], mixed['indexed_records']), ('UBX', 0))
        raw = self._upload_chunked(sid, 'raw.log', line)
        self.assertEqual(raw['format'], 'TEXT')
        self.assertEqual(self.client.post(path + '/uploads/start', json={'name': 'a.ubx', 'format': 'nmea'}).status_code, 400)
        self.assertEqual(self.client.post(path + '/upload?name=a.log&format=NMEA', content=line).status_code, 400)
        self.assertEqual(self.client.patch(f"/api/files/{mixed['id']}", json={'format': 'NMEA'}).status_code, 400)
        body = {'file_id': raw['id'], 'config': {'epoch_fields': ['lat']}}
        self.assertEqual(self.client.post(path + '/profiles', json=body).status_code, 400)
        data = b''.join(f'$GPGGA,12{i//60:02}{i%60:02},,,,,0,00,99.9,,,,,,\n'.encode() for i in range(250))
        data += b'$GPGST,120409,1.5,4,3,90,3,4,6\n'
        source = self.client.post(path + '/upload?name=late.nmea&sync=true', content=data).json()['file']
        self.assertEqual(source['indexed_records'], 250)
        self.assertIn('h_acc_m', source['epoch_fields'])
        override = f"/api/files/{source['id']}"
        text = self.client.patch(override, json={'format': 'TEXT', 'sync': True}).json()['file']
        self.assertEqual((text['indexed_records'], text['epoch_fields']), (251, []))
        restored = self.client.patch(override, json={'format': 'NMEA', 'sync': True}).json()['file']
        self.assertEqual(restored['epoch_fields'], source['epoch_fields'])

    def test_guided_candidates_extraction_external_sort_and_exports(self) -> None:
        sid = self.client.post("/api/sessions", json={"name": "GNSS & CPU"}).json()["id"]
        lines = []
        for i in range(18):
            lat = 37.4200 + (17 - i) * 0.001
            lon = -122.0840 + i * 0.0005
            alt = 10.0 + ((i * 7) % 13)
            lines.append(
                f"{1700000000000 + i * 1000} [GNSS] FIX lat: {lat:.6f} lon: {lon:.6f} hMSL: {alt:.1f} (m) velocity: {1.5 + i * 0.1:.2f}"
            )
        lines.append("1700000019000 [GNSS] GNSS shutdown")
        lines.append("1700000020000 cpu_of_threads: 3.0, 2.5, 1.0, 0.0")
        raw = ("\n".join(lines) + "\n").encode("utf-8")

        f = self._upload_chunked(sid, "gnss.log", raw)
        self.assertEqual(f["format"], "TEXT")
        self.assertEqual(f["indexed_records"], 20)

        # Candidate discovery with criteria
        cands = self.client.post(
            f"/api/sessions/{sid}/candidates",
            json={
                "file_id": f["id"],
                "criteria": [{"operator": "contains", "text": "GNSS"}, {"operator": "contains", "text": "FIX"}],
                "criteria_mode": "all",
                "case_sensitive": False,
            },
        )
        self.assertEqual(cands.status_code, 200)
        cand_names = {c["field_name"] for c in cands.json()["candidates"]}
        self.assertTrue({"lat", "lon", "hMSL", "velocity"}.issubset(cand_names))

        # Guided extraction profile
        cfg = {
            "mode": "guided",
            "criteria_mode": "all",
            "case_sensitive": False,
            "criteria": [{"operator": "contains", "text": "GNSS"}, {"operator": "contains", "text": "FIX"}],
            "field_rules": [
                {"source_label": "lat", "field_name": "lat", "value_type": "number"},
                {"source_label": "lon", "field_name": "lon", "value_type": "number"},
                {"source_label": "hMSL", "field_name": "hMSL", "value_type": "number"},
                {"source_label": "velocity", "field_name": "velocity", "value_type": "number"},
            ],
            "timestamp_field": "",
            "unit": "auto",
            "binary": [],
        }
        prof_res = self.client.post(
            f"/api/sessions/{sid}/profiles",
            json={"name": "GNSS Fix", "file_id": f["id"], "config": cfg, "sync": True},
        )
        self.assertEqual(prof_res.status_code, 200, prof_res.text)
        pid = prof_res.json()["id"]
        self.assertEqual(prof_res.json()["profile"]["match_count"], 18)

        # External merge sort on hMSL descending (SORT_CHUNK_SIZE=5 forces 4 disk runs!)
        rec_res = self.client.get(
            f"/api/profiles/{pid}/records?sort_field=hMSL&direction=desc&offset=0&limit=18"
        )
        self.assertEqual(rec_res.status_code, 200)
        body = rec_res.json()
        self.assertEqual(body["sort_method"], "external_merge_sort")
        vals = [r["hMSL"] for r in body["records"]]
        self.assertEqual(vals, sorted(vals, reverse=True))
        # Verify temp run files were cleaned up
        self.assertEqual(list((config.DATA_DIR / "tmp").glob("extsort_*.jsonl")), [])

        # Series endpoint validation + histogram + map + export CSV/JSON
        bad_map = self.client.get(f"/api/profiles/{pid}/series?chart=map&x=time&ys=lat")
        self.assertEqual(bad_map.status_code, 400)
        good_map = self.client.get(f"/api/profiles/{pid}/series?chart=map&x=time&ys=lat,lon,hMSL")
        self.assertEqual(good_map.status_code, 200)
        self.assertEqual(len(good_map.json()["rows"]), 18)
        hist = self.client.get(f"/api/profiles/{pid}/series?chart=histogram&x=time&ys=hMSL&bins=6")
        self.assertEqual(hist.status_code, 200)
        self.assertEqual(sum(r["count"] for r in hist.json()["rows"]), 18)

        csv_exp = self.client.get(f"/api/profiles/{pid}/export?format=csv")
        self.assertEqual(csv_exp.status_code, 200)
        self.assertIn("hMSL", csv_exp.text.splitlines()[0])
        json_exp = self.client.get(f"/api/profiles/{pid}/export?format=json")
        self.assertEqual(json_exp.status_code, 200)
        self.assertEqual(len(json.loads(json_exp.text)), 18)

        # Numeric list flattening (cpu_of_threads)
        cpu_cfg = {
            "mode": "guided",
            "criteria_mode": "all",
            "criteria": [{"operator": "contains", "text": "cpu_of_threads"}],
            "field_rules": [{"source_label": "cpu_of_threads", "field_name": "cpu", "value_type": "number_list"}],
        }
        cpu_prof = self.client.post(
            f"/api/sessions/{sid}/profiles",
            json={"name": "CPU", "file_id": f["id"], "config": cpu_cfg, "sync": True},
        ).json()
        self.assertEqual(cpu_prof["profile"]["match_count"], 1)
        self.assertTrue({"cpu_0", "cpu_1", "cpu_2", "cpu_3"}.issubset(set(cpu_prof["profile"]["fields"])))

    def test_concurrent_windows_share_extraction_and_keep_table_filters_independent(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Drive'}).json()['id']
        file = self._upload_chunked(sid, 'speed.log', b'1 speed=3\nignored\n2 speed=7\n')
        path = f'/api/sessions/{sid}'
        cfg = {'mode': 'regex', 'regex': r'speed=(?P<speed>\d+)', 'flags': 'i'}
        start = threading.Barrier(2)

        def extract(name):
            start.wait(timeout=5)
            return self.client.post(path + '/profiles', json={
                'name': name, 'file_id': file['id'], 'config': cfg, 'sync': True,
            }).json()

        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(extract, ['Table', 'Chart'])
        self.assertEqual({a['reused'], b['reused']}, {True, False})
        self.assertEqual(a['id'], b['id'])
        self.assertEqual(a['job_id'], b['job_id'])
        self.assertEqual([a['status'], b['status']], ['ready', 'ready'])
        url = f"/api/profiles/{a['id']}/records"
        filtered = self.client.get(url, params={'contains': 'speed=7'}).json()
        full = self.client.get(url).json()
        self.assertEqual((filtered['total'], full['total']), (1, 2))
        self.assertEqual(filtered['records'], full['records'][1:])
        self.assertEqual([r['speed'] for r in full['records']], [3, 7])
        session = self.client.get(path).json()
        self.assertEqual([p['id'] for p in session['profiles']], [a['id']])
        self.assertEqual([j['id'] for j in session['jobs'] if j['kind'] == 'extract'], [a['job_id']])

    def test_reuse_respects_matcher_options_and_zero_matches(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Signals'}).json()['id']
        file = self._upload_chunked(sid, 'signals.log', b'1000 speed=3 payload_hex=0102\n2000 SPEED=7 payload_hex=0304\n')
        cfg = {'mode': 'regex', 'regex': r'(?P<ts>\d+) speed=(?P<speed>\d+)', 'flags': 'i',
               'binary': [{'field_name': 'signal', 'offset': 0, 'type': 'u8'}]}

        def extract(**options):
            return self.client.post(f'/api/sessions/{sid}/profiles', json={
                'file_id': file['id'], 'config': {**cfg, **options}, 'sync': True,
            }).json()

        def records(result):
            return self.client.get(f"/api/profiles/{result['id']}/records").json()['records']

        first = extract()
        self.assertEqual(records(extract()), records(first))
        self.assertEqual(extract(flags='')['profile']['match_count'], 1)
        self.assertEqual(records(extract(unit='ms'))[0]['time'], 1)
        self.assertEqual(records(extract(timestamp_field='speed'))[0]['time'], 3)
        self.assertEqual(records(extract(binary=[dict(cfg['binary'][0], offset=1)]))[0]['signal'], 2)
        condition = {'field_name': 'speed', 'condition': {'mode': 'require', 'operator': 'gt', 'value': '10'}}
        empty = extract(field_rules=[condition])
        self.assertEqual(records(empty), [])
        self.assertEqual(extract(field_rules=[condition])['id'], empty['id'])
        self.assertEqual(extract()['id'], first['id'])

    def test_reuse_tracks_source_scope_and_reindex_with_unchanged_row_count(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Source'}).json()['id']
        other = self.client.post('/api/sessions', json={'name': 'Other'}).json()['id']
        a = self._upload_chunked(sid, 'a.log', b'speed=3\n')['id']

        def extract(fid='', session=sid):
            return self.client.post(f'/api/sessions/{session}/profiles', json={'file_id': fid, 'sync': True}).json()

        first = extract(a)
        initial = extract()
        self.assertNotEqual(initial['id'], first['id'])
        self.assertEqual(extract()['id'], initial['id'])
        self.assertEqual(extract(session=other)['profile']['match_count'], 0)
        b = self._upload_chunked(sid, 'b.log', b'speed=4\n')['id']
        self.assertNotEqual(extract(b)['id'], first['id'])
        self.assertEqual(extract(a)['id'], first['id'])
        self.assertEqual(extract()['profile']['match_count'], 2)
        self.client.delete(f'/api/files/{a}')
        self.assertEqual(extract()['profile']['match_count'], 1)
        self.assertEqual(self.client.post(f'/api/sessions/{sid}/profiles', json={'file_id': a}).status_code, 404)
        before = extract(b)
        self.client.patch(f'/api/files/{b}', json={'format': 'TEXT', 'sync': True})
        after = extract(b)
        self.assertNotEqual(before['id'], after['id'])
        url = '/api/profiles/' + after['id']
        row, = self.client.get(url + '/records').json()['records']
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': [row['@id']]}).text, 'speed=4')
        self.client.delete(url)
        self.assertNotEqual(extract(b)['id'], after['id'])

    def test_field_exclusion_applies_before_preview_analysis_export_and_pattern_reuse(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Position'}).json()['id']
        path = f'/api/sessions/{sid}'
        logs = (b'1.0 GNSS_DR postype:[0] flags:[3]\n2.0 GNSS_DR postype:[3] flags:[0]\n'
                b'3.0 OTHER postype:[3]\n4.0 GNSS_DR missing\n5.0 GNSS_DR postype:[10]\n')
        file = self._upload_chunked(sid, 'position.log', logs)
        field = {'field_name': 'postype', 'source_label': 'postype', 'value_type': 'number'}
        cfg = {'mode': 'guided', 'criteria': [{'operator': 'contains', 'text': 'GNSS_DR'}], 'field_rules': [field]}
        request = {'file_id': file['id'], 'config': cfg}
        preview = self.client.post(path + '/profiles/preview', json=request).json()
        self.assertEqual([row['line'] for row in preview['rows']], [1, 2, 4, 5])
        field['condition'] = {'mode': 'exclude', 'operator': 'eq', 'value': '0'}
        preview = self.client.post(path + '/profiles/preview', json=request).json()
        self.assertEqual(preview['matched'], 3)
        self.assertEqual([row['line'] for row in preview['rows']], [2, 4, 5])
        result = self.client.post(path + '/profiles', json={**request, 'sync': True}).json()
        url = '/api/profiles/' + result['id']
        self.assertEqual(result['profile']['match_count'], 3)
        self.assertEqual([row['line'] for row in self.client.get(url + '/records').json()['records']], [2, 4, 5])
        series = self.client.get(url + '/series?chart=line&ys=postype').json()
        self.assertEqual([row.get('postype') for row in series['rows']], [3, None, 10])
        stats = self.client.post(url + '/analyze', json={'kind': 'statistics', 'field': 'postype'}).json()
        self.assertEqual(stats['metrics']['Mean'], 6.5)
        self.assertEqual([row['line'] for row in self.client.get(url + '/export?format=json').json()], [2, 4, 5])
        pattern = {'name': 'Fix', 'regex': preview['regex'], 'flags': preview['flags'], 'config': cfg}
        self.client.post(path + '/patterns', json=pattern)
        self.client.patch(path, json={'layout': {'windows': [{'fieldRules': [field]}]}})
        exported = self.client.get(path + '/export-config').json()
        target = self.client.post('/api/sessions', json={'name': 'Another drive'}).json()['id']
        imported = self.client.post(f'/api/sessions/{target}/import-config', json=exported).json()
        self.assertEqual(imported['layout']['windows'][0]['fieldRules'], [field])
        saved = next(p for p in imported['patterns'] if p['session_id'] == target)
        self.assertEqual(saved['config']['field_rules'], [field])
        second = self._upload_chunked(target, 'other.log', b'GNSS_DR postype:0\nGNSS_DR postype:2\n')
        replay = self.client.post(f'/api/sessions/{target}/profiles/preview', json={
            'file_id': second['id'], 'config': dict(saved['config'], mode='regex', regex=saved['regex'], flags=saved['flags']),
        }).json()
        self.assertEqual([row['postype'] for row in replay['rows']], [2])
        field['condition'] = {'mode': 'require', 'operator': 'gte', 'value': '3'}
        preview = self.client.post(path + '/profiles/preview', json=request).json()
        self.assertEqual([row['line'] for row in preview['rows']], [2, 5])
        included = self.client.post(path + '/profiles', json={**request, 'sync': True}).json()
        self.assertEqual(included['profile']['match_count'], 2)
        self.assertEqual(included['profile']['config']['field_rules'], [field])
        field['condition']['value'] = 'invalid'
        for endpoint in ('/api/matcher/compile', path + '/profiles/preview', path + '/profiles'):
            self.assertEqual(self.client.post(endpoint, json=request).status_code, 400)

    def test_dlt_clipboard_uses_capture_time_and_frame_header_not_search_metadata(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'DLT copy'}).json()['id']
        payload = ('[BAM][GNSS_DR] Position iTOW:[110261900], (degrees):[16.0661861, 108.2139469], '
                   'ecu=payload data, flags:[1], ' + 'x' * 300 + '  # 1051')
        raw = payload.encode() + b'\0'
        stamp = int(datetime(2026, 7, 6, 6, 37, 24, tzinfo=timezone.utc).timestamp())
        storage = b'DLT\x01' + struct.pack('<Ii4s', stamp, 1000, b'ECU')
        body = struct.pack('!4sIIBB4s4s', b'IBAM', 990, 487705, 0x41, 1, b'GBAM', b'GMNG')
        body += struct.pack('<IH', 0x200, len(raw)) + raw
        frame = storage + struct.pack('!BBH', 0x3d, 147, len(body) + 4) + body
        file = self._upload_chunked(sid, 'route.dlt', b'!' * 65534 + frame)
        pid = self.client.post(f'/api/sessions/{sid}/profiles', json={
            'file_id': file['id'], 'sync': True,
            'config': {'mode': 'regex', 'regex': r'message_counter=(?P<counter>\d+)'},
        }).json()['id']
        url = f'/api/profiles/{pid}'
        expected = '2026/07/06 13:37:24.001000 48.7705 147 IBAM GBAM GMNG 990 log info verbose 1\n\n' + payload
        point = self.client.get(url + '/series?chart=line&ys=counter').json()['rows'][0]
        for sort in ('line', 'time', 'counter'):
            row = self.client.get(url + '/records?contains=GNSS_DR&sort_field=' + sort).json()['records'][0]
            self.assertIn('payload_hex=', row['text'])
            self.assertEqual(row['@id'], point['@id'])
            result = self.client.post(url + '/log-text', json={'ids': [row['@id']], 'time_zone': 'Asia/Ho_Chi_Minh',
                                                               'utc_offset_minutes': 420})
            self.assertEqual(result.text, expected)
        with db.connect() as con:
            con.execute('UPDATE records SET source_offset=NULL, source_size=NULL')
            con.execute('UPDATE extracted SET record_id=NULL')
        request = {'ids': [point['@id']], 'utc_offset_minutes': 420}
        self.assertEqual(self.client.post(url + '/log-text', json=request).text, expected)
        self.assertEqual(self.client.post(url + '/log-text', json=request).text, expected)
        Path(file['path']).unlink()
        self.assertEqual(self.client.post(url + '/log-text', json=request).status_code, 409)

    def test_dlt_info_debug_deduplication_end_to_end_and_clipboard(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'DLT dedup'}).json()['id']

        def frame(stamp_s: int, micros: int, ticks: int, counter: int, subtype: int, text: str) -> bytes:
            raw = text.encode() + b'\0'
            storage = b'DLT\x01' + struct.pack('<Ii4s', stamp_s, micros, b'ECU')
            body = struct.pack('!4sIIBB4s4s', b'IBAM', 990, ticks, (subtype << 4) | 1, 1, b'GBAM', b'GMNG')
            body += struct.pack('<IH', 0x200, len(raw)) + raw
            return storage + struct.pack('!BBH', 0x3d, counter, len(body) + 4) + body

        base = int(datetime(2026, 7, 6, 6, 37, 24, tzinfo=timezone.utc).timestamp())
        # 10 Hz DEBUG over 0.0..1.0s with 1 Hz INFO overlaps at 0.0s (DEBUG first) and 1.0s (INFO first).
        chunks = [
            frame(base, 0, 10000, 1, 5, 'speed=10'),
            frame(base, 0, 10001, 2, 4, 'speed=10'),
        ]
        for step in range(1, 10):
            chunks.append(frame(base, step * 100000, 10000 + step * 1000, step + 2, 5, f'speed={10 + step}'))
        chunks.extend([
            frame(base + 1, 0, 20000, 12, 4, 'speed=20'),
            frame(base + 1, 0, 20001, 13, 5, 'speed=20'),
        ])
        file = self._upload_chunked(sid, 'rate.dlt', b''.join(chunks))
        self.assertEqual(file['indexed_records'], 11)

        cfg = {'mode': 'regex', 'regex': r'speed=(?P<speed>\d+)'}
        preview = self.client.post(f'/api/sessions/{sid}/profiles/preview', json={'file_id': file['id'], 'config': cfg}).json()
        self.assertEqual(preview['matched'], 11)
        pid = self.client.post(f'/api/sessions/{sid}/profiles', json={'file_id': file['id'], 'config': cfg, 'sync': True}).json()['id']
        url = f'/api/profiles/{pid}'
        rows = self.client.get(url + '/records').json()['records']
        self.assertEqual([r['line'] for r in rows], list(range(2, 13)))
        self.assertIn('message_subtype=4', rows[0]['text'])
        self.assertIn('message_subtype=4', rows[-1]['text'])

        jitter = self.client.post(url + '/analyze', json={
            'kind': 'jitter', 'field': 'time', 'period': 100.0, 'tolerance': 1.0,
        }).json()
        self.assertEqual(jitter['metrics']['Samples'], 10)
        self.assertAlmostEqual(jitter['metrics']['Min period (ms)'], 99.9, places=3)
        self.assertAlmostEqual(jitter['metrics']['Max period (ms)'], 100.0, places=3)
        self.assertNotIn('Failures (first 200)', jitter['tables'])

        # Verify direct and legacy source-span clipboard recovery both return the kept INFO frames.
        ids = [rows[0]['@id'], rows[-1]['@id']]
        expected = (
            '2026/07/06 06:37:24.000000 1.0001 2 IBAM GBAM GMNG 990 log info verbose 1\n\nspeed=10\n'
            '2026/07/06 06:37:25.000000 2.0000 12 IBAM GBAM GMNG 990 log info verbose 1\n\nspeed=20'
        )
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': ids, 'utc_offset_minutes': 0}).text, expected)
        with db.connect() as con:
            con.execute('UPDATE records SET source_offset=NULL, source_size=NULL')
            con.execute('UPDATE extracted SET record_id=NULL')
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': ids, 'utc_offset_minutes': 0}).text, expected)

    def test_dlt_monotonic_clock_suspend_resume_and_reboot_lifecycles(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'DLT lifecycles'}).json()['id']

        def frame(stamp_s: int, micros: int, ticks: int, counter: int, payload: str) -> bytes:
            raw = payload.encode() + b'\0'
            storage = b'DLT\x01' + struct.pack('<Ii4s', stamp_s, micros, b'INAD')
            body = struct.pack('!4sIIBB4s4s', b'INAD', 3567, ticks, 0x41, 1, b'NAVD', b'LOCM')
            body += struct.pack('<IH', 0x200, len(raw)) + raw
            return storage + struct.pack('!BBH', 0x3d, counter, len(body) + 4) + body

        base = int(datetime(2026, 12, 15, 19, 8, 35, tzinfo=timezone.utc).timestamp())
        # Lifecycle 1: 3 frames flushed on resume with identical PC UTC time, ticks at 44.2709s, 45.2709s, 46.2709s.
        # Delivered out of tick order (45.2709 before 44.2709) to verify secondary sort by monotonic ticks.
        # Lifecycle 2: target reboots at base+30s; ticks reset to 1.0s, 2.0s, 3.0s.
        chunks = [
            frame(base, 672747, 452709, 2, 'fix=2'),
            frame(base, 672747, 442709, 1, 'fix=1'),
            frame(base, 672747, 462709, 3, 'fix=3'),
            frame(base + 30, 0, 20000, 5, 'fix=5'),
            frame(base + 30, 0, 10000, 4, 'fix=4'),
            frame(base + 30, 0, 30000, 6, 'fix=6'),
        ]
        file = self._upload_chunked(sid, 'lifecycles.dlt', b''.join(chunks))
        self.assertEqual(file['indexed_records'], 6)

        cfg = {'mode': 'regex', 'regex': r'fix=(?P<fix>\d+)'}
        preview = self.client.post(f'/api/sessions/{sid}/profiles/preview', json={'file_id': file['id'], 'config': cfg}).json()
        self.assertEqual([r['fix'] for r in preview['rows']], [1, 2, 3, 4, 5, 6])
        self.assertEqual([r['dlt_lifecycle'] for r in preview['rows']], [1, 1, 1, 2, 2, 2])

        pid = self.client.post(f'/api/sessions/{sid}/profiles', json={'file_id': file['id'], 'config': cfg, 'sync': True}).json()['id']
        url = f'/api/profiles/{pid}'
        rows = self.client.get(url + '/records').json()['records']
        self.assertEqual([r['fix'] for r in rows], [1, 2, 3, 4, 5, 6])
        self.assertAlmostEqual(rows[0]['time'], 44.2709, places=4)
        self.assertAlmostEqual(rows[1]['time'], 45.2709, places=4)
        self.assertAlmostEqual(rows[2]['time'], 46.2709, places=4)
        self.assertAlmostEqual(rows[3]['dlt_monotonic_time'], 1.0, places=4)
        self.assertGreater(rows[3]['time'], rows[2]['time'])

        # Chart series X-axis uses monotonic time and stays strictly increasing across lifecycles.
        series = self.client.get(url + '/series?chart=line&x=time&ys=fix').json()['rows']
        times = [p['time'] for p in series]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(times)), 6)

        # Jitter uses monotonic time (not stalled client UTC) and skips the reboot boundary.
        jitter = self.client.post(url + '/analyze', json={
            'kind': 'jitter', 'field': 'time', 'period': 1000.0, 'tolerance': 5.0,
        }).json()
        self.assertEqual(jitter['metrics']['Samples'], 4)
        self.assertEqual(jitter['metrics']['Lifecycle transitions'], 1)
        self.assertEqual(jitter['metrics']['Duplicate timestamps'], 0)
        self.assertEqual(jitter['metrics']['Failures'], 0)
        self.assertAlmostEqual(jitter['metrics']['Mean period (ms)'], 1000.0, places=3)

        # Clipboard recovery still returns the exact original DLT frames after reordering.
        copied = self.client.post(url + '/log-text', json={'ids': [rows[0]['@id'], rows[3]['@id']], 'utc_offset_minutes': 0}).text
        self.assertIn('2026/12/15 19:08:35.672747 44.2709 1 INAD NAVD LOCM 3567 log info verbose 1\n\nfix=1', copied)
        self.assertIn('2026/12/15 19:09:05.000000 1.0000 4 INAD NAVD LOCM 3567 log info verbose 1\n\nfix=4', copied)

    def test_original_csv_and_text_copy_preserves_format_and_multi_file_order(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Original rows'}).json()['id']
        quoted = '"001.200";"a; ""quote""\r\nnext";00007;'
        self._upload_chunked(sid, 'a.csv', ('\ufefftimestamp;message;x;y\r\n\r\n' + quoted + '\r\n').encode())
        # Different delimiter and timestamp spelling, identical normalized search data and line number.
        other = '1.2,"a; ""quote""\r\nnext",00007,'
        self._upload_chunked(sid, 'b.csv', ('timestamp,message,x,y\n' + other).encode())
        raw = '  [DLT] ecu=ECU payload_hex=café  \t'
        self._upload_chunked(sid, 'text.log', (raw + '\r\n').encode())
        pid = self.client.post(f'/api/sessions/{sid}/profiles', json={'sync': True}).json()['id']
        url = f'/api/profiles/{pid}'
        a, b, c = self.client.get(url + '/records').json()['records']
        ids = [c['@id'], b['@id'], a['@id']]
        expected = '\n'.join((raw, other, quoted))
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': ids}).text, expected)
        with db.connect() as con:
            con.execute('UPDATE extracted SET record_id=NULL')
            con.execute('UPDATE records SET source_offset=NULL, source_size=NULL')
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': ids}).text, expected)

    def test_packet_copy_distinguishes_messages_from_the_same_frame(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Packets'}).json()['id']
        messages = b''.join(struct.pack('!HHIHHBBBB', 0x1234, method, 8 + len(data), 1, 2, 1, 1, 2, 0) + data
                            for method, data in [(0x8001, b'speed=3'), (0x8002, b'\xff\x00\x07')])
        udp = struct.pack('!HHHH', 30000, 30001, 8 + len(messages), 0) + messages
        ip = struct.pack('!BBHHHBBHII', 0x45, 0, len(udp) + 20, 0, 0, 64, 17, 0, 0x0a000001, 0x0a000002) + udp
        capture = struct.pack('<IHHIIII', 0xa1b23c4d, 2, 4, 0, 0, 65535, 101)
        capture += struct.pack('<IIII', 1700000000, 999999999, len(ip), len(ip)) + ip
        file = self._upload_chunked(sid, 'wire.pcap', capture)
        pid = self.client.post(f'/api/sessions/{sid}/profiles', json={'file_id': file['id'], 'sync': True}).json()['id']
        url = f'/api/profiles/{pid}'
        a, b = self.client.get(url + '/records').json()['records']
        text = self.client.post(url + '/log-text', json={'ids': [b['@id'], a['@id']]}).text
        prefix = f'1\t2023/11/14 22:13:20.999999999\t10.0.0.1:30000\t10.0.0.2:30001\tSOME/IP\t{len(ip)}\tNOTIFICATION\t0x1234\t'
        self.assertEqual(text, prefix + '0x8002\t0x0001\t0x0002\tE_OK\tff 00 07\n' + prefix + '0x8001\t0x0001\t0x0002\tE_OK\tspeed=3')
        with db.connect() as con:
            con.execute('UPDATE records SET capture_ns=NULL')
            con.execute('UPDATE extracted SET record_id=NULL')
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': [b['@id'], a['@id']]}).text, text)

    def test_ubx_aligns_windows_by_itow_without_nav_pvt_and_sorts_by_gps_time_ms(self) -> None:
        from tests.test_ubx import frame, ins, pos, sat

        sid = self.client.post('/api/sessions', json={'name': 'UBX iTOW'}).json()['id']
        # Stream crosses GPS week rollover with NAV-POSLLH (no NAV-PVT), NAV-TIMEGPS, 1 Hz NAV-SAT, and 2 Hz ESF-INS.
        timegps = frame(0x0120, struct.pack('<IihbBI', 500, 0, 2330, 18, 7, 10))
        payload = (
            pos(604799500) + sat(604799500) + ins(604799500, 0x3f)
            + ins(0, 0x3f)
            + timegps + pos(500) + sat(500) + ins(500, 0x3f)
        )
        source = self._upload_chunked(sid, 'no_pvt.ubx', payload)
        self.assertEqual(source['format'], 'UBX')
        self.assertEqual(source['ubx_clock']['week'], 2329)
        self.assertIn('gps_time_ms', source['epoch_fields'])
        self.assertIn('gps_time_ms', source['message_types']['ESF-INS']['fields'])
        self.assertIn('gps_time_ms', source['message_types']['NAV-SAT']['fields'])

        url = f'/api/sessions/{sid}/profiles'
        pos_p = self.client.post(url, json={
            'file_id': source['id'], 'config': {'epoch_fields': ['itow_ms', 'gps_time_ms', 'lat']}, 'sync': True,
        }).json()['profile']
        ins_p = self.client.post(url, json={
            'file_id': source['id'], 'config': {'gnss_message': 'ESF-INS', 'epoch_fields': ['itow_ms', 'gps_time_ms', 'gyro_x_dps']}, 'sync': True,
        }).json()['profile']
        sat_p = self.client.post(url, json={
            'file_id': source['id'], 'config': {'gnss_message': 'NAV-SAT', 'epoch_fields': ['itow_ms', 'gps_time_ms', 'sv_id']}, 'sync': True,
        }).json()['profile']

        pos_rows = self.client.get(f"/api/profiles/{pos_p['id']}/records").json()['records']
        ins_rows = self.client.get(f"/api/profiles/{ins_p['id']}/records?sort_field=gps_time_ms&direction=desc").json()['records']
        sat_rows = self.client.get(f"/api/profiles/{sat_p['id']}/records").json()['records']

        self.assertEqual([r['time'] for r in pos_rows], [604799.5, 604800.5])
        self.assertEqual([r['time'] for r in ins_rows], [604800.5, 604800.0, 604799.5])
        self.assertEqual([r['gps_time_ms'] for r in ins_rows], [
            2330 * 604_800_000 + 500,
            2330 * 604_800_000,
            2329 * 604_800_000 + 604799500,
        ])
        self.assertEqual(sorted({r['time'] for r in sat_rows}), [604799.5, 604800.5])

    def test_chart_pins_keep_row_identity_and_coexist_with_older_bookmarks(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Pins'}).json()['id']
        url = f'/api/sessions/{sid}'
        self.client.post(url + '/bookmarks', json={'note': 'Old bookmark', 'line_no': 1})
        with db.connect() as con:
            con.executescript(
                'ALTER TABLE bookmarks RENAME TO bookmarks_old;'
                'CREATE TABLE bookmarks (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, profile_id TEXT NOT NULL DEFAULT "", '
                'line_no INTEGER, time_val REAL, label TEXT NOT NULL DEFAULT "", note TEXT NOT NULL, created_at TEXT NOT NULL);'
                'INSERT INTO bookmarks SELECT id, session_id, profile_id, line_no, time_val, label, note, created_at FROM bookmarks_old;'
                'DROP TABLE bookmarks_old;'
            )
        db.init_db()
        file = self._upload_chunked(sid, 'drive.log', b'1.0 speed=30\n1.0 speed=20\n')
        pid = self.client.post(url + '/profiles', json={'file_id': file['id'], 'sync': True}).json()['id']
        rows = self.client.get(f'/api/profiles/{pid}/records').json()['records']
        pin = {'window_id': 'win', 'plot': 'line', 'series': 'speed', 'row_id': rows[1]['@id'], 'x': 1, 'y': 20}
        payload = {'profile_id': pid, 'time_val': 1, 'pin': pin, 'note': 'Drop'}
        other = self.client.post('/api/sessions', json={'name': 'Other'}).json()['id']
        self.assertEqual(self.client.post(f'/api/sessions/{other}/bookmarks', json=payload).status_code, 404)
        bid = self.client.post(url + '/bookmarks', json=payload).json()['id']
        path = f'/api/bookmarks/{bid}'
        self.assertEqual(self.client.patch(path, json={'note': '  '}).status_code, 400)
        self.client.patch(path, json={'note': 'Drop < 25\nCheck sensor'})
        saved, old = self.client.get(url).json()['bookmarks']
        self.assertEqual((saved['line_no'], saved['pin'], saved['note']), (2, pin, 'Drop < 25\nCheck sensor'))
        self.assertIsNone(old['pin'])
        self.assertEqual(old['note'], 'Old bookmark')
        self.client.delete(path)
        self.assertEqual(self.client.get(url).json()['bookmarks'], [old])
        self.assertEqual(self.client.patch(path, json={'note': 'stale'}).status_code, 404)

    def test_selected_logs_preserve_source_identity_order_and_profile_scope(self) -> None:
        sid = self.client.post('/api/sessions', json={'name': 'Copy logs'}).json()['id']
        first = '1.0 speed=3 ' + 'x' * 400
        second = '1.0 speed=4 café'
        fa = self._upload_chunked(sid, 'a.log', (first + '\nignored\n').encode())
        self._upload_chunked(sid, 'b.log', (second + '\n').encode())
        cfg = {'mode': 'regex', 'regex': r'speed=(?P<speed>\d+)'}
        profiles = [self.client.post(f'/api/sessions/{sid}/profiles', json={
            'file_id': fid, 'config': cfg, 'sync': True,
        }).json()['id'] for fid in ('', fa['id'])]
        url = f'/api/profiles/{profiles[0]}'
        rows = self.client.get(url + '/series?chart=timeline&ys=speed').json()['rows']
        self.assertEqual([r['line'] for r in rows], [1, 1])
        self.assertEqual(len(rows[0]['text']), 160)
        a, b = [r['@id'] for r in rows]
        copied = self.client.post(url + '/log-text', json={'ids': [b, a]})
        self.assertEqual(copied.text, second + '\n' + first)
        self.assertEqual(self.client.post(f'/api/profiles/{profiles[1]}/log-text', json={'ids': [a]}).status_code, 404)
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': [a, 0]}).status_code, 404)
        self.assertEqual(self.client.post(url + '/log-text', json={'ids': []}).status_code, 422)
        moving = self.client.post(url + '/analyze', json={'kind': 'statistics', 'field': 'speed', 'high': 3}).json()
        self.assertEqual(moving['plots']['Moving statistics']['rows'][1]['@id'], b)
        self.assertEqual(moving['tables']['Failures (first 200)'][0]['@id'], b)
        jitter = self.client.post(url + '/analyze', json={'kind': 'jitter'}).json()
        self.assertEqual(jitter['plots']['Jitter']['rows'][0]['@id'], b)
        overlay = self.client.post(f'/api/sessions/{sid}/compare', json={'profile_ids': profiles}).json()
        self.assertEqual(overlay['sets'][0]['rows'][1]['@id'], b)
        self.assertNotIn('@id', self.client.get(url + '/export?format=json').json()[0])

    def test_exact_jitter_statistics_sketch_and_cross_window_compare(self) -> None:
        sid = self.client.post("/api/sessions", json={"name": "Timing & Analytics"}).json()["id"]
        ts_list = [37.5190, 38.5190, 39.5187, 40.5190, 41.5190, 42.5189, 43.5191, 44.5190]
        raw_a = "\n".join(f"{t:.4f} val={10 + i * 0.5:.2f} seq={i}" for i, t in enumerate(ts_list)) + "\n"
        raw_b = "\n".join(f"{t + 0.005:.4f} val={12 + i * 0.4:.2f} seq={i}" for i, t in enumerate(ts_list)) + "\n"
        fa = self._upload_chunked(sid, "stream_a.log", raw_a.encode())
        fb = self._upload_chunked(sid, "stream_b.log", raw_b.encode())

        cfg = {
            "mode": "guided",
            "criteria_mode": "all",
            "criteria": [],
            "field_rules": [
                {"source_label": "val", "field_name": "val", "value_type": "number"},
                {"source_label": "seq", "field_name": "seq", "value_type": "number"},
            ],
        }
        pa = self.client.post(f"/api/sessions/{sid}/profiles", json={"name": "Stream A", "file_id": fa["id"], "config": cfg, "sync": True}).json()["id"]
        pb = self.client.post(f"/api/sessions/{sid}/profiles", json={"name": "Stream B", "file_id": fb["id"], "config": cfg, "sync": True}).json()["id"]

        expected_j = [1000.0 - (ts_list[i] - ts_list[i - 1]) * 1000.0 for i in range(1, len(ts_list))]
        jit = self.client.post(
            f"/api/profiles/{pa}/analyze",
            json={"kind": "jitter", "field": "time", "period": 1000.0, "tolerance": 25.0, "counter": "seq", "modulus": 65536},
        )
        self.assertEqual(jit.status_code, 200, jit.text)
        jm = jit.json()["metrics"]
        mean_key = next(k for k in jm if "mean jitter" in k.lower())
        self.assertAlmostEqual(float(jm[mean_key]), statistics.mean(expected_j), places=4)
        self.assertIn("Jitter", jit.json()["plots"])

        st = self.client.post(
            f"/api/profiles/{pa}/analyze",
            json={"kind": "statistics", "field": "val", "x": "time", "window": 4, "alpha": 0.3, "bins": 5, "low": 10.5, "high": 13.0},
        )
        self.assertEqual(st.status_code, 200, st.text)
        self.assertGreater(len(st.json()["metrics"]), 8)

        sk = self.client.post(
            f"/api/profiles/{pa}/analyze",
            json={"kind": "sketch", "field": "val", "k": 5, "probe": "10.5"},
        )
        self.assertEqual(sk.status_code, 200, sk.text)
        self.assertGreater(len(sk.json()["metrics"]), 3)

        # Multi-window compare
        cmp_res = self.client.post(
            f"/api/sessions/{sid}/compare",
            json={"profile_ids": [pa, pb], "x": "time", "field": "val", "period": 1000.0, "tolerance": 25.0},
        )
        self.assertEqual(cmp_res.status_code, 200, cmp_res.text)
        self.assertEqual(len(cmp_res.json()["sets"]), 2)
        self.assertEqual(len(cmp_res.json()["statistics_comparison"]), 2)
        self.assertEqual(len(cmp_res.json()["jitter_comparison"]), 2)

    def test_timeline_series_and_compare_isolate_or_filter_lanes(self) -> None:
        sid = self.client.post("/api/sessions", json={"name": "Timeline OR"}).json()["id"]
        lines = [
            "10.0 ERROR disk full",
            "11.0 WARN retry 1",
            "12.0 INFO heartbeat",
            "13.0 WARN retry 2",
            "14.0 ERROR timeout",
        ]
        f = self._upload_chunked(sid, "events.log", ("\n".join(lines) + "\n").encode())

        # Regex OR profile
        p_rx = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "name": "Regex OR", "file_id": f["id"],
            "config": {"mode": "regex", "regex": r"ERROR|WARN|INFO", "flags": ""},
            "sync": True,
        }).json()["id"]
        ser_rx = self.client.get(f"/api/profiles/{p_rx}/series?chart=timeline&x=time").json()
        self.assertEqual(
            [(r["time"], r["@lane"], r["@event"]) for r in ser_rx["rows"]],
            [(10.0, 0, "ERROR"), (11.0, 1, "WARN"), (12.0, 2, "INFO"), (13.0, 1, "WARN"), (14.0, 0, "ERROR")],
        )

        # Guided OR profile
        p_guided = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "name": "Guided OR", "file_id": f["id"],
            "config": {
                "mode": "guided", "criteria_mode": "any",
                "criteria": [{"operator": "contains", "text": "ERROR"}, {"operator": "contains", "text": "INFO"}],
            },
            "sync": True,
        }).json()["id"]
        ser_g = self.client.get(f"/api/profiles/{p_guided}/series?chart=timeline&x=time").json()
        self.assertEqual(
            [(r["time"], r["@lane"], r["@event"]) for r in ser_g["rows"]],
            [(10.0, 0, "ERROR"), (12.0, 1, "INFO"), (14.0, 0, "ERROR")],
        )

        # Sampling preserves rare lane even under tight limit
        big_lines = [f"{i}.0 INFO tick" for i in range(1, 100)] + ["100.0 ERROR rare"]
        f_big = self._upload_chunked(sid, "big.log", ("\n".join(big_lines) + "\n").encode())
        p_big = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "name": "Big OR", "file_id": f_big["id"],
            "config": {"mode": "regex", "regex": r"ERROR|INFO", "flags": ""},
            "sync": True,
        }).json()["id"]
        ser_big = self.client.get(f"/api/profiles/{p_big}/series?chart=timeline&x=time&limit=50").json()
        self.assertTrue(ser_big["sampled"])
        self.assertIn((100.0, 0, "ERROR"), [(r["time"], r["@lane"], r["@event"]) for r in ser_big["rows"]])

        # Compare endpoint with timeline=true returns @lane/@event per profile
        cmp_res = self.client.post(f"/api/sessions/{sid}/compare", json={
            "profile_ids": [p_rx, p_guided], "timeline": True, "x": "time",
        }).json()
        self.assertEqual(len(cmp_res["sets"]), 2)
        self.assertTrue(all("@lane" in r and "@event" in r for s in cmp_res["sets"] for r in s["rows"]))

    def test_someip_layouts_import_csv_wireshark_arxml_and_pcap_extract(self) -> None:
        sid = self.client.post("/api/sessions", json={"name": "SOME/IP Layouts"}).json()["id"]

        # Build a synthetic PCAP with two SOME/IP notifications from a lab sensor.
        payload1 = struct.pack(">HHIffB", 20, 42, 0xA4B5C6D7, 23.5, -1.25, 1)
        payload2 = struct.pack(">HH", 10, 99)
        msg1 = struct.pack("!HHIHHBBBB", 0x4B2D, 0x8C37, 8 + len(payload1), 0, 1, 1, 4, 2, 0) + payload1
        msg2 = struct.pack("!HHIHHBBBB", 0x4B2D, 0x8C38, 8 + len(payload2), 0, 2, 1, 4, 2, 0) + payload2
        udp = struct.pack("!HHHH", 31000, 31001, 8 + len(msg1) + len(msg2), 0) + msg1 + msg2
        ip = struct.pack("!BBHHHBBHII", 0x45, 0, len(udp) + 20, 0, 0, 64, 17, 0, 0xC000020A, 0xE9FC0007) + udp
        capture = struct.pack("<IHHIIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, 101)
        capture += struct.pack("<IIII", 1700000000, 500000, len(ip), len(ip)) + ip
        pcap_file = self._upload_chunked(sid, "lab_sensor.pcap", capture)

        # Observed SOME/IP messages scan
        obs = self.client.get(f"/api/files/{pcap_file['id']}/someip-messages").json()["messages"]
        self.assertEqual([(m["service_id"], m["method_id"], m["interface_version"]) for m in obs],
                         [(0x4B2D, 0x8C37, 4), (0x4B2D, 0x8C38, 4)])

        # Plan C: CSV offset table (both 3-column and 4-column with hex)
        csv_body = (
            b"Field,Data type,Offset (decimal),Offset (hex)\n"
            b" channel,UINT16,0,0x000)\n"
            b" sequence,UINT16,2,0x002)\n"
            b" temperature,FLOAT32,8,0x008)\n"
            b" delta,f32,12,0x00C)\n"
            b" state,u8,16,0x010)\n"
        )
        r_csv = self.client.post(
            f"/api/sessions/{sid}/someip-layouts/import?kind=csv",
            files=[("files", ("lab_sensor_0x4B2D_0x8C37.csv", csv_body, "text/csv"))],
            data={"paths": ["lab_sensor_0x4B2D_0x8C37.csv"]},
        )
        self.assertEqual(r_csv.status_code, 200, r_csv.text)
        csv_layout = r_csv.json()["layouts"][0]
        self.assertEqual((csv_layout["service_id"], csv_layout["method_id"], csv_layout["field_count"]),
                         (0x4B2D, 0x8C37, 5))

        # Invalid CSV produces actionable 400
        bad_csv = self.client.post(
            f"/api/sessions/{sid}/someip-layouts/import?kind=csv",
            files=[("files", ("bad.csv", b"a,b,c\n1,2,3\n", "text/csv"))],
        )
        self.assertEqual(bad_csv.status_code, 400)

        # Plan B: Wireshark SOMEIP_* folder upload (multi-batch staged upload)
        ws_files = [
            ("ws_db/SOMEIP_service_identifiers", b'"4B2D","LabSensor"\n'),
            ("ws_db/SOMEIP_method_event_identifiers", b'"4B2D","8C37","readingUpdated"\n'),
            ("ws_db/SOMEIP_parameter_base_types",
             b'"00000000","UINT8","uint8","TRUE","8","8"\n'
             b'"00000001","UINT16","uint16","TRUE","16","16"\n'
             b'"00000002","UINT32","uint32","TRUE","32","32"\n'
             b'"00000004","FLOAT32","float32","TRUE","32","32"\n'),
            ("ws_db/SOMEIP_parameter_enums",
             b'"00000001","SensorState","1","0","2","0","Idle"\n'
             b'"00000001","SensorState","1","0","2","1","Active"\n'),
            ("ws_db/SOMEIP_parameter_list",
             b'"4B2D","8C37","4","2","FALSE","6","0","channel","1","00000001","f0"\n'
             b'"4B2D","8C37","4","2","FALSE","6","1","sequence","1","00000001","f1"\n'
             b'"4B2D","8C37","4","2","FALSE","6","2","sensorId","1","00000002","f2"\n'
             b'"4B2D","8C37","4","2","FALSE","6","3","temperature","1","00000004","f3"\n'
             b'"4B2D","8C37","4","2","FALSE","6","4","delta","1","00000004","f4"\n'
             b'"4B2D","8C37","4","2","FALSE","6","5","state","7","00000001","f5"\n'),
        ]
        b1 = self.client.post(
            f"/api/sessions/{sid}/someip-layouts/import?kind=wireshark&final=false",
            files=[("files", (Path(p).name, data, "application/octet-stream")) for p, data in ws_files[:2]],
            data={"paths": [p for p, _ in ws_files[:2]]},
        )
        self.assertEqual(b1.status_code, 200, b1.text)
        bid = b1.json()["batch_id"]
        b2 = self.client.post(
            f"/api/sessions/{sid}/someip-layouts/import?kind=wireshark&batch_id={bid}&final=true",
            files=[("files", (Path(p).name, data, "application/octet-stream")) for p, data in ws_files[2:]],
            data={"paths": [p for p, _ in ws_files[2:]]},
        )
        self.assertEqual(b2.status_code, 200, b2.text)
        ws_layout = b2.json()["layouts"][0]
        detail = self.client.get(f"/api/sessions/{sid}/someip-layouts/{ws_layout['id']}").json()
        self.assertEqual(len(detail["fields"]), 6)

        # Guided conditions select packets independently of the payload layout.
        guided = {
            "mode": "guided",
            "criteria": [{"operator": "contains", "text": "SOME/IP"}],
            "field_rules": [
                {"field_name": key, "source_label": key, "value_type": "hex",
                 "condition": {"mode": "require", "operator": "eq", "value": value}}
                for key, value in [("service_id", "0x4b2d"), ("method_id", "0x8c37")]
            ],
        }
        selected_binary = [
            {k: f[k] for k in ("field_name", "offset", "type", "endian") if k in f}
            | ({"values": f["values"]} if "values" in f else {})
            | {"scale": 1}
            for f in detail["fields"]
            if f["field_name"] in ("sequence", "temperature", "delta", "state")
        ]
        prof = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "name": "LabSensor",
            "file_id": pcap_file["id"],
            "config": {**guided, "binary": selected_binary},
            "sync": True,
        })
        self.assertEqual(prof.status_code, 200, prof.text)
        recs = self.client.get(f"/api/profiles/{prof.json()['id']}/records").json()["records"]
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["sequence"], 42)
        self.assertAlmostEqual(recs[0]["temperature"], 23.5)
        self.assertAlmostEqual(recs[0]["delta"], -1.25)
        self.assertEqual(recs[0]["state"], 1)
        self.assertEqual(recs[0]["state_label"], "Active")

        # Plan A: ARXML folder upload combining separate wire, interface, mapping, and type files
        arxml_files = [
            ("sample_arxml/app/Wire.arxml", b'''<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>
              <AR-PACKAGE><SHORT-NAME>Common</SHORT-NAME><ELEMENTS>
                <DATA-TRANSFORMATION-SET><SHORT-NAME>Wire</SHORT-NAME><TRANSFORMATION-TECHNOLOGYS>
                  <TRANSFORMATION-TECHNOLOGY><SHORT-NAME>Big</SHORT-NAME>
                    <BUFFER-PROPERTIES><HEADER-LENGTH>64</HEADER-LENGTH></BUFFER-PROPERTIES>
                    <PROTOCOL>SOMEIP</PROTOCOL><TRANSFORMATION-DESCRIPTIONS><SOMEIP-TRANSFORMATION-DESCRIPTION>
                      <ALIGNMENT>8</ALIGNMENT><BYTE-ORDER>MOST-SIGNIFICANT-BYTE-FIRST</BYTE-ORDER>
                      <INTERFACE-VERSION>3</INTERFACE-VERSION>
                    </SOMEIP-TRANSFORMATION-DESCRIPTION></TRANSFORMATION-DESCRIPTIONS>
                  </TRANSFORMATION-TECHNOLOGY>
                </TRANSFORMATION-TECHNOLOGYS></DATA-TRANSFORMATION-SET>
              </ELEMENTS></AR-PACKAGE>
            </AR-PACKAGES></AUTOSAR>'''),
            ("sample_arxml/app/Signal.arxml", b'''<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>
              <AR-PACKAGE><SHORT-NAME>V3</SHORT-NAME><ELEMENTS>
                <I-SIGNAL><SHORT-NAME>sig</SHORT-NAME>
                  <ADMIN-DATA><SDGS><SDG GID="SYMPHONY_SOMEIPFEATURE_DATA">
                    <SDG GID="Service"><SD GID="ServiceIdentifier">19245</SD><SD GID="Name">LabSensor</SD></SDG>
                    <SDG GID="SomeipFeature"><SD GID="Type">Event</SD><SD GID="Id">35895</SD><SD GID="Name">readingUpdated</SD></SDG>
                  </SDG></SDGS></ADMIN-DATA>
                  <LENGTH>96</LENGTH>
                  <TRANSFORMATION-I-SIGNAL-PROPSS><SOMEIP-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL>
                    <TRANSFORMER-REF>/Common/Wire/Big</TRANSFORMER-REF>
                    <INTERFACE-VERSION>3</INTERFACE-VERSION><MESSAGE-TYPE>NOTIFICATION</MESSAGE-TYPE>
                  </SOMEIP-TRANSFORMATION-I-SIGNAL-PROPS-CONDITIONAL></TRANSFORMATION-I-SIGNAL-PROPSS>
                </I-SIGNAL>
                <VARIABLE-DATA-PROTOTYPE><SHORT-NAME>data</SHORT-NAME>
                  <ADMIN-DATA><SDGS><SDG GID="SYMPHONY_SOMEIPFEATURE_DATA">
                    <SDG GID="Service"><SD GID="ServiceIdentifier">19245</SD><SD GID="Name">LabSensor</SD></SDG>
                    <SDG GID="SomeipFeature"><SD GID="Type">Event</SD><SD GID="Id">35895</SD><SD GID="Name">readingUpdated</SD></SDG>
                  </SDG></SDGS></ADMIN-DATA>
                  <TYPE-TREF>/V3/AppRec</TYPE-TREF>
                </VARIABLE-DATA-PROTOTYPE>
                <DATA-TYPE-MAPPING-SET><SHORT-NAME>Maps</SHORT-NAME><DATA-TYPE-MAPS><DATA-TYPE-MAP>
                  <APPLICATION-DATA-TYPE-REF>/V3/AppRec</APPLICATION-DATA-TYPE-REF>
                  <IMPLEMENTATION-DATA-TYPE-REF>/V3/ImplRec</IMPLEMENTATION-DATA-TYPE-REF>
                </DATA-TYPE-MAP></DATA-TYPE-MAPS></DATA-TYPE-MAPPING-SET>
                <IMPLEMENTATION-DATA-TYPE><SHORT-NAME>ImplRec</SHORT-NAME><CATEGORY>STRUCTURE</CATEGORY>
                  <SUB-ELEMENTS><IMPLEMENTATION-DATA-TYPE-ELEMENT><SHORT-NAME>sampleId</SHORT-NAME><CATEGORY>VALUE</CATEGORY>
                    <SW-DATA-DEF-PROPS><BASE-TYPE-REF>/AUTOSAR_Platform/BaseTypes/uint32</BASE-TYPE-REF></SW-DATA-DEF-PROPS>
                  </IMPLEMENTATION-DATA-TYPE-ELEMENT></SUB-ELEMENTS>
                </IMPLEMENTATION-DATA-TYPE>
              </ELEMENTS></AR-PACKAGE>
            </AR-PACKAGES></AUTOSAR>'''),
        ]
        r_arxml = self.client.post(
            f"/api/sessions/{sid}/someip-layouts/import?kind=arxml",
            files=[("files", (Path(p).name, data, "application/xml")) for p, data in arxml_files],
            data={"paths": [p for p, _ in arxml_files]},
        )
        self.assertEqual(r_arxml.status_code, 200, r_arxml.text)
        arxml_layout = r_arxml.json()["layouts"][0]
        self.assertEqual((arxml_layout["service_id"], arxml_layout["method_id"], arxml_layout["interface_version"], arxml_layout["field_count"]),
                         (0x4B2D, 0x8C37, 3, 1))

        # A v3 layout on v4 packets is an identity mismatch: the layout
        # filter rejects every packet, while the same manual rule without a
        # filter still decodes the payload.
        url = f"/api/sessions/{sid}/profiles"
        field, = self.client.get(f"/api/sessions/{sid}/someip-layouts/{arxml_layout['id']}").json()["fields"]
        rule = {key: field[key] for key in ("field_name", "type", "endian", "offset")} | {"scale": 1}
        legacy = {key: arxml_layout[key] for key in ("service_id", "method_id", "interface_version", "message_type")}
        body = {"file_id": pcap_file["id"], "config": {**guided, "binary": [rule], "someip": legacy}}
        preview = self.client.post(url + '/preview', json=body).json()
        self.assertEqual(preview['rows'], [])
        manual = {"field_name": "sampleId", "type": "u32", "endian": "big", "offset": 0, "scale": 1}
        manual_body = {"file_id": pcap_file["id"], "config": {**guided, "binary": [manual]}}
        first = self.client.post(url, json={**manual_body, "sync": True}).json()
        self.assertEqual(first['profile']['match_count'], 1)
        self.assertEqual(self.client.post(url, json={**manual_body, "sync": True}).json()['id'], first['id'])
        # The same rule with the v3 identity filter is a different profile.
        filtered = self.client.post(url, json={**body, "sync": True}).json()
        self.assertNotEqual(filtered['id'], first['id'])
        self.assertEqual(filtered['profile']['match_count'], 0)

        # Simulate a profile stored before layout filters were applied.
        with db.connect() as con:
            con.execute('UPDATE profiles SET config_json=? WHERE id=?', (json.dumps(body['config']), first['id']))
        fresh = self.client.post(url, json={**body, "sync": True}).json()
        self.assertNotEqual(fresh['id'], first['id'])
        self.assertEqual(fresh['profile']['match_count'], 0)
        self.assertEqual(self.client.post(url, json={**body, "sync": True}).json()['id'], fresh['id'])

        # Layout-driven extraction: the layout alone supplies the identity
        # filter and the payload fields; no manual binary rules or conditions.
        layout_only = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "name": "LayoutOnly",
            "file_id": pcap_file["id"],
            "config": {"mode": "guided", "criteria": [], "field_rules": [],
                       "someip": {"layout_id": ws_layout["id"]}},
            "sync": True,
        })
        self.assertEqual(layout_only.status_code, 200, layout_only.text)
        layout_profile = layout_only.json()["profile"]
        self.assertEqual(layout_profile["match_count"], 1)
        self.assertEqual(layout_profile["config"]["someip"]["service_id"], 0x4B2D)
        self.assertEqual(layout_profile["config"]["someip"]["method_id"], 0x8C37)
        self.assertEqual(layout_profile["config"]["someip"]["interface_version"], 4)
        self.assertEqual(layout_profile["config"]["someip"]["message_type"], 2)
        self.assertTrue(layout_profile["config"]["someip"]["applied"])
        self.assertEqual(len(layout_profile["config"]["binary"]), 6)
        recs = self.client.get(f"/api/profiles/{layout_only.json()['id']}/records").json()["records"]
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["channel"], 20)
        self.assertEqual(recs[0]["sequence"], 42)
        self.assertAlmostEqual(recs[0]["temperature"], 23.5)
        self.assertAlmostEqual(recs[0]["delta"], -1.25)
        self.assertEqual(recs[0]["state"], 1)
        self.assertEqual(recs[0]["state_label"], "Active")
        # Repeating the same layout-only request reuses the profile.
        again = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "file_id": pcap_file["id"],
            "config": {"mode": "guided", "criteria": [], "field_rules": [],
                       "someip": {"layout_id": ws_layout["id"]}},
            "sync": True,
        }).json()
        self.assertEqual(again["id"], layout_only.json()["id"])
        # An unknown layout id is rejected instead of silently extracting everything.
        bad_layout = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "file_id": pcap_file["id"],
            "config": {"mode": "guided", "criteria": [], "field_rules": [],
                       "someip": {"layout_id": "0" * 64}},
            "sync": True,
        })
        self.assertEqual(bad_layout.status_code, 400)

        # Session lists imported sources (csv + wireshark + arxml) and delete cleans by kind
        sess = self.client.get(f"/api/sessions/{sid}").json()
        self.assertEqual(len(sess["someip_sources"]), 3)
        deleted = self.client.delete(f"/api/sessions/{sid}/someip-layouts?kind=csv").json()
        self.assertEqual(deleted["deleted"], 1)
        remaining = self.client.get(f"/api/sessions/{sid}/someip-layouts?service_id=0x4B2D&method_id=0x8C37").json()["layouts"]
        self.assertEqual({r["kind"] for r in remaining}, {"wireshark", "arxml"})

    def test_config_snapshots_are_global_and_portable_across_sessions(self) -> None:
        source = self.client.post("/api/sessions", json={"name": "Source"}).json()["id"]
        source_file = self._upload_chunked(source, "a.log", b"speed=3\n")
        pattern = {
            "name": "Speed", "category": "custom", "regex": r"speed=(?P<speed>\d+)", "flags": "",
            "config": {"mode": "regex", "unit": "ms"},
        }
        self.client.post(f"/api/sessions/{source}/patterns", json=pattern)
        layout = {
            "mode": "split-h", "splitRatio": 0.5, "rowRatio": 0.5,
            "windows": [{
                "id": "w1", "title": "Speed", "fileId": source_file["id"], "profileId": "stale-profile",
                "mode": "regex", "criteriaMode": "all", "caseSensitive": False, "criteria": [],
                "fieldRules": [], "binaryRules": [], "regex": pattern["regex"], "flags": "",
                "timestampField": "", "unit": "ms", "view": "table", "chartType": "line",
                "xField": "time", "yFields": ["speed"], "sortField": "", "sortDir": "asc",
                "search": "", "span": 1, "rowSpan": 1,
            }],
        }
        saved = self.client.post("/api/config-snapshots", json={
            "name": "Speed layout", "source_session_id": source, "layout": layout, "patterns": [pattern],
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        snap = saved.json()
        self.assertEqual(snap["name"], "Speed layout")
        self.assertEqual(snap["source_session_id"], source)
        self.assertEqual(snap["config"]["layout"], layout)
        self.assertEqual(snap["config"]["patterns"], [pattern])

        # The library is global: visible without any session context.
        listed = self.client.get("/api/config-snapshots").json()
        self.assertEqual([item["id"] for item in listed], [snap["id"]])
        self.assertEqual(listed[0]["pattern_count"], 1)
        self.assertEqual(listed[0]["has_layout"], 1)

        # Deleting the source session must not delete the saved configuration.
        self.assertEqual(self.client.delete(f"/api/sessions/{source}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/config-snapshots/{snap['id']}").status_code, 200)

        # Loading into a different session with different files remaps the
        # window's file/profile references, like importing a downloaded file.
        target = self.client.post("/api/sessions", json={"name": "Target"}).json()["id"]
        target_file = self._upload_chunked(target, "b.log", b"speed=9\n")
        loaded = self.client.post(f"/api/sessions/{target}/config-snapshots/{snap['id']}/load")
        self.assertEqual(loaded.status_code, 200, loaded.text)
        window = loaded.json()["layout"]["windows"][0]
        self.assertEqual(window["fileId"], "")
        self.assertEqual(window["profileId"], "")
        self.assertEqual(window["regex"], pattern["regex"])
        saved_pattern = next(p for p in loaded.json()["patterns"] if p["session_id"] == target)
        self.assertEqual(saved_pattern["name"], "Speed")

        # Rename, then delete; unknown ids are 404.
        renamed = self.client.patch(f"/api/config-snapshots/{snap['id']}", json={"name": "Renamed"})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json()["name"], "Renamed")
        self.assertEqual(self.client.patch(f"/api/config-snapshots/{snap['id']}", json={"name": "  "}).status_code, 400)
        self.assertEqual(self.client.delete(f"/api/config-snapshots/{snap['id']}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/config-snapshots/{snap['id']}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/config-snapshots/{snap['id']}").status_code, 404)
        self.assertEqual(self.client.post(f"/api/sessions/{target}/config-snapshots/{snap['id']}/load").status_code, 404)
        self.assertEqual(self.client.get("/api/config-snapshots").json(), [])

    def test_config_snapshot_requires_content_and_defaults_name(self) -> None:
        empty = self.client.post("/api/config-snapshots", json={})
        self.assertEqual(empty.status_code, 400)
        saved = self.client.post("/api/config-snapshots", json={"layout": {"mode": "single", "windows": []}})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["name"], "Workspace configuration")
        self.assertIsNone(saved.json()["source_session_id"])
        self.assertEqual(saved.json()["config"]["patterns"], [])

    def test_view_only_share_token_cannot_mutate_but_can_read(self) -> None:
        sid = self.client.post("/api/sessions", json={"name": "Shared"}).json()["id"]
        file = self._upload_chunked(sid, "speed.log", b"1 speed=3\n2 speed=7\n")
        profile = self.client.post(f"/api/sessions/{sid}/profiles", json={
            "file_id": file["id"], "sync": True,
            "config": {"mode": "regex", "regex": r"speed=(?P<speed>\d+)"},
        }).json()
        pid = profile["id"]

        view = self.client.post(f"/api/sessions/{sid}/shares", json={"permission": "view"}).json()
        collab = self.client.post(f"/api/sessions/{sid}/shares", json={"permission": "collaborate"}).json()
        view_h = {"X-Share-Token": view["token"]}
        collab_h = {"X-Share-Token": collab["token"]}

        # Reads are allowed for view-only tokens.
        self.assertEqual(self.client.get(f"/api/sessions/{sid}", headers=view_h).status_code, 200)
        self.assertEqual(self.client.get(f"/api/profiles/{pid}/records", headers=view_h).status_code, 200)
        self.assertEqual(self.client.get(f"/api/profiles/{pid}/series?chart=line&ys=speed", headers=view_h).status_code, 200)
        self.assertEqual(self.client.get(f"/api/profiles/{pid}/export?format=json", headers=view_h).status_code, 200)
        self.assertEqual(self.client.post(f"/api/profiles/{pid}/analyze", json={"kind": "statistics", "field": "speed"}, headers=view_h).status_code, 200)

        # Every mutation is rejected server-side, even though the frontend
        # would hide the controls.
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/profiles", json={
            "file_id": file["id"], "sync": True,
            "config": {"mode": "regex", "regex": r"speed=(?P<speed>\d+)"},
        }, headers=view_h).status_code, 403)
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/uploads/start", json={
            "name": "x.log", "size_bytes": 1}, headers=view_h).status_code, 403)
        self.assertEqual(self.client.patch(f"/api/sessions/{sid}", json={"name": "Hacked"}, headers=view_h).status_code, 403)
        self.assertEqual(self.client.delete(f"/api/files/{file['id']}", headers=view_h).status_code, 403)
        self.assertEqual(self.client.delete(f"/api/profiles/{pid}", headers=view_h).status_code, 403)
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/patterns", json={
            "name": "P", "config": {}, "regex": "", "flags": ""}, headers=view_h).status_code, 403)
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/bookmarks", json={
            "note": "n"}, headers=view_h).status_code, 403)
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/shares", json={
            "permission": "collaborate"}, headers=view_h).status_code, 403)
        self.assertEqual(self.client.post("/api/config-snapshots", json={
            "layout": {"mode": "single", "windows": []}}, headers=view_h).status_code, 403)
        self.assertEqual(self.client.post(f"/api/sessions/{sid}/config-snapshots/{'0' * 36}/load", headers=view_h).status_code, 403)

        # The session is untouched by the rejected mutations.
        self.assertEqual(self.client.get(f"/api/sessions/{sid}").json()["name"], "Shared")
        self.assertEqual(self.client.get(f"/api/files/{file['id']}").status_code, 200)

        # A collaborate token may mutate its own session.
        self.assertEqual(self.client.patch(f"/api/sessions/{sid}", json={"name": "Renamed"}, headers=collab_h).status_code, 200)
        self.assertEqual(self.client.get(f"/api/sessions/{sid}").json()["name"], "Renamed")

        # A token never grants access to another session, reads included.
        other = self.client.post("/api/sessions", json={"name": "Other"}).json()["id"]
        self.assertEqual(self.client.patch(f"/api/sessions/{other}", json={"name": "Nope"}, headers=collab_h).status_code, 403)
        self.assertEqual(self.client.get(f"/api/sessions/{other}", headers=collab_h).status_code, 403)
        self.assertEqual(self.client.get("/api/sessions", headers=collab_h).status_code, 403)

        # Unknown or revoked tokens are rejected outright.
        self.assertEqual(self.client.get(f"/api/sessions/{sid}", headers={"X-Share-Token": "bogus"}).status_code, 401)
        self.client.delete(f"/api/shares/{view['id']}")
        self.assertEqual(self.client.get(f"/api/sessions/{sid}", headers=view_h).status_code, 401)


if __name__ == "__main__":
    unittest.main()

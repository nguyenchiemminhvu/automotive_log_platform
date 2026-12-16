import sys
import tempfile
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException, BackgroundTasks
from app import db, main
from app.main import UploadStart


class SessionDeleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.old_db_path = db.DB_PATH
        self.old_data_dir = main.DATA_DIR
        db.DB_PATH = root / "platform.sqlite3"
        main.DATA_DIR = root / "data"
        main.DATA_DIR.mkdir(parents=True)
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.old_db_path
        main.DATA_DIR = self.old_data_dir
        self.tmp.cleanup()

    def test_delete_session_removes_database_rows_and_upload_directory(self):
        sid = str(uuid.uuid4())
        file_id = str(uuid.uuid4())
        session_dir = main.DATA_DIR / sid
        session_dir.mkdir()
        upload_path = session_dir / "trace.log.upload"
        upload_path.write_text("sample log\n", encoding="utf-8")

        with db.connect() as con:
            con.execute(
                "INSERT INTO sessions(id,name,description,created_at,updated_at,last_activity) VALUES(?,?,?,?,?,?)",
                (sid, "Test session", "", "t", "t", "t"),
            )
            con.execute(
                "INSERT INTO files(id,session_id,name,path,format,size_bytes,uploaded_at,status) VALUES(?,?,?,?,?,?,?,?)",
                (file_id, sid, "trace.log", str(upload_path), "TEXT", 11, "t", "ready"),
            )
            con.execute(
                "INSERT INTO records(file_id,line_no,text) VALUES(?,?,?)",
                (file_id, 1, "sample log"),
            )

        result = main.delete_session(sid)

        self.assertTrue(result["deleted"])
        self.assertEqual(result["files_deleted"], 1)
        self.assertEqual(result["storage_cleanup"], "completed")
        self.assertFalse(session_dir.exists())
        with db.connect() as con:
            self.assertIsNone(con.execute("SELECT id FROM sessions WHERE id=?", (sid,)).fetchone())
            self.assertIsNone(con.execute("SELECT id FROM files WHERE id=?", (file_id,)).fetchone())
            self.assertEqual(con.execute("SELECT count(*) FROM records").fetchone()[0], 0)


    def test_upload_auto_format_detects_uploaded_dlt_magic(self):
        session = main.create_session(main.SessionIn(name="DLT upload test"))
        sid = session["id"]
        start = main.start_upload(
            sid,
            UploadStart(name="gnss_positioning.dlt", size_bytes=833, format=None),
        )
        temp_path = main.DATA_DIR / sid / (start["upload_id"] + ".upload")
        fixture = Path(__file__).parent / "fixtures" / "gnss_positioning.dlt"
        temp_path.write_bytes(fixture.read_bytes())

        result = main.complete_upload(start["upload_id"], BackgroundTasks(), None)

        self.assertEqual(result["format"], "DLT")
        self.assertEqual(result["status"], "queued")
        with db.connect() as con:
            row = con.execute("SELECT format,status FROM files WHERE id=?", (start["upload_id"],)).fetchone()
        self.assertEqual(row["format"], "DLT")
        self.assertEqual(row["status"], "queued")

    def test_session_can_be_renamed_through_patch(self):
        session = main.create_session(main.SessionIn(name="Before rename"))
        updated = main.patch_session(session["id"], main.SessionPatch(name="  GNSS drive  "))
        self.assertEqual(updated["name"], "GNSS drive")

    def test_session_name_cannot_be_empty(self):
        session = main.create_session(main.SessionIn(name="Before rename"))
        with self.assertRaises(HTTPException) as ctx:
            main.patch_session(session["id"], main.SessionPatch(name="   "))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_init_db_migrates_legacy_patterns_table(self):
        import sqlite3
        legacy_path = Path(self.tmp.name) / "legacy.sqlite3"
        con = sqlite3.connect(legacy_path)
        con.execute("CREATE TABLE patterns(id TEXT PRIMARY KEY, session_id TEXT, name TEXT NOT NULL, regex TEXT NOT NULL, flags TEXT DEFAULT '', created_at TEXT NOT NULL)")
        con.commit()
        con.close()
        current_path = db.DB_PATH
        try:
            db.DB_PATH = legacy_path
            db.init_db()
            with db.connect() as con:
                columns = {row[1] for row in con.execute("PRAGMA table_info(patterns)")}
            self.assertIn("config_json", columns)
        finally:
            db.DB_PATH = current_path

    def test_guided_pattern_configuration_is_saved_for_reuse(self):
        session = main.create_session(main.SessionIn(name="Pattern persistence"))
        config = {
            "mode": "simple",
            "matchType": "extract_fields",
            "fieldRules": [{"id": "one", "label": "LAT", "valueType": "number"}],
        }
        main.save_pattern(
            session["id"],
            main.PatternIn(name="GNSS latitude", regex=r"(?P<lat>[-+]?\d+)", flags="i", config=config),
        )
        restored = main.get_session(session["id"])["patterns"]
        self.assertEqual(len(restored), 1)
        import json
        self.assertEqual(json.loads(restored[0]["config_json"]), config)

    def test_structured_guided_pattern_is_compiled_and_saved(self):
        session = main.create_session(main.SessionIn(name="Guided builder persistence"))
        config = {
            "mode": "guided",
            "include_dlt_timestamp": True,
            "criteria_mode": "all",
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "whole_word"},
            ],
            "field_rules": [
                {"source_label": "LAT", "field_name": "latitude", "value_type": "number"},
            ],
        }
        saved = main.save_pattern(
            session["id"], main.PatternIn(name="GNSS + FIX", config=config)
        )
        self.assertTrue(saved["id"])
        import json, re
        restored = main.get_session(session["id"])["patterns"][0]
        self.assertEqual(json.loads(restored["config_json"]), config)
        rx = re.compile(restored["regex"], re.I)
        match = rx.search("2026-12-17T04:01:15.000000Z [GNSS] FIX LAT=16.0544")
        self.assertIsNotNone(match)
        self.assertEqual(match.group("timestamp"), "2026-12-17T04:01:15.000000Z")
        self.assertAlmostEqual(float(match.group("latitude")), 16.0544)
        self.assertIsNone(rx.search("2026-12-17T04:01:15.000000Z [GNSS] SEARCHING LAT=16.0544"))

    def test_dlt_gnss_profile_returns_points_for_map(self):
        import re
        from app.processing import index_file, extract_profile
        session = main.create_session(main.SessionIn(name="DLT map integration"))
        sid = session["id"]
        file_id = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())
        fixture = Path(__file__).parent / "fixtures" / "gnss_positioning.dlt"
        session_dir = main.DATA_DIR / sid
        session_dir.mkdir(parents=True, exist_ok=True)
        stored = session_dir / "gnss_positioning.dlt"
        stored.write_bytes(fixture.read_bytes())
        with db.connect() as con:
            con.execute(
                "INSERT INTO files(id,session_id,name,path,format,size_bytes,uploaded_at,status) VALUES(?,?,?,?,?,?,?,?)",
                (file_id, sid, "gnss_positioning.dlt", str(stored), "DLT", stored.stat().st_size, "t", "queued"),
            )
        index_file(file_id)
        body = main.ProfileIn(
            name="GNSS coordinates",
            regex=r"(?P<timestamp>\d{4}-\d{2}-\d{2}T[\d:.]+Z).*?\[GNSS\].*?LAT=(?P<lat>[-+]?\d+(?:\.\d+)?).*?LON=(?P<lon>[-+]?\d+(?:\.\d+)?)",
            flags="i",
            timestamp_field="timestamp",
        )
        created = main.create_profile(sid, body, BackgroundTasks())
        extract_profile(created["id"])
        result = main.profile_geo(created["id"], "lat", "lon", "", "timestamp", 5000)
        self.assertEqual(result["total"], 5)
        self.assertEqual(result["returned"], 5)
        self.assertAlmostEqual(result["points"][0]["lat"], 16.0544)
        self.assertAlmostEqual(result["points"][0]["lon"], 108.2022)
        self.assertEqual(result["points"][0]["line_no"], 1)

    def test_geo_endpoint_returns_valid_coordinates_ordered_by_timestamp(self):
        session = main.create_session(main.SessionIn(name="GNSS map test"))
        sid = session["id"]
        file_id = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())
        with db.connect() as con:
            con.execute(
                "INSERT INTO files(id,session_id,name,path,format,size_bytes,uploaded_at,status) VALUES(?,?,?,?,?,?,?,?)",
                (file_id, sid, "gnss.log", str(main.DATA_DIR / "gnss.log"), "TEXT", 1, "t", "ready"),
            )
            con.execute(
                "INSERT INTO profiles(id,session_id,name,regex,flags,file_ids_json,timestamp_field,fields_json,status,match_count,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (profile_id, sid, "GNSS", ".*", "i", "[]", "timestamp", '["lat","lon","altitude","timestamp"]', "ready", 3, "t"),
            )
            rows = [
                {"lat": 16.002, "lon": 108.002, "altitude": 13.0, "timestamp": "2026-12-17T00:00:02Z"},
                {"lat": 16.001, "lon": 108.001, "altitude": 12.0, "timestamp": "2026-12-17T00:00:01Z"},
                {"lat": 95.0, "lon": 108.003, "altitude": 14.0, "timestamp": "2026-12-17T00:00:03Z"},
            ]
            for line_no, values in enumerate(rows, 1):
                record = con.execute(
                    "INSERT INTO records(file_id,line_no,text,timestamp) VALUES(?,?,?,?)",
                    (file_id, line_no, "GNSS point", values["timestamp"]),
                )
                con.execute(
                    "INSERT INTO extracted(profile_id,record_id,file_id,line_no,data_json,event) VALUES(?,?,?,?,?,0)",
                    (profile_id, record.lastrowid, file_id, line_no, __import__("json").dumps(values)),
                )

        result = main.profile_geo(profile_id, "lat", "lon", "altitude", "timestamp", 5000)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["returned"], 2)
        self.assertEqual(result["points"][0]["line_no"], 2)
        self.assertEqual(result["points"][1]["line_no"], 1)
        self.assertAlmostEqual(result["points"][0]["lat"], 16.001)

    def test_delete_missing_session_returns_404(self):
        with self.assertRaises(HTTPException) as ctx:
            main.delete_session(str(uuid.uuid4()))
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()

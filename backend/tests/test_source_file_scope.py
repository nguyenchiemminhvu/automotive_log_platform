import sys
import json
import tempfile
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import BackgroundTasks, HTTPException
from app import db, main
from app.processing import extract_profile
from app.parsers import iter_dlt


class SourceFileScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.old_db_path = db.DB_PATH
        self.old_data_dir = main.DATA_DIR
        db.DB_PATH = root / "platform.sqlite3"
        main.DATA_DIR = root / "data"
        main.DATA_DIR.mkdir(parents=True)
        db.init_db()
        self.session = main.create_session(main.SessionIn(name="Multi log session"))
        self.sid = self.session["id"]

    def tearDown(self):
        db.DB_PATH = self.old_db_path
        main.DATA_DIR = self.old_data_dir
        self.tmp.cleanup()

    def add_ready_file(self, session_id, name, lines):
        file_id = str(uuid.uuid4())
        path = main.DATA_DIR / session_id / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
        with db.connect() as con:
            con.execute(
                "INSERT INTO files(id,session_id,name,path,format,size_bytes,uploaded_at,status,indexed_records) VALUES(?,?,?,?,?,?,?,?,?)",
                (file_id, session_id, name, str(path), "TEXT", path.stat().st_size, "t", "ready", len(lines)),
            )
            for line_no, line in enumerate(lines, 1):
                con.execute(
                    "INSERT INTO records(file_id,line_no,text) VALUES(?,?,?)",
                    (file_id, line_no, line),
                )
        return file_id

    def test_preview_and_profile_are_scoped_to_selected_file(self):
        first = self.add_ready_file(self.sid, "front-left.log", ["LAT=10.1", "LAT=10.2"])
        second = self.add_ready_file(self.sid, "front-right.log", ["LAT=20.1", "LAT=20.2"])
        body = main.ProfileIn(
            name="Left camera", regex=r"LAT=(?P<lat>\d+\.\d+)", file_ids=[first]
        )

        preview = main.preview(
            self.sid,
            main.PreviewIn(regex=body.regex, file_ids=[first], limit=30),
        )
        self.assertEqual(preview["match_count_preview"], 2)
        self.assertEqual({row["file_id"] for row in preview["matches"]}, {first})

        created = main.create_profile(self.sid, body, BackgroundTasks())
        extract_profile(created["id"])
        profile = main.get_profile(created["id"])
        self.assertEqual(profile["file_ids"], [first])
        rows = main.profile_records(created["id"], limit=20)
        self.assertEqual(rows["total"], 2)
        self.assertEqual({row["file_id"] for row in rows["records"]}, {first})
        self.assertNotIn(second, {row["file_id"] for row in rows["records"]})
        self.assertEqual({row["text"] for row in rows["records"]}, {"LAT=10.1", "LAT=10.2"})
        descending = main.profile_records(created["id"], limit=20, sort_field="lat", direction="desc")
        self.assertEqual([row["text"] for row in descending["records"]], ["LAT=10.2", "LAT=10.1"])

    def test_structured_guided_criteria_and_fields_work_in_preview_and_profile(self):
        file_id = self.add_ready_file(
            self.sid,
            "gnss.log",
            [
                "[GNSS] FIX LAT: <16.0544> LON=[108.2022]",
                "[GNSS] SEARCHING LAT: <16.0550> LON=[108.2030]",
                "[OTHER] FIX LAT: <16.0560> LON=[108.2040]",
            ],
        )
        matcher_config = {
            "mode": "guided",
            "criteria_mode": "all",
            "case_sensitive": False,
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "whole_word"},
            ],
            "field_rules": [
                {"source_label": "LAT", "field_name": "latitude", "value_type": "number"},
                {"source_label": "LON", "field_name": "longitude", "value_type": "number"},
            ],
        }
        preview = main.preview(
            self.sid,
            main.PreviewIn(file_ids=[file_id], matcher_config=matcher_config, limit=20),
        )
        self.assertEqual(preview["match_count_preview"], 1)
        self.assertEqual(preview["matches"][0]["values"], {"latitude": 16.0544, "longitude": 108.2022})

        created = main.create_profile(
            self.sid,
            main.ProfileIn(name="GNSS fixed positions", file_ids=[file_id], matcher_config=matcher_config),
            BackgroundTasks(),
        )
        extract_profile(created["id"])
        rows = main.profile_records(created["id"], limit=20)
        self.assertEqual(rows["total"], 1)
        self.assertEqual(rows["records"][0]["values"]["latitude"], 16.0544)
        self.assertEqual(rows["records"][0]["values"]["longitude"], 108.2022)

    def test_rejects_file_from_another_session(self):
        other = main.create_session(main.SessionIn(name="Other session"))
        foreign_file = self.add_ready_file(other["id"], "private.log", ["LAT=99.9"])
        with self.assertRaises(HTTPException) as ctx:
            main.preview(
                self.sid,
                main.PreviewIn(regex=r"LAT=(?P<lat>\d+\.\d+)", file_ids=[foreign_file]),
            )
        self.assertEqual(ctx.exception.status_code, 404)

    def test_rejects_file_still_indexing(self):
        file_id = str(uuid.uuid4())
        with db.connect() as con:
            con.execute(
                "INSERT INTO files(id,session_id,name,path,format,size_bytes,uploaded_at,status) VALUES(?,?,?,?,?,?,?,?)",
                (file_id, self.sid, "pending.log", "", "TEXT", 10, "t", "indexing"),
            )
        with self.assertRaises(HTTPException) as ctx:
            main.create_profile(
                self.sid,
                main.ProfileIn(name="Pending", regex=".*", file_ids=[file_id]),
                BackgroundTasks(),
            )
        self.assertEqual(ctx.exception.status_code, 409)

    def test_empty_file_selection_keeps_all_files_api_compatibility(self):
        first = self.add_ready_file(self.sid, "one.log", ["LAT=10.1"])
        second = self.add_ready_file(self.sid, "two.log", ["LAT=20.1"])
        result = main.preview(
            self.sid,
            main.PreviewIn(regex=r"LAT=(?P<lat>\d+\.\d+)", file_ids=[]),
        )
        self.assertEqual(result["match_count_preview"], 2)
        self.assertEqual({row["file_id"] for row in result["matches"]}, {first, second})


    def test_dlt_storage_timestamp_is_selectable_in_guided_preview_and_extraction(self):
        fixture = Path(__file__).parent / "fixtures" / "gnss_positioning.dlt"
        file_id = str(uuid.uuid4())
        target = main.DATA_DIR / self.sid / "gnss_positioning.dlt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(fixture.read_bytes())
        decoded = list(iter_dlt(target))
        with db.connect() as con:
            con.execute(
                "INSERT INTO files(id,session_id,name,path,format,size_bytes,uploaded_at,status,indexed_records) VALUES(?,?,?,?,?,?,?,?,?)",
                (file_id, self.sid, target.name, str(target), "DLT", target.stat().st_size, "t", "ready", len(decoded)),
            )
            for line_no, (text, meta) in enumerate(decoded, 1):
                con.execute(
                    "INSERT INTO records(file_id,line_no,text,timestamp,meta_json) VALUES(?,?,?,?,?)",
                    (file_id, line_no, text, meta["timestamp"], json.dumps(meta)),
                )

        config = {
            "mode": "guided",
            "include_dlt_timestamp": True,
            "criteria_mode": "all",
            "criteria": [
                {"text": "GNSS", "operator": "contains"},
                {"text": "FIX", "operator": "contains"},
            ],
            "field_rules": [
                {"source_label": "LAT", "field_name": "latitude", "value_type": "number"},
                {"source_label": "LON", "field_name": "longitude", "value_type": "number"},
            ],
        }
        preview = main.preview(
            self.sid, main.PreviewIn(matcher_config=config, file_ids=[file_id], limit=20)
        )
        self.assertEqual(preview["match_count_preview"], 5)
        self.assertEqual(preview["matches"][0]["values"]["timestamp"], "2026-12-17T04:01:15.000000Z")

        created = main.create_profile(
            self.sid, main.ProfileIn(name="DLT GNSS with timestamp", matcher_config=config, file_ids=[file_id]), BackgroundTasks()
        )
        extract_profile(created["id"])
        profile = main.get_profile(created["id"])
        self.assertEqual(profile["status"], "ready")
        self.assertIn("timestamp", profile["fields"])
        rows = main.profile_records(created["id"], limit=20)
        self.assertEqual(rows["total"], 5)
        self.assertEqual(rows["records"][0]["values"]["timestamp"], "2026-12-17T04:01:15.000000Z")
        self.assertAlmostEqual(rows["records"][0]["values"]["latitude"], 16.0544)


if __name__ == "__main__":
    unittest.main()

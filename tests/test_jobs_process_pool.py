"""Process-pool job execution: async indexing/extraction and DB-flag cancellation.

These tests exercise the non-sync path (``submit_index_file`` /
``submit_extract_profile``) that the rest of the suite bypasses, plus the
``cancel_requested`` flag that replaces the old in-memory threading.Event.
"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from backend import config, db, jobs, main


class ProcessPoolJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self._orig_data = config.DATA_DIR
        self._orig_db = config.DB_PATH
        config.DATA_DIR = root / "data"
        config.DB_PATH = config.DATA_DIR / "test.sqlite3"
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (config.DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)
        (config.DATA_DIR / "tmp").mkdir(parents=True, exist_ok=True)
        db.init_db()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        self.client.close()
        jobs.shutdown_executor()
        config.DATA_DIR = self._orig_data
        config.DB_PATH = self._orig_db
        self._tmp.cleanup()

    def _session(self) -> str:
        return self.client.post("/api/sessions", json={"name": "Pool"}).json()["id"]

    def _upload_async(self, sid: str, name: str, payload: bytes) -> dict:
        r = self.client.post(
            f"/api/sessions/{sid}/uploads/start",
            json={"name": name, "size_bytes": len(payload), "format": None},
        )
        self.assertEqual(r.status_code, 200, r.text)
        uid = r.json()["upload_id"]
        cr = self.client.put(
            f"/api/uploads/{uid}/chunk?offset=0",
            content=payload,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(cr.status_code, 200, cr.text)
        comp = self.client.post(f"/api/uploads/{uid}/complete", json={"sync": False})
        self.assertEqual(comp.status_code, 200, comp.text)
        return comp.json()

    def _wait_job(self, jid: str, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.client.get(f"/api/jobs/{jid}").json()
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.1)
        self.fail(f"job {jid} did not settle: {job}")

    def test_async_index_and_extract_run_in_worker_process(self) -> None:
        sid = self._session()
        payload = b"".join(f"2024-01-01T00:00:{i % 60:02d} speed={i}\n".encode() for i in range(200))
        started = self._upload_async(sid, "speed.log", payload)
        job = self._wait_job(started["job_id"])
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["memory_kb"] > 0, True)  # worker reported its own RSS

        file = self.client.get(f"/api/files/{started['file_id']}").json()
        self.assertEqual(file["status"], "ready")
        self.assertEqual(file["indexed_records"], 200)

        created = self.client.post(
            f"/api/sessions/{sid}/profiles",
            json={
                "name": "Speed",
                "file_id": started["file_id"],
                "config": {
                    "mode": "guided",
                    "criteria": [],
                    "field_rules": [{"field_name": "speed", "source_label": "speed", "value_type": "number"}],
                },
                "sync": False,
            },
        )
        self.assertEqual(created.status_code, 200, created.text)
        extract_job = self._wait_job(created.json()["job_id"])
        self.assertEqual(extract_job["status"], "done", extract_job)
        profile = self.client.get(f"/api/profiles/{created.json()['id']}").json()
        self.assertEqual(profile["status"], "ready")
        self.assertEqual(profile["match_count"], 200)

    def test_cancel_requested_flag_stops_running_index(self) -> None:
        sid = self._session()
        # Enough lines that the worker is still running when we cancel.
        payload = b"".join(f"line {i} value={i}\n".encode() for i in range(200_000))
        started = self._upload_async(sid, "big.log", payload)
        jid = started["job_id"]
        # Wait until the worker is actually running, then cancel.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.client.get(f"/api/jobs/{jid}").json()["status"] == "running":
                break
            time.sleep(0.05)
        else:
            self.skipTest("worker finished before cancel could be issued")
        self.assertEqual(self.client.post(f"/api/jobs/{jid}/cancel").status_code, 200)
        job = self._wait_job(jid)
        self.assertEqual(job["status"], "cancelled", job)
        with db.connect() as con:
            row = con.execute("SELECT cancel_requested FROM jobs WHERE id=?", (jid,)).fetchone()
        self.assertEqual(row["cancel_requested"], 1)
        file = self.client.get(f"/api/files/{started['file_id']}").json()
        self.assertEqual(file["status"], "cancelled")

    def test_make_check_polls_db_flag(self) -> None:
        sid = self._session()
        jid = jobs.create_job(sid, "index", "target")
        check = jobs.make_check(jid, config.DB_PATH)
        check()  # no flag yet
        with db.connect() as con:
            con.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (jid,))
        # The first poll after the 0.25 s throttle window must raise.
        time.sleep(0.3)
        with self.assertRaises(jobs.JobCancelled):
            check()
        # No-op checks never touch the DB.
        jobs.make_check(None)()
        jobs.make_check(jid)()


if __name__ == "__main__":
    unittest.main()

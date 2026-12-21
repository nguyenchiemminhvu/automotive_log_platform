from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from fastapi.testclient import TestClient

from backend import config, db, jobs, main
from backend.delivery import graph, links, smtp

REPORT = b"<!doctype html><html><body>report</body></html>"
ETAG = '"{B4C9B4A5-1F2E-4C3D-9A8B-7C6D5E4F3A2B},2"'


class _FakeMicrosoft(BaseHTTPRequestHandler):
    """Just enough of Graph, its upload sessions and a Teams Workflows webhook."""

    requests: list[dict] = []
    fail: str = ""

    def log_message(self, *args) -> None:
        pass

    def _handle(self) -> None:
        path = unquote(urlsplit(self.path).path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.requests.append({
            "method": self.command, "path": path, "body": body,
            "auth": self.headers["Authorization"], "range": self.headers["Content-Range"],
        })
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        if self.fail and path.endswith(self.fail):
            status, reply = 403, {"error": {"message": "Missing permission"}}
        elif path.endswith("/createUploadSession"):
            status, reply = 201, {"uploadUrl": f"{base}/upload"}
        elif path.endswith("/me/messages"):
            status, reply = 201, {"id": "draft-1"}
        elif path.endswith("/filesFolder"):
            status, reply = 200, {"id": "folder-1", "parentReference": {"driveId": "b!drive"}}
        elif path.endswith("/v1.0/me"):
            status, reply = 200, {"id": "me"}
        elif path.endswith("/members"):
            status, reply = 200, {"value": [{"userId": "me"}, {"userId": "colleague"}]}
        elif path.endswith(":/content"):
            status, reply = 201, {"id": "item-1"}
        elif path.endswith("/items/item-1"):
            status, reply = 200, {"eTag": ETAG, "name": "s-report.html", "webDavUrl": "https://sp/s-report.html"}
        else:
            status, reply = 202, None
        data = b"" if reply is None else json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = _handle


class _FakeSMTP:
    sent: list = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        pass

    def starttls(self, **kwargs) -> None:
        pass

    def send_message(self, message) -> dict:
        self.sent.append(message)
        return {}


class DeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMicrosoft)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        destinations = root / "teams.json"
        destinations.write_text(json.dumps([
            {"name": "Triage", "type": "channel", "team_id": "team-1", "channel_id": "19:abc@thread.tacv2"},
            {"name": "Release chat", "type": "chat", "chat_id": "19:xyz@thread.v2"},
            {"name": "Alerts", "type": "webhook", "webhook_url": f"{self.base}/hook?sig=secret"},
        ]), encoding="utf-8")
        for module, name, value in (
            (config, "DATA_DIR", root), (config, "DB_PATH", root / "test.sqlite3"),
            (config, "GRAPH_TENANT_ID", "tenant"), (config, "GRAPH_CLIENT_ID", "client"),
            (config, "SMTP_HOST", "mail"), (config, "SMTP_FROM", "Tracebay <tracebay@corp.example>"),
            (config, "SMTP_USER", ""), (config, "SMTP_SECURITY", "starttls"),
            (config, "EMAIL_ALLOWED_DOMAINS", []), (config, "TEAMS_DESTINATIONS_FILE", destinations),
            (config, "PUBLIC_BASE_URL", "https://tracebay.corp.example"), (config, "REPORT_LINK_DAYS", 7),
            (graph, "GRAPH_URL", f"{self.base}/v1.0"), (smtp.smtplib, "SMTP", _FakeSMTP),
        ):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()
        _FakeMicrosoft.requests, _FakeMicrosoft.fail, _FakeSMTP.sent = [], "", []
        self.client = TestClient(main.app)
        self.sid = self.client.post("/api/sessions", json={"name": "s"}).json()["id"]

    def _send(self, delivery: dict, report: bytes = REPORT, headers: dict | None = None):
        return self.client.post(
            f"/api/sessions/{self.sid}/deliveries",
            data={"delivery": json.dumps(delivery)},
            files={"report": ("s-report.html", report, "text/html")},
            headers={"X-Graph-Token": "graph-token", **(headers or {})},
        )

    def _job(self, response) -> dict:
        self.assertEqual(response.status_code, 202, response.text)
        return self.client.get(f"/api/jobs/{response.json()['job_id']}").json()

    def _calls(self) -> list[str]:
        return [f"{r['method']} {r['path']}" for r in _FakeMicrosoft.requests]

    def test_config_lists_destinations_without_their_ids_or_secrets(self) -> None:
        response = self.client.get("/api/delivery/config")
        body = response.json()
        self.assertEqual([m["id"] for m in body["email"]], ["graph", "smtp"])
        self.assertEqual(body["email"][1]["allowed_domains"], ["corp.example"])
        self.assertEqual([t["name"] for t in body["teams"]], ["Triage", "Release chat", "Alerts"])
        for hidden in ("secret", "team-1", "19:xyz"):
            self.assertNotIn(hidden, response.text)
        with mock.patch.object(config, "GRAPH_CLIENT_ID", ""):
            body = self.client.get("/api/delivery/config").json()
        self.assertIsNone(body["graph"])
        self.assertEqual([t["kind"] for t in body["teams"]], ["webhook"])

    def test_smtp_email_attaches_the_report_and_is_audited(self) -> None:
        job = self._job(self._send({"channel": "email", "method": "smtp", "to": ["a@corp.example"],
                                    "cc": ["b@corp.example"], "subject": "Drive\r\n7", "body": "See attached"}))
        self.assertEqual((job["status"], job["message"]), ("done", "Report emailed to 2 recipients"))
        message = _FakeSMTP.sent[0]
        self.assertEqual((message["To"], message["Cc"], message["Subject"]),
                         ("a@corp.example", "b@corp.example", "Drive 7"))
        attachment = next(message.iter_attachments())
        self.assertEqual((attachment.get_filename(), attachment.get_content_type()), ("s-report.html", "text/html"))
        self.assertEqual(attachment.get_payload(decode=True), REPORT)
        audit = self.client.get(f"/api/sessions/{self.sid}/audit").json()
        self.assertEqual(audit[0]["action"], "report.send")

    def test_invalid_requests_are_rejected_before_anything_is_queued(self) -> None:
        email = {"channel": "email", "method": "smtp", "to": ["a@corp.example"]}
        for delivery, status in (
            ({**email, "to": []}, 400),
            ({**email, "to": ["a@elsewhere.example"]}, 400),
            ({**email, "to": ["a@corp.example\r\nBcc: x@corp.example"]}, 400),
            ({"channel": "teams", "destination": "Not configured"}, 400),
            ({"channel": "slack"}, 400),
        ):
            self.assertEqual(self._send(delivery).status_code, status, delivery)
        self.assertEqual(self._send(email, report=b"").status_code, 400)
        self.assertEqual(self._send({**email, "method": "graph"}, headers={"X-Graph-Token": ""}).status_code, 401)
        with mock.patch.object(config, "MAX_REPORT_BYTES", 4):
            self.assertEqual(self._send(email).status_code, 413)
        token = self.client.post(f"/api/sessions/{self.sid}/shares", json={"permission": "view"}).json()["token"]
        self.assertEqual(self._send(email, headers={"X-Share-Token": token}).status_code, 403)
        self.assertEqual(_FakeSMTP.sent, [])

    def test_graph_email_uses_inline_or_upload_session_by_size(self) -> None:
        email = {"channel": "email", "to": ["a@other.example"]}
        self.assertEqual(self._job(self._send(email))["status"], "done")
        sent = _FakeMicrosoft.requests[0]
        self.assertEqual((sent["path"], sent["auth"]), ("/v1.0/me/sendMail", "Bearer graph-token"))
        self.assertEqual(json.loads(sent["body"])["message"]["attachments"][0]["name"], "s-report.html")

        _FakeMicrosoft.requests = []
        large = b"x" * (graph._CHUNK + 10)
        self.assertEqual(self._job(self._send(email, report=large))["status"], "done")
        self.assertEqual(self._calls(), [
            "POST /v1.0/me/messages", "POST /v1.0/me/messages/draft-1/attachments/createUploadSession",
            "PUT /upload", "PUT /upload", "POST /v1.0/me/messages/draft-1/send",
        ])
        chunks = [r for r in _FakeMicrosoft.requests if r["path"] == "/upload"]
        self.assertEqual(b"".join(r["body"] for r in chunks), large)
        self.assertEqual(chunks[1]["range"], f"bytes {graph._CHUNK}-{len(large) - 1}/{len(large)}")
        self.assertIsNone(chunks[0]["auth"])

        _FakeMicrosoft.requests, _FakeMicrosoft.fail = [], "/send"
        job = self._job(self._send(email, report=large))
        self.assertEqual(job["status"], "error")
        self.assertIn("Missing permission", job["message"])
        self.assertEqual(self._calls()[-1], "DELETE /v1.0/me/messages/draft-1")

    def test_teams_channel_and_chat_post_the_uploaded_file(self) -> None:
        job = self._job(self._send({"channel": "teams", "destination": "Triage", "message": "Look <here>"}))
        self.assertEqual((job["status"], job["message"]), ("done", "Report posted to Triage"))
        self.assertEqual(self._calls(), [
            "GET /v1.0/teams/team-1/channels/19:abc@thread.tacv2/filesFolder",
            "PUT /v1.0/drives/b!drive/items/folder-1:/s-report.html:/content",
            "GET /v1.0/drives/b!drive/items/item-1",
            "POST /v1.0/teams/team-1/channels/19:abc@thread.tacv2/messages",
        ])
        self.assertEqual(_FakeMicrosoft.requests[1]["body"], REPORT)
        posted = json.loads(_FakeMicrosoft.requests[-1]["body"])
        attachment = posted["attachments"][0]
        self.assertEqual(attachment["id"], "B4C9B4A5-1F2E-4C3D-9A8B-7C6D5E4F3A2B")
        self.assertEqual(attachment["contentUrl"], "https://sp/s-report.html")
        self.assertEqual(posted["body"]["content"], f'Look &lt;here&gt;<attachment id="{attachment["id"]}"></attachment>')

        _FakeMicrosoft.requests = []
        self.assertEqual(self._job(self._send({"channel": "teams", "destination": "Release chat"}))["status"], "done")
        invite = next(r for r in _FakeMicrosoft.requests if r["path"].endswith("/invite"))
        self.assertEqual(json.loads(invite["body"])["recipients"], [{"objectId": "colleague"}])
        self.assertEqual(self._calls()[-1], "POST /v1.0/chats/19:xyz@thread.v2/messages")

    def test_webhook_card_links_to_a_sandboxed_download_that_expires(self) -> None:
        job = self._job(self._send({"channel": "teams", "destination": "Alerts"}, headers={"X-Graph-Token": ""}))
        self.assertEqual(job["status"], "done", job["message"])
        card = json.loads(_FakeMicrosoft.requests[0]["body"])["attachments"][0]["content"]
        link = card["actions"][0]["url"]
        self.assertTrue(link.startswith(f"https://tracebay.corp.example/api/delivery/reports/{self.sid}/"))
        path = urlsplit(link).path
        download = self.client.get(path)
        self.assertEqual(download.content, REPORT)
        self.assertEqual(download.headers["content-security-policy"], "sandbox")
        self.assertTrue(download.headers["content-disposition"].startswith("attachment"))

        stored = next((config.DATA_DIR / "uploads" / self.sid / "report_links").glob("*/*"))
        old = time.time() - 8 * 86400
        os.utime(stored, (old, old))
        self.assertEqual(self.client.get(path).status_code, 404)
        links.purge_expired()
        self.assertFalse(stored.parent.exists())

    def test_cancel_during_a_send_does_not_claim_it_was_cancelled(self) -> None:
        during: list[str] = []

        def cancel_while_sending(_, message) -> dict:
            with db.connect() as con:
                job_id = con.execute("SELECT id FROM jobs WHERE kind='delivery'").fetchone()[0]
            jobs.cancel_job(job_id)
            with db.connect() as con:
                during.append(con.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0])
            return {}

        with mock.patch.object(_FakeSMTP, "send_message", cancel_while_sending):
            job = self._job(self._send({"channel": "email", "method": "smtp", "to": ["a@corp.example"]}))
        self.assertEqual((during, job["status"]), (["running"], "done"))

    def test_webhook_failure_is_reported_without_the_secret_url(self) -> None:
        _FakeMicrosoft.fail = "/hook"
        job = self._job(self._send({"channel": "teams", "destination": "Alerts"}))
        self.assertEqual((job["status"], job["message"]), ("error", "The Teams webhook returned 403"))


if __name__ == "__main__":
    unittest.main()

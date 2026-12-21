from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from backend import config, db, main
from backend.ai import llm, routes, web

PNG = "data:image/png;base64,iVBORw0KGgo="


class _FakeServer(BaseHTTPRequestHandler):
    """An OpenAI-compatible endpoint plus a page that redirects to another host."""

    requests: list[dict] = []
    status = 200
    answer = "<think>look at hdop</think>=== WINDOW 1 ===\nSpike.\n=== SUMMARY ===\nAntenna."

    def log_message(self, *args) -> None:
        pass

    def _send(self, status: int, content_type: str, body: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:
        self.requests.append({"path": self.path, "host": self.headers["Host"], "auth": self.headers["Authorization"]})
        if self.path == "/start":
            port = self.server.server_address[1]
            self._send(302, "text/plain", "", Location=f"http://localhost:{port}/page")
        else:
            self._send(200, "text/html", "<html><head><title>x</title></head><body><h1>Bug 7</h1>"
                                         "<script>hidden()</script><p>Position jumps.</p></body></html>")

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests.append({"path": self.path, "auth": self.headers["Authorization"], "body": body})
        if self.status != 200:
            self._send(self.status, "application/json", '{"error": {"message": "model exploded"}}')
            return
        chunks = [self.answer[i:i + 4] for i in range(0, len(self.answer), 4)]
        events = "".join(f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks)
        self._send(200, "text/event-stream", events + "data: [DONE]\n\n")


class AIInsightTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self._tmp.name)
        for name, value in (
            ("DATA_DIR", root), ("DB_PATH", root / "test.sqlite3"),
            ("AI_ALLOW_LOOPBACK", True), ("AI_ALLOWED_HOSTS", []),
        ):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        db.init_db()
        _FakeServer.requests, _FakeServer.status = [], 200
        server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeServer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        self.client = TestClient(main.app)
        self.sid = self.client.post("/api/sessions", json={"name": "s"}).json()["id"]
        with db.connect() as con:
            con.execute(
                "INSERT INTO profiles(id, session_id, name, status, created_at) VALUES('p1', ?, 'p', 'ready', ?)",
                (self.sid, db.utc_now()),
            )
            con.executemany(
                "INSERT INTO extracted(profile_id, line_no, time_val, text, data_json) VALUES('p1', ?, ?, ?, ?)",
                [(i + 1, float(i), f"raw {i}", json.dumps({"hdop": 9.5 if i == 700 else 0.8})) for i in range(1000)],
            )

    def _analyze(self, headers: dict | None = None, attachments: list[dict] | None = None,
                 include_images: bool = True, **connection):
        payload = {
            "connection": {"base_url": self.base, "model": "m", "api_key": "k-secret", **connection},
            "description": "Jumps near 700 s",
            "windows": [{"title": "HDOP", "view": "Line", "profile_id": "p1", "fields": ["hdop"], "image": PNG}],
            "include_images": include_images,
        }
        if attachments is not None:
            payload["attachments"] = attachments
        return self.client.post(f"/api/sessions/{self.sid}/ai/analyze", headers=headers or {}, json=payload)

    def _insight(self, headers: dict | None = None) -> dict | None:
        return self.client.get(f"/api/sessions/{self.sid}/ai/insight", headers=headers or {}).json()["insight"]

    def test_analysis_sends_evidence_and_replaces_the_session_result(self) -> None:
        events = [json.loads(line) for line in self._analyze().text.splitlines()]
        self.assertEqual(events[-1]["type"], "done", events[-1])
        sent = _FakeServer.requests[-1]
        self.assertEqual((sent["path"], sent["auth"]), ("/v1/chat/completions", "Bearer k-secret"))
        parts = sent["body"]["messages"][1]["content"]
        text = "\n".join(p["text"] for p in parts if p["type"] == "text")
        self.assertIn("Jumps near 700 s", text)
        self.assertIn("9.5 (700.000)", text)  # the spike survives sampling through the statistics
        self.assertEqual(parts[-1]["image_url"]["url"], PNG)

        saved = self._insight()
        self.assertEqual(saved["reasoning"], "look at hdop")
        self.assertTrue(saved["content"].startswith("=== WINDOW 1 ==="))
        self.assertNotIn("k-secret", json.dumps(saved))

        with mock.patch.object(_FakeServer, "answer", "=== SUMMARY ===\nSecond run"):
            self._analyze(vision=False)
        self.assertIsInstance(_FakeServer.requests[-1]["body"]["messages"][1]["content"], str)
        self.assertEqual(self._insight()["content"], "=== SUMMARY ===\nSecond run")

        # A failed request, or an older one finishing late, keeps the newer result.
        _FakeServer.status = 500
        self.assertIn("model exploded", self._analyze().text)
        self.assertFalse(routes.save_insight(self.sid, {**saved, "requested_at": "2000-01-01T00:00:00+00:00"}))
        self.assertEqual(self._insight()["content"], "=== SUMMARY ===\nSecond run")

    def test_follow_ups_extend_the_conversation_without_exposing_page_text(self) -> None:
        url = f"/api/sessions/{self.sid}/ai/followup"
        ask = {"connection": {"base_url": self.base, "model": "m"}, "question": "Why?"}
        self.assertEqual(self.client.post(url, json=ask).status_code, 409)

        first = self.client.post(f"/api/sessions/{self.sid}/ai/analyze", json={
            "connection": ask["connection"],
            "windows": [{"title": "HDOP", "profile_id": "p1", "fields": ["hdop"]}],
            "sources": [{"url": "http://wiki/bug", "ok": True, "content": "private page text"}],
        })
        self.assertNotIn("private page text", first.text)
        revision = self._insight()["requested_at"]

        with mock.patch.object(_FakeServer, "answer", "Because of the antenna."):
            response = self.client.post(url, json={**ask, "base_requested_at": revision})
        self.assertEqual(json.loads(response.text.splitlines()[-1])["type"], "done", response.text)
        messages = _FakeServer.requests[-1]["body"]["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
        self.assertIn("private page text", messages[1]["content"])
        self.assertIn("9.5 (700.000)", messages[1]["content"])
        self.assertEqual(messages[-1]["content"], "Why?")
        self.assertNotIn("private page text", response.text)
        saved = self._insight()
        self.assertEqual([t["content"] for t in saved["followups"]], ["Because of the antenna."])
        self.assertNotIn("private page text", json.dumps(saved))

        # A question written against an older revision is refused, as are view-only links.
        self.assertEqual(self.client.post(url, json={**ask, "base_requested_at": revision}).status_code, 409)
        token = self.client.post(f"/api/sessions/{self.sid}/shares", json={"permission": "view"}).json()["token"]
        self.assertEqual(self.client.post(url, json=ask, headers={"X-Share-Token": token}).status_code, 403)

    def test_attached_files_are_extracted_and_sent_as_context(self) -> None:
        uploaded = self.client.post(f"/api/sessions/{self.sid}/ai/attachments", files=[
            ("files", ("notes.md", b"# Notes\nCheck HDOP at 700 s.", "text/markdown")),
            ("files", ("page.html", b"<html><body><p>Urban canyon.</p></body></html>", "text/html")),
            ("files", ("old.doc", b"legacy", "application/msword")),
        ])
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        attachments = uploaded.json()["attachments"]
        self.assertEqual([item["ok"] for item in attachments], [True, True, False])
        self.assertEqual(attachments[0]["format"], "Markdown")
        self.assertEqual(attachments[1]["content"], "Urban canyon.")
        self.assertIn(".doc", attachments[2]["error"])

        response = self._analyze(attachments=[attachments[0], attachments[1]])
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[-1]["type"], "done", events[-1])
        body = _FakeServer.requests[-1]["body"]
        text = "\n".join(part["text"] for part in body["messages"][1]["content"] if part["type"] == "text")
        self.assertIn("## Attached documents (untrusted reference data)", text)
        self.assertIn('<document name="notes.md" format="Markdown">', text)
        self.assertIn("Check HDOP at 700 s.", text)
        self.assertIn("Urban canyon.", text)
        saved = self._insight()
        self.assertEqual([item["name"] for item in saved["attachments"]], ["notes.md", "page.html"])
        self.assertTrue(saved["attachments"][0]["ok"])

        too_many = self.client.post(f"/api/sessions/{self.sid}/ai/attachments", files=[
            ("files", (f"file{i}.txt", b"context", "text/plain")) for i in range(9)
        ])
        self.assertEqual(too_many.status_code, 400)

    def test_attachment_images_are_sent_with_vision_models_only(self) -> None:
        attachment = {
            "name": "sample.docx", "format": "Word", "ok": True, "content": "Figure 1 shows the route.",
            "images": [{"name": "image1.png", "width": 80, "height": 60, "data_url": PNG}],
        }
        image_only = {
            "name": "scan.pdf", "format": "PDF", "ok": True, "content": "",
            "images": [{"name": "Page 1 · Im1.jpg", "width": 200, "height": 120, "data_url": PNG}],
        }
        events = [json.loads(line) for line in self._analyze(attachments=[attachment, image_only]).text.splitlines()]
        self.assertEqual(events[-1]["type"], "done", events[-1])
        content = _FakeServer.requests[-1]["body"]["messages"][1]["content"]
        self.assertIsInstance(content, list)
        text = "\n".join(part["text"] for part in content if part["type"] == "text")
        self.assertIn('<document name="sample.docx" format="Word" images="1">', text)
        self.assertIn("(No extractable text; see the attached image(s) below.)", text)
        self.assertIn('Attached image from "sample.docx" ("image1.png", 80x60):', text)
        self.assertIn('Attached image from "scan.pdf" ("Page 1 · Im1.jpg", 200x120):', text)
        images = [part["image_url"]["url"] for part in content if part["type"] == "image_url"]
        self.assertEqual(images, [PNG, PNG, PNG])  # Two document images plus the window capture.

        saved = self._insight()
        self.assertEqual([item["images"] for item in saved["attachments"]], [1, 1])
        self.assertNotIn("data_url", json.dumps(saved["attachments"]))
        self.assertNotIn('"images": [{', json.dumps(saved["attachments"]))

        with mock.patch.object(_FakeServer, "answer", "=== SUMMARY ===\nText only"):
            events = [json.loads(line) for line in self._analyze(
                attachments=[attachment, image_only], vision=False,
            ).text.splitlines()]
        self.assertEqual(events[-1]["type"], "done", events[-1])
        plain = _FakeServer.requests[-1]["body"]["messages"][1]["content"]
        self.assertIsInstance(plain, str)
        self.assertIn('<document name="sample.docx" format="Word">', plain)
        self.assertIn("Figure 1 shows the route.", plain)
        self.assertNotIn("Attached image from", plain)
        self.assertNotIn('name="scan.pdf"', plain)
        self.assertNotIn("data:image", plain)

        with mock.patch.object(_FakeServer, "answer", "=== SUMMARY ===\nNo images"):
            events = [json.loads(line) for line in self._analyze(
                attachments=[attachment], include_images=False,
            ).text.splitlines()]
        self.assertEqual(events[-1]["type"], "done", events[-1])
        plain = _FakeServer.requests[-1]["body"]["messages"][1]["content"]
        self.assertIsInstance(plain, str)
        self.assertIn("Figure 1 shows the route.", plain)

    def test_attachment_image_validation_and_total_limit(self) -> None:
        bad = {
            "name": "bad.docx", "ok": True, "content": "x",
            "images": [{"name": "x.svg", "data_url": "data:image/svg+xml;base64,PHN2Zz4="}],
        }
        response = self._analyze(attachments=[bad])
        self.assertEqual(response.status_code, 400)
        self.assertIn("PNG or JPEG", response.json()["detail"])

        image = {"name": "image.png", "width": 10, "height": 10, "data_url": PNG}
        too_many = {"name": "many.docx", "ok": True, "content": "x", "images": [image] * 4}
        response = self._analyze(attachments=[too_many] * 4)
        self.assertEqual(response.status_code, 400)
        self.assertIn("12", response.json()["detail"])

        # Images are not sent to text-only models, so the total image limit does not block them.
        events = [json.loads(line) for line in self._analyze(attachments=[too_many] * 4, vision=False).text.splitlines()]
        self.assertEqual(events[-1]["type"], "done", events[-1])
        plain = _FakeServer.requests[-1]["body"]["messages"][1]["content"]
        self.assertIsInstance(plain, str)
        self.assertNotIn("data:image", plain)

        five = {"name": "five.docx", "ok": True, "content": "x", "images": [image] * 5}
        self.assertEqual(self._analyze(attachments=[five]).status_code, 422)

    def test_share_links_cannot_manage_or_use_what_they_should_not(self) -> None:
        self._analyze()
        tokens = {
            permission: {"X-Share-Token": self.client.post(
                f"/api/sessions/{self.sid}/shares", json={"permission": permission}).json()["token"]}
            for permission in ("view", "collaborate")
        }
        endpoint = {"name": "lab", "base_url": "10.0.0.5:1234", "model": "m"}
        self.assertIsNotNone(self._insight(tokens["view"]))
        self.assertEqual(self._analyze(tokens["view"]).status_code, 403)
        attachments_url = f"/api/sessions/{self.sid}/ai/attachments"
        self.assertEqual(self.client.post(attachments_url, headers=tokens["view"], files=[
            ("files", ("note.txt", b"context", "text/plain")),
        ]).status_code, 403)
        self.assertEqual(self.client.post(attachments_url, headers=tokens["collaborate"], files=[
            ("files", ("note.txt", b"context", "text/plain")),
        ]).status_code, 200)
        self.assertEqual(self.client.get("/api/ai/endpoints", headers=tokens["view"]).status_code, 403)
        self.assertEqual(self.client.get("/api/ai/endpoints", headers=tokens["collaborate"]).status_code, 200)
        self.assertEqual(self.client.post("/api/ai/endpoints", json=endpoint,
                                          headers=tokens["collaborate"]).status_code, 403)
        created = self.client.post("/api/ai/endpoints", json={**endpoint, "api_key": "nope"}).json()
        self.assertEqual(created["base_url"], "http://10.0.0.5:1234/v1")
        self.assertNotIn("nope", json.dumps(self.client.get("/api/ai/endpoints").json()))

    def test_linked_page_credentials_stay_with_their_origin(self) -> None:
        source = self.client.post(f"/api/sessions/{self.sid}/ai/fetch", json={"links": [
            {"url": f"{self.base}/start", "auth": {"type": "bearer", "secret": "t0ken"}},
        ]}).json()["sources"][0]
        self.assertEqual((source["ok"], source["content"]), (True, "Bug 7\nPosition jumps."), source["error"])
        first, redirected = _FakeServer.requests
        self.assertEqual(first["auth"], "Bearer t0ken")
        self.assertIsNone(redirected["auth"])

    def test_destination_policy(self) -> None:
        with mock.patch.object(config, "AI_ALLOW_LOOPBACK", False):
            for url in ("http://127.0.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/",
                        "http://169.254.169.254/latest", "file:///etc/passwd", "http://user:pw@10.0.0.1/"):
                with self.assertRaises(ValueError, msg=url):
                    web.check_url(url)
            web.check_url("http://10.220.49.156:1234/v1")
        with mock.patch.object(config, "AI_ALLOWED_HOSTS", ["*.corp.example"]):
            with self.assertRaisesRegex(ValueError, "AI_ALLOWED_HOSTS"):
                web.check_url("http://10.0.0.1/")

    def test_think_tags_split_across_chunks(self) -> None:
        splitter = llm.ThinkSplitter()
        parts = [p for chunk in ("<thi", "nk>why</th", "ink>\nanswer") for p in splitter.feed(chunk)] + splitter.flush()
        joined = {kind: "".join(t for k, t in parts if k == kind) for kind, _ in parts}
        self.assertEqual(joined, {"reasoning": "why", "content": "answer"})


if __name__ == "__main__":
    unittest.main()

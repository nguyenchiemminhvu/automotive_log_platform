"""HTTP API for report delivery.

A send is validated, answered with 202 and run as a background task. Its progress
is a row in ``jobs``, so the client polls it like any other job.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import APIRouter, BackgroundTasks, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from .. import config, db, jobs
from . import DeliveryError, destinations, graph, links, smtp, webhook

logger = logging.getLogger(__name__)
_MAX_RECIPIENTS = 50
_ADDRESS = re.compile(r"[^@\s<>()\[\]\\,;:\"]+@[^@\s<>()\[\]\\,;:\"]+")
_TOKEN = re.compile(r"[\x21-\x7e]+")


class DeliveryIn(BaseModel):
    channel: str
    method: str = "graph"
    to: list[str] = Field(default_factory=list, max_length=_MAX_RECIPIENTS)
    cc: list[str] = Field(default_factory=list, max_length=_MAX_RECIPIENTS)
    subject: str = Field(default="", max_length=255)
    body: str = Field(default="", max_length=20_000)
    destination: str = ""
    message: str = Field(default="", max_length=4000)


@dataclass
class Delivery:
    """A validated request, ready to run in the background."""

    label: str
    details: dict[str, Any]
    send: Callable[[str, bytes, Callable[[], None]], str]


def _graph_ready() -> bool:
    return bool(config.GRAPH_TENANT_ID and config.GRAPH_CLIENT_ID)


def _smtp_ready() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_FROM)


def _allowed_domains(method: str) -> list[str]:
    """Recipient domains for an email method; an empty list means any."""
    if config.EMAIL_ALLOWED_DOMAINS:
        return [] if "*" in config.EMAIL_ALLOWED_DOMAINS else config.EMAIL_ALLOWED_DOMAINS
    # SMTP mail goes out on anyone's behalf, so by default it stays inside the sender's domain.
    return [parseaddr(config.SMTP_FROM)[1].rpartition("@")[2].lower()] if method == "smtp" else []


def _recipients(values: list[str], method: str) -> list[str]:
    allowed = _allowed_domains(method)
    addresses = list(dict.fromkeys(value.strip() for value in values if value.strip()))
    for address in addresses:
        if len(address) > 320 or not _ADDRESS.fullmatch(address):
            raise HTTPException(status_code=400, detail=f"Invalid email address: {address[:320]}")
        if allowed and address.rpartition("@")[2].lower() not in allowed:
            raise HTTPException(status_code=400, detail=f"{address} is outside the allowed domains: {', '.join(allowed)}")
    return addresses


def _require_token(token: str) -> None:
    if not _TOKEN.fullmatch(token):
        raise HTTPException(status_code=401, detail="Sign in with your Microsoft account first")


def _email(session_id: str, session_name: str, data: DeliveryIn, token: str) -> Delivery:
    if not {"graph": _graph_ready(), "smtp": _smtp_ready()}.get(data.method):
        raise HTTPException(status_code=400, detail="This email method is not set up on the server")
    to, cc = _recipients(data.to, data.method), _recipients(data.cc, data.method)
    if not to:
        raise HTTPException(status_code=400, detail="Add at least one recipient")
    if data.method == "graph":
        _require_token(token)
    subject = " ".join(data.subject.split()) or f"Tracebay report: {session_name}"
    body = data.body.strip() or "The Tracebay analysis report is attached. Open the HTML file in a browser."

    def send(name: str, report: bytes, check: Callable[[], None]) -> str:
        refused: list[str] = []
        if data.method == "graph":
            graph.send_mail(token, to=to, cc=cc, subject=subject, body=body, name=name, report=report, check=check)
        else:
            check()
            refused = smtp.send_mail(to=to, cc=cc, subject=subject, body=body, name=name, report=report)
        if refused:
            return f"Report emailed, but the mail server refused: {', '.join(refused)}"
        count = len(set(to + cc))
        return f"Report emailed to {count} recipient{'s' if count != 1 else ''}"

    return Delivery("Sending report by email…", {"channel": "email", "method": data.method, "to": to, "cc": cc}, send)


def _teams(session_id: str, session_name: str, data: DeliveryIn, token: str) -> Delivery:
    target = next((item for item in destinations.load() if item["name"] == data.destination), None)
    if target is None:
        raise HTTPException(status_code=400, detail="Choose a configured Teams destination")
    kind, message = target["type"], data.message.strip()
    if kind != "webhook":
        _require_token(token)

    def send(name: str, report: bytes, check: Callable[[], None]) -> str:
        file = {"message": message, "name": name, "report": report, "check": check}
        if kind == "channel":
            graph.post_to_channel(token, target["team_id"], target["channel_id"], **file)
        elif kind == "chat":
            graph.post_to_chat(token, target["chat_id"], **file)
        else:
            check()
            link = links.create(session_id, name, report)
            webhook.post_card(
                target["webhook_url"], title=f"Tracebay report: {session_name}", message=message,
                link=f"{config.PUBLIC_BASE_URL}/api/delivery/reports/{session_id}/{link}",
                days=config.REPORT_LINK_DAYS,
            )
        return f"Report posted to {target['name']}"

    return Delivery("Posting report to Teams…", {"channel": "teams", "destination": target["name"]}, send)


# A new channel needs one builder here and one entry in the frontend's SEND_TARGETS.
_CHANNELS: dict[str, Callable[[str, str, DeliveryIn, str], Delivery]] = {"email": _email, "teams": _teams}


def _set_job(job_id: str, status: str, message: str, progress: float = 0.0) -> None:
    with db.connect() as con:
        con.execute("UPDATE jobs SET status=?, message=?, progress=?, updated_at=? WHERE id=?",
                    (status, message, progress, db.utc_now(), job_id))


def _run(job_id: str, session_id: str, delivery: Delivery, name: str, report: bytes,
         audit: Callable[..., None]) -> None:
    check = jobs.make_check(job_id, config.DB_PATH)
    try:
        check()
        _set_job(job_id, "running", delivery.label)
        result = delivery.send(name, report, check)
    except jobs.JobCancelled:
        _set_job(job_id, "cancelled", "Cancelled by user")
        return
    except Exception as exc:
        if isinstance(exc, (DeliveryError, httpx.HTTPError, OSError)):
            error = str(exc) or type(exc).__name__
        else:
            logger.exception("Report delivery %s failed", job_id)
            error = "Unexpected error; see the server log"
        _set_job(job_id, "error", error)
        audit(session_id, "report.send_failed", {**delivery.details, "error": error})
        return
    _set_job(job_id, "done", result, 1.0)
    audit(session_id, "report.send", delivery.details)


def fail_interrupted() -> None:
    """Background tasks do not survive a restart, so close the jobs they left open."""
    with db.connect() as con:
        con.execute(
            "UPDATE jobs SET status='error', message='Interrupted by a server restart', updated_at=? "
            "WHERE kind='delivery' AND status IN ('queued','running')",
            (db.utc_now(),),
        )


def _file_name(raw: str) -> str:
    stem = re.sub(r"[^\w.-]+", "_", Path(raw).stem).strip("._")[:100]
    return f"{stem or 'tracebay-report'}.html"


def create_router(audit: Callable[..., None]) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/delivery/config")
    def get_config() -> dict[str, Any]:
        email: list[dict[str, Any]] = []
        if _graph_ready():
            email.append({"id": "graph", "scopes": graph.EMAIL_SCOPES, "allowed_domains": _allowed_domains("graph")})
        if _smtp_ready():
            email.append({"id": "smtp", "sender": config.SMTP_FROM, "allowed_domains": _allowed_domains("smtp")})
        return {
            "graph": {"tenant_id": config.GRAPH_TENANT_ID, "client_id": config.GRAPH_CLIENT_ID}
            if _graph_ready() else None,
            "email": email,
            "teams": [
                {"name": item["name"], "kind": item["type"], "scopes": graph.TEAMS_SCOPES.get(item["type"], [])}
                for item in destinations.load()
            ],
            "link_days": config.REPORT_LINK_DAYS,
            "max_report_bytes": config.MAX_REPORT_BYTES,
        }

    @router.post("/sessions/{sid}/deliveries", status_code=202)
    def create_delivery(
        sid: str,
        background: BackgroundTasks,
        delivery: str = Form(),
        report: UploadFile = File(),
        x_graph_token: str = Header(default=""),
    ) -> dict[str, str]:
        with db.connect() as con:
            session = con.execute("SELECT name FROM sessions WHERE id=?", (sid,)).fetchone()
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        try:
            data = DeliveryIn.model_validate_json(delivery)
        except ValidationError as exc:
            error = exc.errors()[0]
            field = ".".join(str(part) for part in error["loc"]) or "delivery"
            raise HTTPException(status_code=400, detail=f"{field}: {error['msg']}") from exc
        build = _CHANNELS.get(data.channel)
        if build is None:
            raise HTTPException(status_code=400, detail="Unknown delivery channel")
        content = report.file.read(config.MAX_REPORT_BYTES + 1)
        if not content:
            raise HTTPException(status_code=400, detail="The report is empty")
        if len(content) > config.MAX_REPORT_BYTES:
            limit = config.MAX_REPORT_BYTES // (1024 * 1024)
            raise HTTPException(status_code=413, detail=f"The report is larger than {limit} MB. Download it instead.")
        prepared = build(sid, session["name"], data, x_graph_token)
        with db.connect() as con:
            job_id = jobs.create_job(sid, "delivery", data.channel, connection=con)
            db.touch_session(con, sid)
        background.add_task(_run, job_id, sid, prepared, _file_name(report.filename or ""), content, audit)
        return {"job_id": job_id, "status": "queued"}

    @router.get("/delivery/reports/{sid}/{token}")
    def download_linked_report(sid: str, token: str) -> FileResponse:
        path = links.find(sid, token)
        if path is None:
            raise HTTPException(status_code=404, detail="This report link is invalid or has expired")
        # The HTML was uploaded by a client: never let it run in this origin.
        return FileResponse(path, media_type="text/html", filename=path.name, headers={
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        })

    return router

"""Microsoft Graph calls made with the signed-in user's delegated token, which is never stored."""
from __future__ import annotations

import base64
import html
import re
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator
from urllib.parse import quote

import httpx

from . import DeliveryError

GRAPH_URL = "https://graph.microsoft.com/v1.0"
EMAIL_SCOPES = ["Mail.Send", "Mail.ReadWrite"]
TEAMS_SCOPES = {
    "channel": ["ChannelMessage.Send", "Files.ReadWrite.All"],
    "chat": ["ChatMessage.Send", "Chat.ReadBasic", "Files.ReadWrite", "User.Read"],
}

# Graph accepts attachments under 3 MB inline; larger ones need an upload session.
_INLINE_LIMIT = 3 * 1024 * 1024
_CHUNK = 10 * 320 * 1024
_TIMEOUT = 120
_RENAME = {"@microsoft.graph.conflictBehavior": "rename"}
_GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")

Check = Callable[[], None]


def _result(response: httpx.Response) -> Any:
    if response.is_success:
        return response.json() if response.content else {}
    try:
        detail = response.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        detail = response.reason_phrase
    raise DeliveryError(f"Microsoft Graph returned {response.status_code}: {detail}")


@contextmanager
def _graph(token: str) -> Iterator[Callable[..., Any]]:
    with httpx.Client(base_url=GRAPH_URL, headers={"Authorization": f"Bearer {token}"}, timeout=_TIMEOUT) as client:
        yield lambda method, path, **kwargs: _result(client.request(method, path, **kwargs))


def _segment(value: str) -> str:
    return quote(value, safe=":@!")


def _recipients(addresses: list[str]) -> list[dict[str, Any]]:
    return [{"emailAddress": {"address": address}} for address in addresses]


def _upload_chunks(url: str, data: bytes) -> None:
    # The upload URL is pre-authorized; the access token must not be sent to it.
    with httpx.Client(timeout=_TIMEOUT) as client:
        for start in range(0, len(data), _CHUNK):
            chunk = data[start:start + _CHUNK]
            _result(client.put(url, content=chunk, headers={
                "Content-Type": "application/octet-stream",
                "Content-Range": f"bytes {start}-{start + len(chunk) - 1}/{len(data)}",
            }))


def send_mail(token: str, *, to: list[str], cc: list[str], subject: str, body: str,
              name: str, report: bytes, check: Check) -> None:
    message = {
        "subject": subject,
        "body": {"contentType": "Text", "content": body},
        "toRecipients": _recipients(to),
        "ccRecipients": _recipients(cc),
    }
    attachment = {"name": name, "contentType": "text/html"}
    with _graph(token) as call:
        if len(report) < _INLINE_LIMIT:
            check()
            inline = {"@odata.type": "#microsoft.graph.fileAttachment", **attachment,
                      "contentBytes": base64.b64encode(report).decode("ascii")}
            call("POST", "/me/sendMail", json={"message": {**message, "attachments": [inline]}})
            return
        draft = call("POST", "/me/messages", json=message)
        path = f"/me/messages/{_segment(draft['id'])}"
        try:
            upload = call("POST", f"{path}/attachments/createUploadSession", json={
                "AttachmentItem": {"attachmentType": "file", "size": len(report), **attachment},
            })
            _upload_chunks(upload["uploadUrl"], report)
            check()
            call("POST", f"{path}/send")
        except Exception:
            # Do not leave a half-built draft in the user's mailbox.
            try:
                call("DELETE", path)
            except (DeliveryError, httpx.HTTPError):
                pass
            raise


def _post_file(call: Callable[..., Any], messages_path: str, item_path: str, message: str) -> None:
    item = call("GET", item_path, params={"$select": "eTag,name,webUrl,webDavUrl"})
    guid = _GUID.search(item.get("eTag", ""))
    attachment_id = guid.group() if guid else str(uuid.uuid4())
    content = html.escape(message).replace("\n", "<br>") + f'<attachment id="{attachment_id}"></attachment>'
    call("POST", messages_path, json={
        "body": {"contentType": "html", "content": content},
        "attachments": [{
            "id": attachment_id,
            "contentType": "reference",
            "contentUrl": item.get("webDavUrl") or item["webUrl"],
            "name": item["name"],
        }],
    })


def _put_file(call: Callable[..., Any], folder: str, name: str, report: bytes) -> dict[str, Any]:
    return call("PUT", f"{folder}/{quote(name, safe='')}:/content", params=_RENAME, content=report,
                headers={"Content-Type": "text/html"})


def post_to_channel(token: str, team_id: str, channel_id: str, *, message: str,
                    name: str, report: bytes, check: Check) -> None:
    channel = f"/teams/{_segment(team_id)}/channels/{_segment(channel_id)}"
    with _graph(token) as call:
        folder = call("GET", f"{channel}/filesFolder")
        drive = f"/drives/{_segment(folder['parentReference']['driveId'])}"
        check()
        item = _put_file(call, f"{drive}/items/{_segment(folder['id'])}:", name, report)
        check()
        _post_file(call, f"{channel}/messages", f"{drive}/items/{_segment(item['id'])}", message)


def post_to_chat(token: str, chat_id: str, *, message: str, name: str, report: bytes, check: Check) -> None:
    chat = f"/chats/{_segment(chat_id)}"
    with _graph(token) as call:
        me = call("GET", "/me", params={"$select": "id"})["id"]
        members: list[dict[str, str]] = []
        url = f"{chat}/members"
        while url:
            page = call("GET", url)
            members += [{"objectId": m["userId"]} for m in page["value"] if m.get("userId") not in (None, me)]
            url = page.get("@odata.nextLink", "")
        check()
        item = _put_file(call, f"/me/drive/root:/{quote('Microsoft Teams Chat Files')}", name, report)
        path = f"/me/drive/items/{_segment(item['id'])}"
        # The file lives in the sender's OneDrive, so the other chat members need read access.
        if members:
            call("POST", f"{path}/invite", json={
                "recipients": members, "roles": ["read"], "requireSignIn": True, "sendInvitation": False,
            })
        check()
        _post_file(call, f"{chat}/messages", path, message)

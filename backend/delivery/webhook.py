"""Teams Workflows webhook: an Adaptive Card that links to the report."""
from __future__ import annotations

from typing import Any

import httpx

from . import DeliveryError

_TIMEOUT = 30


def post_card(url: str, *, title: str, message: str, link: str, days: int) -> None:
    text: list[dict[str, Any]] = [{"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True}]
    if message:
        text.append({"type": "TextBlock", "text": message, "wrap": True})
    text.append({"type": "TextBlock", "text": f"The download link expires in {days} day{'s' if days != 1 else ''}.",
                 "isSubtle": True, "wrap": True})
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": text,
        "actions": [{"type": "Action.OpenUrl", "title": "Download report", "url": link}],
    }
    # Errors must not echo the URL: it is a secret.
    try:
        response = httpx.post(url, timeout=_TIMEOUT, json={
            "type": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}],
        })
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise DeliveryError("Could not reach the Teams webhook") from exc
    if not response.is_success:
        raise DeliveryError(f"The Teams webhook returned {response.status_code}")

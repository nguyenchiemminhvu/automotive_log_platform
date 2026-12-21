"""Teams destinations chosen by the administrator. Their IDs and webhook URLs stay on the server."""
from __future__ import annotations

import json
import logging

from .. import config

logger = logging.getLogger(__name__)
_REQUIRED = {"channel": ("team_id", "channel_id"), "chat": ("chat_id",), "webhook": ("webhook_url",)}


def load() -> list[dict[str, str]]:
    """Usable destinations. The file is read on each call, so edits apply without a restart."""
    try:
        entries = json.loads(config.TEAMS_DESTINATIONS_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        logger.warning("Cannot read %s: %s", config.TEAMS_DESTINATIONS_FILE, exc)
        return []
    graph_ready = bool(config.GRAPH_TENANT_ID and config.GRAPH_CLIENT_ID)
    found: dict[str, dict[str, str]] = {}
    for number, entry in enumerate(entries if isinstance(entries, list) else [], 1):
        kind = entry.get("type") if isinstance(entry, dict) else None
        if kind not in _REQUIRED or not all(
            isinstance(entry.get(key), str) and entry[key] for key in ("name", *_REQUIRED[kind])
        ):
            logger.warning("Skipping invalid Teams destination #%d in %s", number, config.TEAMS_DESTINATIONS_FILE)
        elif config.PUBLIC_BASE_URL if kind == "webhook" else graph_ready:
            found.setdefault(entry["name"], entry)
    return list(found.values())

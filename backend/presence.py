"""In-memory registry of the browsers that currently have the app open."""
from __future__ import annotations

import time

# Closing a tab sends an explicit leave; expiry only covers crashes and lost
# connections. It must exceed the ~60 s timer throttling of hidden tabs.
TTL_S = 75.0

_tabs: dict[str, tuple[str, float]] = {}  # tab_id -> (visitor_id, last_seen)


def _online() -> int:
    cutoff = time.monotonic() - TTL_S
    for tab_id in [tab_id for tab_id, (_, seen) in _tabs.items() if seen < cutoff]:
        del _tabs[tab_id]
    return len({visitor_id for visitor_id, _ in _tabs.values()})


def heartbeat(visitor_id: str, tab_id: str) -> int:
    _tabs[tab_id] = (visitor_id, time.monotonic())
    return _online()


def leave(tab_id: str) -> int:
    _tabs.pop(tab_id, None)
    return _online()

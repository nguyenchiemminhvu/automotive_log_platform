"""Client for OpenAI-compatible chat completion servers."""
from __future__ import annotations

import json
import ssl
from typing import Any, AsyncIterator
from urllib.parse import urlsplit, urlunsplit

import httpx

from .web import check_url

_REASONING_KEYS = ("reasoning_content", "reasoning", "thinking")


def normalize_base_url(value: str) -> str:
    """Accept ``host:port``, a base URL, or a full chat completions URL."""
    value = value.strip().rstrip("/")
    if not value:
        raise ValueError("Enter the endpoint address")
    parsed = urlsplit(value if "://" in value else f"http://{value}")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("The endpoint must be host:port or an http(s) URL")
    if parsed.username or parsed.password:
        raise ValueError("Put the key in the API key field, not in the endpoint address")
    parsed.port  # Raises ValueError when out of range.
    path = parsed.path.removesuffix("/chat/completions").rstrip("/") or "/v1"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _headers(api_key: str) -> dict[str, str]:
    if not api_key:
        return {}
    if not api_key.isascii() or "\r" in api_key or "\n" in api_key:
        raise ValueError("The API key contains characters that cannot be sent")
    return {"authorization": f"Bearer {api_key}"}


def _tls(verify: bool) -> ssl.SSLContext | bool:
    return ssl.create_default_context() if verify else False


def _error_detail(status: int, body: bytes) -> str:
    try:
        error = json.loads(body).get("error", {})
        detail = error.get("message", "") if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError):
        detail = body.decode("utf-8", errors="replace").strip()
    return f"The endpoint returned HTTP {status}" + (f": {detail[:600]}" if detail else "")


def list_models(base_url: str, api_key: str, verify_tls: bool) -> list[str]:
    check_url(base_url)
    with httpx.Client(timeout=20, verify=_tls(verify_tls)) as client:
        response = client.get(f"{base_url}/models", headers=_headers(api_key))
    if response.status_code != 200:
        raise ValueError(_error_detail(response.status_code, response.content))
    try:
        return [str(item["id"]) for item in response.json()["data"] if item.get("id")]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("The endpoint did not return an OpenAI-style model list") from exc


def _text(value: Any) -> str:
    """Flatten the string, object and content-block shapes used by various servers."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_text(item) for item in value)
    if isinstance(value, dict):
        for key in ("text", "content", "thinking", "reasoning"):
            if value.get(key):
                return _text(value[key])
    return ""


def parse_chunk(data: dict[str, Any]) -> list[tuple[str, str]]:
    """``[(kind, text)]`` from a streaming delta or a complete response body."""
    error = data.get("error")
    if error:
        raise ValueError(f"Model error: {error.get('message', error) if isinstance(error, dict) else error}")
    choices = data.get("choices")
    if not choices:
        return []
    choice = choices[0]
    message = choice.get("delta") or choice.get("message") or {}
    parts = []
    reasoning = next((_text(message[key]) for key in _REASONING_KEYS if message.get(key)), "")
    if reasoning:
        parts.append(("reasoning", reasoning))
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            kind = "reasoning" if isinstance(block, dict) and block.get("type") in ("thinking", "reasoning") else "content"
            if _text(block):
                parts.append((kind, _text(block)))
    elif content:
        parts.append(("content", _text(content)))
    if choice.get("finish_reason") == "length":
        parts.append(("truncated", ""))
    return parts


class ThinkSplitter:
    """Move a leading ``<think>…</think>`` block, possibly split across chunks, to reasoning."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.state = "start"
        self.buffer = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        self.buffer += text
        out: list[tuple[str, str]] = []
        if self.state == "start":
            head = self.buffer.lstrip()
            if head.startswith(self.OPEN):
                self.state, self.buffer = "think", head[len(self.OPEN):]
            elif self.OPEN.startswith(head):
                return out
            else:
                self.state = "content"
        if self.state == "think":
            end = self.buffer.find(self.CLOSE)
            if end < 0:
                # Hold back what could be the start of the closing tag.
                keep = len(self.CLOSE) - 1
                ready, self.buffer = self.buffer[:-keep], self.buffer[-keep:]
                return [("reasoning", ready)] if ready else out
            if end:
                out.append(("reasoning", self.buffer[:end]))
            self.state, self.buffer = "content", self.buffer[end + len(self.CLOSE):].lstrip()
        if self.buffer:
            out.append(("content", self.buffer))
            self.buffer = ""
        return out

    def flush(self) -> list[tuple[str, str]]:
        rest, self.buffer = self.buffer, ""
        return [("reasoning" if self.state == "think" else "content", rest)] if rest else []


async def stream_chat(
    base_url: str, api_key: str, verify_tls: bool, timeout: int, payload: dict[str, Any],
) -> AsyncIterator[tuple[str, str]]:
    """Yield ``("content" | "reasoning" | "truncated", text)`` as the model answers."""
    splitter = ThinkSplitter()

    def route(parts):
        for kind, text in parts:
            if kind == "content":
                yield from splitter.feed(text)
            else:
                yield kind, text

    # Redirects are not followed so the API key never reaches another host.
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=20), verify=_tls(verify_tls)) as client:
        async with client.stream("POST", f"{base_url}/chat/completions", headers=_headers(api_key), json=payload) as response:
            if response.status_code != 200:
                raise ValueError(_error_detail(response.status_code, await response.aread()))
            if "application/json" in response.headers.get("content-type", ""):
                for item in route(parse_chunk(json.loads(await response.aread()))):
                    yield item
            else:
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    for item in route(parse_chunk(chunk)):
                        yield item
    for item in splitter.flush():
        yield item

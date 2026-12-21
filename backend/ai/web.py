"""Guarded outbound HTTP: destination policy and linked-page retrieval.

The server fetches addresses typed by users, so every hop is validated and a
credential is only ever sent to the origin it was entered for.
"""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
from html.parser import HTMLParser
from typing import Any
from urllib.parse import SplitResult, urljoin, urlsplit

import httpx

from .. import config

MAX_URLS = 10
MAX_REDIRECTS = 5
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024
MAX_PAGE_CHARS = 12_000
MAX_TOTAL_CHARS = 40_000
FETCH_TIMEOUT = 30
CRAWL_TIMEOUT = 60

_USER_AGENT = "Tracebay-AI-Insight/1.0"
_ACCEPT = "text/html,application/xhtml+xml,application/json,application/xml;q=0.9,text/*;q=0.8"
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
# Cloud metadata services that live outside the link-local range.
_METADATA = {ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("100.100.100.200")}
_TEXT_TYPES = {"application/json", "application/xml", "application/xhtml+xml"}
_SKIP_TAGS = {"head", "iframe", "noscript", "script", "style", "svg", "template"}
_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption", "footer",
    "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}


def _host_allowed(host: str) -> bool:
    return not config.AI_ALLOWED_HOSTS or any(
        host.endswith(rule[1:]) if rule.startswith("*.") else host == rule
        for rule in config.AI_ALLOWED_HOSTS
    )


def check_url(url: str) -> SplitResult:
    """Raise ``ValueError`` unless the server may connect to ``url``.

    Intranet addresses are allowed (that is where team tools and local models
    live). Loopback, link-local and cloud metadata destinations are not.
    """
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// addresses are supported")
    if parsed.username or parsed.password:
        raise ValueError("Enter credentials in the authentication fields, not in the address")
    host = (parsed.hostname or "").rstrip(".")
    if not host:
        raise ValueError("The address has no host name")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not _host_allowed(host):
        raise ValueError(f"{host} is not in the server's AI_ALLOWED_HOSTS list")
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Cannot resolve {host}: {exc}") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback and config.AI_ALLOW_LOOPBACK:
            continue
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved or ip in _METADATA:
            hint = " (set AI_ALLOW_LOOPBACK=1 on the server to allow it)" if ip.is_loopback else ""
            raise ValueError(f"Blocked destination {host} ({ip}){hint}")
    return parsed


def auth_headers(auth: dict[str, str] | None) -> dict[str, str]:
    """Request headers for one credential; keys are lower-case."""
    kind = (auth or {}).get("type") or "none"
    if kind == "none":
        return {}
    secret = auth.get("secret", "")
    username = auth.get("username", "")
    header = auth.get("header", "")
    if not secret:
        raise ValueError("Enter the token, password or cookie for this link")
    if any(char in value for value in (secret, username, header) for char in "\r\n\0"):
        raise ValueError("Credentials must not contain line breaks")
    if not (secret + header).isascii():
        raise ValueError("Tokens, cookies and header names must be plain ASCII")
    if kind == "bearer":
        return {"authorization": f"Bearer {secret}"}
    if kind == "basic":
        if not username or ":" in username:
            raise ValueError("Basic authentication needs a user name without ':'")
        return {"authorization": "Basic " + base64.b64encode(f"{username}:{secret}".encode()).decode("ascii")}
    if kind == "cookie":
        return {"cookie": secret}
    if kind == "header" and _HEADER_NAME.match(header):
        return {header.lower(): secret}
    raise ValueError("Custom header authentication needs a valid header name")


def may_send_auth(origin: str, url: str) -> bool:
    """True for the same origin, or its plain-HTTP to HTTPS upgrade."""
    first, second = urlsplit(origin), urlsplit(url)
    if first.hostname != second.hostname:
        return False
    default = {"http": 80, "https": 443}
    first_port, second_port = first.port or default.get(first.scheme), second.port or default.get(second.scheme)
    if (first.scheme, first_port) == (second.scheme, second_port):
        return True
    return (first.scheme, first_port, second.scheme, second_port) == ("http", 80, "https", 443)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "body":
            self.skip = 0  # HTML allows omitting </head>.
        if tag in _SKIP_TAGS:
            self.skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag) -> None:
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data) -> None:
        if not self.skip and data.strip():
            self.parts.append(data.strip() + " ")


def to_text(body: str, content_type: str) -> str:
    if content_type == "application/json":
        try:
            return json.dumps(json.loads(body), indent=1, ensure_ascii=False)
        except ValueError:
            return body.strip()
    if "html" not in content_type and "xml" not in content_type:
        return body.strip()
    parser = _TextExtractor()
    parser.feed(body)
    lines = (line.strip() for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def _open(url: str, headers: dict[str, str]) -> tuple[str, str, bytes, str]:
    """GET with manually followed redirects: ``(final_url, content_type, body, encoding)``."""
    current = url
    with httpx.Client(timeout=FETCH_TIMEOUT, follow_redirects=False, verify=ssl.create_default_context()) as client:
        for _ in range(MAX_REDIRECTS + 1):
            check_url(current)
            sent = {"user-agent": _USER_AGENT, "accept": _ACCEPT}
            if may_send_auth(url, current):
                sent.update(headers)
            with client.stream("GET", current, headers=sent) as response:
                if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
                    current = urljoin(current, response.headers["location"])
                    continue
                if response.status_code >= 400:
                    hint = " Check the credentials for this link." if response.status_code in (401, 403) else ""
                    raise ValueError(f"HTTP {response.status_code}.{hint}")
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if content_type and content_type not in _TEXT_TYPES and not content_type.startswith("text/"):
                    raise ValueError(f"Unsupported content type: {content_type}")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_DOWNLOAD_BYTES:
                        raise ValueError(f"Page is larger than {MAX_DOWNLOAD_BYTES // 1024 // 1024} MiB")
                return current, content_type, bytes(body), response.charset_encoding or "utf-8"
    raise ValueError("Too many redirects")


def _fetch_static(url: str, headers: dict[str, str]) -> str:
    _, content_type, body, encoding = _open(url, headers)
    try:
        decoded = body.decode(encoding, errors="replace")
    except LookupError:
        decoded = body.decode("utf-8", errors="replace")
    return to_text(decoded, content_type)


def dynamic_available() -> bool:
    return importlib.util.find_spec("crawl4ai") is not None


async def _crawl(url: str, headers: dict[str, str]) -> str:
    os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig

    # Resolve redirects up front: a browser does not expose them to the request guard.
    try:
        target = (await asyncio.to_thread(_open, url, headers))[0]
    except (ValueError, httpx.HTTPError):
        target = url
    await asyncio.to_thread(check_url, target)

    async def guard(route) -> None:
        request = route.request
        current = request.url
        try:
            for _ in range(MAX_REDIRECTS + 1):
                await asyncio.to_thread(check_url, current)
                sent = dict(request.headers)
                if may_send_auth(url, current):
                    sent.update(headers)
                response = await route.fetch(url=current, headers=sent, max_redirects=0)
                location = response.headers.get("location")
                if response.status not in (301, 302, 303, 307, 308) or not location:
                    await route.fulfill(response=response)
                    return
                current = urljoin(current, location)
            await route.abort()
        except Exception:  # A blocked or failed subresource must not stall the page.
            try:
                await route.abort()
            except Exception:
                pass

    async def close_socket(socket_route) -> None:
        await socket_route.close()

    async def on_context(page, context, **_):
        await context.route(re.compile(r"^https?://"), guard)
        if hasattr(context, "route_web_socket"):
            await context.route_web_socket(re.compile(r".*"), close_socket)
        return page

    async with AsyncWebCrawler(config=BrowserConfig(headless=True, verbose=False)) as crawler:
        crawler.crawler_strategy.set_hook("on_page_context_created", on_context)
        result = await asyncio.wait_for(
            crawler.arun(url=target, config=CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS, page_timeout=30_000, wait_until="networkidle",
                delay_before_return_html=1.0, word_count_threshold=0, verbose=False,
            )),
            CRAWL_TIMEOUT,
        )
    if (result.status_code or 200) >= 400:
        raise ValueError(f"HTTP {result.status_code}")
    markdown = result.markdown
    text = str(getattr(markdown, "raw_markdown", None) or markdown or "").strip()
    # crawl4ai flags very small pages as "anti-bot" blocks, which is common for intranet tools.
    # The user can preview the text, so keep whatever was rendered.
    flagged = "anti-bot" in (result.error_message or "")
    if not result.success and not (flagged and text):
        raise ValueError(result.error_message or "The page could not be rendered")
    return text


def _fetch_dynamic(url: str, headers: dict[str, str]) -> str:
    if not dynamic_available():
        raise ValueError("crawl4ai is not installed on the server")
    # Playwright needs subprocess support, which the selector loop on Windows lacks.
    loop_factory = asyncio.ProactorEventLoop if sys.platform == "win32" else None
    return asyncio.run(_crawl(url, headers), loop_factory=loop_factory)


def fetch_sources(items: list[dict[str, Any]], dynamic: bool) -> list[dict[str, Any]]:
    """Fetch ``[{url, auth}]`` independently; failures are reported per address."""
    results = []
    remaining = MAX_TOTAL_CHARS
    for item in items[:MAX_URLS]:
        url = item["url"].strip()
        try:
            headers = auth_headers(item.get("auth"))
            check_url(url)
            text = (_fetch_dynamic if dynamic else _fetch_static)(url, headers)
            if not text:
                raise ValueError("No readable text. Try rendering JavaScript pages.")
            if not remaining:
                raise ValueError("Skipped: the linked-page size limit is already used up")
            limit = min(MAX_PAGE_CHARS, remaining)
            if len(text) > limit:
                text = text[:limit] + "\n[Content truncated]"
            remaining = max(0, remaining - len(text))
            results.append({"url": url, "ok": True, "content": text, "error": ""})
        except Exception as exc:  # Third-party pages and browsers fail in many ways.
            error = (str(exc) or type(exc).__name__)[:500]
            results.append({"url": url, "ok": False, "content": "", "error": error})
    return results

"""Client for the self-hosted Firecrawl: one page per call, polite and explicit about failures.

Facts this client encodes (docs/phase0.md):
  * no API key is sent;
  * the plain HTTP engine (fastMode) is the default for every site;
  * a block page can arrive as "success, status 200", so the body is inspected too;
  * at most one request every `min_interval` seconds per target domain.
"""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

BLOCK_MARKERS = ("errors.edgesuite.net", "<title>access denied</title>")


class BlockedError(Exception):
    """The site refused the request (WAF block page or HTTP 403)."""


class FirecrawlUnavailable(Exception):
    """Firecrawl itself did not answer (outage, ingress error); nothing reached the site."""


def is_block_page(raw_html: str) -> bool:
    return len(raw_html) < 2000 and any(marker in raw_html.lower() for marker in BLOCK_MARKERS)


@dataclass
class ScrapeResult:
    url: str
    ok: bool
    status: int | None = None
    final_url: str | None = None
    content_type: str | None = None
    raw_html: str = ""
    markdown: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    @classmethod
    def from_response(cls, url: str, payload: dict) -> "ScrapeResult":
        data = payload.get("data") or {}
        meta = data.get("metadata") or {}
        return cls(
            url=url,
            ok=bool(payload.get("success")),
            status=meta.get("statusCode"),
            final_url=meta.get("url"),
            content_type=meta.get("contentType"),
            raw_html=data.get("rawHtml") or "",
            markdown=data.get("markdown") or "",
            metadata=meta,
            error=None if payload.get("success") else str(payload.get("error") or payload.get("code") or "unknown error"),
        )

    @property
    def blocked(self) -> bool:
        return self.status == 403 or is_block_page(self.raw_html)

    @property
    def text(self) -> str:
        """Body of a text or XML resource, without the markup a browser engine wraps around it."""
        raw = self.raw_html
        marker = 'id="webkit-xml-viewer-source-xml">'
        if marker in raw:  # Chrome's XML viewer: the source sits in a hidden div
            return raw.split(marker, 1)[1].split("</div>", 1)[0]
        if not re.search(r"<(urlset|sitemapindex|rss)\b", raw):
            pre = re.search(r"<pre[^>]*>(.*?)</pre>", raw, re.S)
            if pre:  # plain text shown by a browser
                return html.unescape(pre.group(1))
        return raw


class FirecrawlClient:
    def __init__(
        self,
        base_url: str,
        default_options: dict[str, Any] | None = None,
        min_interval: float = 2.0,
        retries: int = 5,
        timeout: float = 180.0,
        transport: httpx.BaseTransport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.default_options = default_options or {}
        self.min_interval = min_interval
        self.retries = retries
        self._http = httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0), transport=transport)
        self._monotonic, self._sleep = monotonic, sleep
        self._last_request: dict[str, float] = {}

    def healthy(self) -> bool:
        try:
            return self._http.get(self.base_url + "/").status_code == 200
        except httpx.TransportError:
            return False

    def _wait_turn(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None:
            delay = self.min_interval - (self._monotonic() - last)
            if delay > 0:
                self._sleep(delay)

    def scrape(self, url: str, formats: tuple[str, ...] = ("rawHtml",), **options: Any) -> ScrapeResult:
        """Fetch one URL. Raises BlockedError or FirecrawlUnavailable; other failures come back as ok=False."""
        host = urlsplit(url).netloc
        body = {"url": url, "formats": list(formats), **self.default_options, **options}
        last_error = "no attempt made"
        for attempt in range(1, self.retries + 1):
            self._wait_turn(host)
            try:
                response = self._http.post(self.base_url + "/v2/scrape", json=body)
            except httpx.TransportError as exc:
                last_error = repr(exc)
            else:
                payload = None
                if response.status_code not in (502, 503, 504):
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None
                if isinstance(payload, dict):
                    self._last_request[host] = self._monotonic()
                    result = ScrapeResult.from_response(url, payload)
                    if result.blocked:
                        raise BlockedError(f"{host} refused {url}")
                    return result
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
            if attempt < self.retries:
                self._sleep(min(15.0 * attempt, 60.0))
        raise FirecrawlUnavailable(last_error)


class RateLimited(Exception):
    """HTTP 429. `retry_after` (seconds) is known only when Firecrawl itself sent a Retry-After header;
    Firecrawl does not pass on the target site's response headers."""

    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__(f"rate limited (retry after {retry_after})")
        self.retry_after = retry_after


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        from datetime import datetime, timezone
        from email.utils import parsedate_to_datetime

        try:
            return max((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds(), 0.0)
        except (TypeError, ValueError):
            return None


class AsyncFirecrawl:
    """One request per call, no waiting and no retries: pacing and retries belong to the queue."""

    def __init__(self, base_url: str, timeout: float = 120.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0), transport=transport)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def healthy(self) -> bool:
        try:
            return (await self._http.get(self.base_url + "/")).status_code == 200
        except httpx.HTTPError:
            return False

    async def scrape(self, url: str, formats: tuple[str, ...] = ("rawHtml",), **options: Any) -> ScrapeResult:
        body = {"url": url, "formats": list(formats), **options}
        try:
            response = await self._http.post(self.base_url + "/v2/scrape", json=body)
        except httpx.TimeoutException as exc:
            return ScrapeResult(url=url, ok=False, error=f"timeout waiting for Firecrawl: {exc!r}")
        except httpx.TransportError as exc:
            raise FirecrawlUnavailable(repr(exc)) from exc
        if response.status_code == 429:
            raise RateLimited(_retry_after_seconds(response.headers.get("Retry-After")))
        if response.status_code in (502, 503, 504):
            raise FirecrawlUnavailable(f"HTTP {response.status_code}: {response.text[:200]}")
        try:
            payload = response.json()
        except ValueError:
            raise FirecrawlUnavailable(f"HTTP {response.status_code}: not JSON") from None
        result = ScrapeResult.from_response(url, payload)
        if result.blocked:
            raise BlockedError(f"{urlsplit(url).netloc} refused {url}")
        if result.status == 429:
            raise RateLimited(None)
        return result

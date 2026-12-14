import json

import httpx
import pytest

from cwc.firecrawl_client import BlockedError, FirecrawlClient, FirecrawlUnavailable, ScrapeResult

OPTIONS = {"fastMode": True, "headers": {"Accept-Language": "en-US,en;q=0.9"}}


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(handler, clock=None, **kwargs):
    clock = clock or Clock()
    return FirecrawlClient(
        "http://firecrawl.test", default_options=OPTIONS, min_interval=2.0,
        transport=httpx.MockTransport(handler), monotonic=clock.monotonic, sleep=clock.sleep, **kwargs,
    )


def ok(html="<html><body>" + "content " * 400 + "</body></html>", status=200, url=None):
    def handler(request):
        body = json.loads(request.content)
        return httpx.Response(200, json={"success": True, "data": {
            "rawHtml": html, "metadata": {"statusCode": status, "url": url or body["url"], "contentType": "text/html"}}})
    return handler


def test_request_uses_plain_engine_and_sends_no_api_key():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return ok()(request)

    make_client(handler).scrape("https://www.veeam.com/a")
    assert seen["path"] == "/v2/scrape"
    assert seen["auth"] is None
    assert seen["body"]["fastMode"] is True
    assert seen["body"]["headers"] == {"Accept-Language": "en-US,en;q=0.9"}
    assert seen["body"]["formats"] == ["rawHtml"]
    assert "maxAge" not in seen["body"] and "location" not in seen["body"]


def test_second_request_to_same_domain_waits_two_seconds():
    clock = Clock()
    client = make_client(ok(), clock)
    client.scrape("https://www.veeam.com/a")
    client.scrape("https://www.veeam.com/b")
    assert clock.sleeps == [2.0]


def test_other_domain_does_not_wait():
    clock = Clock()
    client = make_client(ok(), clock)
    client.scrape("https://www.veeam.com/a")
    client.scrape("https://www.rubrik.com/a")
    assert clock.sleeps == []


def test_result_carries_status_final_url_and_text():
    result = make_client(ok(html="User-agent: *\n", url="https://www.veeam.com/final")).scrape("https://www.veeam.com/a")
    assert isinstance(result, ScrapeResult)
    assert (result.status, result.final_url, result.text) == (200, "https://www.veeam.com/final", "User-agent: *\n")


def test_akamai_block_page_reported_as_200_raises_blocked():
    page = '<html><head>\n<title>Access Denied</title></head><body>https://errors.edgesuite.net/18.x</body></html>'
    with pytest.raises(BlockedError):
        make_client(ok(html=page)).scrape("https://www.rubrik.com/robots.txt")


def test_real_403_raises_blocked():
    with pytest.raises(BlockedError):
        make_client(ok(html="<html>Forbidden</html>", status=403)).scrape("https://www.rubrik.com/x")


def test_firecrawl_outage_is_retried_then_reported():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, text="no available server")

    with pytest.raises(FirecrawlUnavailable):
        make_client(handler, retries=3).scrape("https://www.veeam.com/a")
    assert len(calls) == 3


def test_firecrawl_error_response_becomes_failed_result():
    def handler(request):
        return httpx.Response(500, json={"success": False, "code": "SCRAPE_ALL_ENGINES_FAILED", "error": "All scraping engines failed"})

    result = make_client(handler).scrape("https://www.veeam.com/a")
    assert not result.ok and "engines failed" in result.error


# ---- async client used by the scrape queue ---------------------------------------------------

import asyncio  # noqa: E402

from cwc.firecrawl_client import AsyncFirecrawl, RateLimited  # noqa: E402


def ascrape(handler, url="https://www.veeam.com/a", **options):
    async def go():
        client = AsyncFirecrawl("http://firecrawl.test", transport=httpx.MockTransport(handler))
        try:
            return await client.scrape(url, formats=("markdown", "rawHtml"), **options)
        finally:
            await client.aclose()

    return asyncio.run(go())


def test_async_scrape_returns_result_and_sends_no_key():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return ok()(request)

    result = ascrape(handler, fastMode=True)
    assert result.ok and result.status == 200
    assert seen["auth"] is None and seen["body"]["formats"] == ["markdown", "rawHtml"] and seen["body"]["fastMode"] is True


def test_async_firecrawl_429_carries_retry_after_seconds():
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "120"}, json={"success": False, "error": "Rate limit exceeded"})

    with pytest.raises(RateLimited) as caught:
        ascrape(handler)
    assert caught.value.retry_after == 120


def test_async_site_429_is_rate_limited_without_a_known_delay():
    with pytest.raises(RateLimited) as caught:
        ascrape(ok(html="<html>Too many requests</html>", status=429))
    assert caught.value.retry_after is None


def test_async_block_page_and_outage_are_distinct_errors():
    page = "<html><head>\n<title>Access Denied</title></head><body>errors.edgesuite.net</body></html>"
    with pytest.raises(BlockedError):
        ascrape(ok(html=page))
    with pytest.raises(FirecrawlUnavailable):
        ascrape(lambda request: httpx.Response(503, text="no available server"))


def test_async_timeout_is_a_failed_result_not_an_outage():
    def handler(request):
        raise httpx.ReadTimeout("slow page", request=request)

    result = ascrape(handler)
    assert not result.ok and "timeout" in result.error.lower()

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

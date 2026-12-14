"""Offline tests for the Phase 0 probe helpers, run against the saved fixtures."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import phase0_probe as probe  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


def test_robots_wildcards_follow_rfc9309():
    robots = probe.Robots((FIX / "veeam" / "robots.txt").read_text())
    base = "https://www.veeam.com"
    assert robots.can_fetch("*", base + "/products/veeam-data-platform")
    assert robots.can_fetch("*", base + "/blog/microsoft-365-data-readiness.html")
    assert not robots.can_fetch("*", base + "/message.html")
    assert not robots.can_fetch("*", base + "/de/message.html")  # /*/message.html
    assert not robots.can_fetch("*", base + "/request-a-demo-form.html")  # /*-form.html
    assert not robots.can_fetch("*", base + "/blog/tag/backup/")  # /blog/*tag/
    assert not robots.can_fetch("*", base + "/blog/?s=ransomware")  # /blog/*?s=
    assert not robots.can_fetch("FirecrawlAgent", base + "/pdf/whitepaper.pdf")  # falls back to *


def test_robots_longest_match_and_allow_tie():
    robots = probe.Robots("User-agent: *\nDisallow: /a/\nAllow: /a/b/\nDisallow: /x$\n")
    assert not robots.can_fetch("*", "https://h/a/c")
    assert robots.can_fetch("*", "https://h/a/b/c")
    assert not robots.can_fetch("*", "https://h/x")
    assert robots.can_fetch("*", "https://h/xy")


def test_block_page_is_detected_even_with_status_200():
    response = {
        "success": True,
        "data": {
            "rawHtml": "<html><head>\n<title>Access Denied</title>\n</head><body>\n<h1>Access Denied</h1>"
            "<p>https://errors.edgesuite.net/18.ccdfdd17.1797260227.fe3a0622</p></body></html>",
            "metadata": {"statusCode": 200},
        },
    }
    assert probe.is_block_page(response)
    assert not probe.is_block_page(json.loads((FIX / "veeam" / "robots.json").read_text()))


def test_plain_text_is_unwrapped_from_chrome_pre():
    text = probe.raw_text(json.loads((FIX / "veeam" / "robots.json").read_text()))
    assert text.startswith("User-agent: *")
    assert "Sitemap: https://www.veeam.com/sitemap.xml" in text


@pytest.mark.parametrize(
    ("name", "count"),
    [("sitemap-sitemap-xml", 4255), ("sitemap-blog-post-sitemap3-xml", 653)],
)
def test_sitemaps_parse_through_chrome_xml_viewer(name, count):
    response = json.loads(probe.read_fixture(FIX / "veeam" / f"{name}.json.gz"))
    parsed = probe.parse_sitemap(probe.raw_text(response))
    assert parsed["kind"] == "urlset"
    assert len(parsed["entries"]) == count
    assert all(e["loc"].startswith("https://www.veeam.com/") and e["lastmod"] for e in parsed["entries"])


def test_blog_sitemap_carries_hreflang():
    response = json.loads(probe.read_fixture(FIX / "veeam" / "sitemap-blog-post-sitemap3-xml.json.gz"))
    entries = probe.parse_sitemap(probe.raw_text(response))["entries"]
    assert any("en" in e["hreflang"] for e in entries)
    assert any(e["hreflang"] == ["ja"] for e in entries)

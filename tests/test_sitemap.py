from datetime import datetime, timezone

from conftest import load_response

from cwc.discovery.sitemap import parse_sitemap
from cwc.firecrawl_client import ScrapeResult


def parsed(site, name, url="https://example.test/sitemap.xml"):
    return parse_sitemap(ScrapeResult.from_response(url, load_response(site, name)).text)


def test_urlset_with_lastmod_from_plain_engine():
    sm = parsed("cohesity", "sitemap-sitemap-us-xml")
    assert sm.kind == "urlset"
    assert len(sm.entries) == 2272
    first = sm.entries[0]
    assert first.loc.startswith("https://www.cohesity.com/")
    assert isinstance(first.lastmod, datetime) and first.lastmod.tzinfo is not None


def test_sitemap_index_lists_children():
    sm = parsed("cohesity", "sitemap-sitemap-xml")
    assert sm.kind == "sitemapindex"
    assert "https://www.cohesity.com/sitemap.us.xml" in [e.loc for e in sm.entries]


def test_xml_wrapped_by_chrome_viewer_is_not_counted_twice():
    sm = parsed("veeam", "sitemap-sitemap-xml")
    assert len(sm.entries) == 4255


def test_hreflang_alternates_are_read():
    sm = parsed("veeam", "sitemap-blog-post-sitemap3-xml")
    by_loc = {e.loc: e for e in sm.entries}
    post = by_loc["https://www.veeam.com/blog/veeam-vanguard-2027-applications.html"]
    assert "en" in post.hreflang
    assert post.lastmod == datetime(2026, 12, 14, 7, 0, tzinfo=timezone.utc)
    assert any(e.hreflang == ("ja",) for e in sm.entries)


def test_entries_without_lastmod_are_kept():
    sm = parsed("rubrik", "sitemap-sitemap-xml")
    assert len(sm.entries) == 2753
    assert sum(1 for e in sm.entries if e.lastmod is None) == 19


def test_garbage_is_reported_as_other():
    assert parse_sitemap("<html><body>Access Denied</body></html>").kind == "other"

from pathlib import Path

from cwc.robots import Robots

FIX = Path(__file__).resolve().parent / "fixtures"


def test_veeam_wildcard_rules_are_enforced():
    robots = Robots((FIX / "veeam" / "robots.txt").read_text())
    base = "https://www.veeam.com"
    assert robots.allows(base + "/products/veeam-data-platform")
    assert robots.allows(base + "/blog/microsoft-365-data-readiness.html")
    assert not robots.allows(base + "/message.html")
    assert not robots.allows(base + "/de/message.html")
    assert not robots.allows(base + "/request-a-demo-form.html")
    assert not robots.allows(base + "/blog/tag/backup/")
    assert not robots.allows(base + "/blog/?s=ransomware")


def test_longest_rule_wins_and_allow_wins_a_tie():
    robots = Robots("User-agent: *\nDisallow: /a/\nAllow: /a/b/\nDisallow: /x$\n")
    assert not robots.allows("https://h/a/c")
    assert robots.allows("https://h/a/b/c")
    assert not robots.allows("https://h/x")
    assert robots.allows("https://h/xy")


def test_rubrik_allows_cxo_and_blocks_api():
    robots = Robots((FIX / "rubrik" / "robots.txt").read_text())
    assert robots.allows("https://www.rubrik.com/cxo/experiences")
    assert not robots.allows("https://www.rubrik.com/api/posts")
    assert robots.sitemaps[0] == "https://www.rubrik.com/sitemap.xml"


def test_crawl_delay_is_read_for_the_matching_group():
    robots = Robots((FIX / "commvault" / "robots.txt").read_text())
    assert robots.crawl_delay() == 5
    assert robots.allows("https://www.commvault.com/blogs/some-post")
    assert not robots.allows("https://www.commvault.com/files/paper.pdf")
    assert Robots((FIX / "veeam" / "robots.txt").read_text()).crawl_delay() is None


def test_text_that_is_not_a_robots_file_is_rejected():
    assert not Robots.looks_like_robots("<html><title>Access Denied</title></html>")
    assert Robots.looks_like_robots("User-agent: *\nDisallow:\n")

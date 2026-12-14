"""Discovery end to end against the saved Firecrawl responses, into a throwaway SQLite database."""

from datetime import date

import pytest
from conftest import ReplayFirecrawl, make_test_engine
from sqlalchemy import func, select

from cwc.config import load_site
from cwc.db import create_all, make_engine, session_factory
from cwc.discovery.run import discover_site, start_run
from cwc.firecrawl_client import ScrapeResult
from cwc.models import Run, Url, Vendor

TODAY = date(2026, 12, 14)


@pytest.fixture
def session(tmp_path):
    engine = make_test_engine(tmp_path)
    with session_factory(engine)() as s:
        yield s


def counts(session, vendor_slug):
    rows = session.execute(
        select(Url.decision, func.count()).join(Vendor).where(Vendor.slug == vendor_slug).group_by(Url.decision)
    ).all()
    return dict(rows)


def run_discovery(session, slug, client=None, today=TODAY):
    run = start_run(session, kind="discover", today=today)
    stats = discover_site(session, load_site(slug), client or ReplayFirecrawl(), run)
    session.commit()
    return run, stats


def test_window_is_the_six_months_before_the_run_date(session):
    run = start_run(session, kind="discover", today=TODAY)
    assert (run.window_start, run.window_end) == (date(2026, 6, 14), date(2026, 12, 14))


def test_sqlite_runs_in_wal_mode(session):
    if session.bind.dialect.name != "sqlite":
        pytest.skip("SQLite only")
    assert session.connection().exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"


def test_cohesity_inventory_is_stored_with_decisions(session):
    run, stats = run_discovery(session, "cohesity")
    total = session.scalar(select(func.count()).select_from(Url))
    assert total == 2272
    by_decision = counts(session, "cohesity")
    assert by_decision["include"] + by_decision["exclude"] == 2272
    post = session.scalar(select(Url).where(Url.url == "https://www.cohesity.com/blogs/introducing-cohesity-photon/"))
    assert (post.decision, post.page_type, post.source, post.lang_guess) == ("include", "blog", "sitemap", "en")
    assert post.url_norm == "https://www.cohesity.com/blogs/introducing-cohesity-photon"
    assert post.sitemap_lastmod.date() == date(2026, 12, 8)
    assert (post.first_seen_run, post.last_seen_run) == (run.id, run.id)
    form = session.scalar(select(Url).where(Url.url.like("%/forms/webinar/%")))
    assert (form.decision, form.exclude_reason) == ("exclude", "login_or_form")
    assert stats.fetched_sitemaps == 1 and stats.urls_seen == 2272


def test_robots_is_read_before_any_sitemap(session):
    client = ReplayFirecrawl()
    run_discovery(session, "rubrik", client)
    assert client.requested[0] == "https://www.rubrik.com/robots.txt"
    assert set(client.requested[1:]) == {"https://www.rubrik.com/sitemap.xml", "https://www.rubrik.com/sitemap-eds.xml"}


def test_rubrik_urls_from_two_sitemaps_are_deduplicated(session):
    run_discovery(session, "rubrik")
    total = session.scalar(select(func.count()).select_from(Url))
    assert total == 2753 + 122 - 84
    dated = session.scalar(select(Url).where(Url.url.like("%/blog/technology/26/11/when-microsoft-365%")))
    assert (dated.published_at, dated.date_source) == (date(2026, 11, 1), "url_path")


def test_veeam_follows_only_post_sitemaps_from_the_blog_index(session):
    client = ReplayFirecrawl()
    run_discovery(session, "veeam", client)
    fetched = [u for u in client.requested if "/blog/" in u]
    assert "https://www.veeam.com/blog/sitemap_index.xml" in fetched
    assert sum("post-sitemap" in u for u in fetched) == 3
    assert not any("author-sitemap" in u for u in fetched)
    japanese = session.scalar(select(Url).where(Url.url.like("https://www.veeam.com/blog/jp/%")))
    assert (japanese.decision, japanese.exclude_reason, japanese.lang_guess) == ("exclude", "language", "jp")
    assert session.scalar(select(func.count()).select_from(Url).where(Url.exclude_reason == "kb")) == 1377  # 1,376 articles and the KB index page


def test_commvault_follows_only_the_us_english_sitemaps(session):
    client = ReplayFirecrawl()
    _, stats = run_discovery(session, "commvault", client)
    fetched = client.requested[2:]
    assert client.requested[:2] == ["https://www.commvault.com/robots.txt", "https://www.commvault.com/wp-sitemap.xml"]
    assert len(fetched) == 21 and not any("cvlt-person" in u or "-fr-fr-" in u or "-en-gb-" in u for u in fetched)
    assert stats.errors == []
    included = session.scalars(select(Url.url).where(Url.decision == "include")).all()
    assert 2000 < len(included) < 3400
    assert not any("/bios/" in u or "/en-gb/" in u or "/fr-fr/" in u or "/legal/" in u or "/trials/" in u for u in included)
    blog = session.scalar(select(func.count()).select_from(Url).where(Url.decision == "include", Url.page_type == "blog"))
    assert 100 <= blog <= 171  # 171 posts were modified inside the window


def test_site_asking_for_a_slower_pace_than_configured_is_reported(session):
    slow = ScrapeResult(url="https://www.cohesity.com/robots.txt", ok=True, status=200, raw_html="User-agent: *\nCrawl-delay: 30\nDisallow: /wp-admin/\n")
    _, stats = run_discovery(session, "cohesity", ReplayFirecrawl({"https://www.cohesity.com/robots.txt": slow}))
    assert any("Crawl-delay" in e and "30" in e for e in stats.errors)
    assert session.scalar(select(func.count()).select_from(Url)) == 0  # nothing is requested faster than asked


def test_second_run_adds_nothing_and_updates_last_seen(session):
    first, _ = run_discovery(session, "cohesity")
    second, stats = run_discovery(session, "cohesity")
    assert session.scalar(select(func.count()).select_from(Url)) == 2272
    assert stats.urls_new == 0
    url = session.scalar(select(Url).limit(1))
    assert (url.first_seen_run, url.last_seen_run) == (first.id, second.id)
    assert session.scalar(select(func.count()).select_from(Vendor)) == 1


def test_manual_override_survives_rediscovery(session):
    run_discovery(session, "cohesity")
    form = session.scalar(select(Url).where(Url.url.like("%/forms/webinar/%")))
    form.decision, form.exclude_reason, form.manual_override = "include", None, True
    session.commit()
    run_discovery(session, "cohesity")
    session.refresh(form)
    assert (form.decision, form.manual_override) == ("include", True)


def test_blocked_robots_stops_the_site_and_fails_the_run(session):
    denied = ScrapeResult(
        url="https://www.rubrik.com/robots.txt", ok=True, status=200,
        raw_html="<html><title>Access Denied</title></html>",
    )
    client = ReplayFirecrawl({"https://www.rubrik.com/robots.txt": denied})
    run, stats = run_discovery(session, "rubrik", client)
    assert client.requested == ["https://www.rubrik.com/robots.txt"]
    assert session.scalar(select(func.count()).select_from(Url)) == 0
    assert stats.errors and "robots.txt" in stats.errors[0]


def test_sitemap_disallowed_by_robots_is_not_fetched(session):
    closed = ScrapeResult(url="https://www.cohesity.com/robots.txt", ok=True, status=200,
                          raw_html="User-agent: *\nDisallow: /sitemap\n")
    client = ReplayFirecrawl({"https://www.cohesity.com/robots.txt": closed})
    _, stats = run_discovery(session, "cohesity", client)
    assert client.requested == ["https://www.cohesity.com/robots.txt"]
    assert stats.errors and "disallow" in stats.errors[0].lower()


def test_url_disallowed_by_robots_is_excluded_with_reason(session):
    run_discovery(session, "veeam")
    # Veeam's robots.txt has "Disallow: /*-form-", which catches this press release
    rows = session.scalars(select(Url).where(Url.exclude_reason == "robots")).all()
    assert [r.url.rsplit("/", 1)[1][:35] for r in rows] == ["hitachi-vantara-and-veeam-form-glob"]
    closed = ScrapeResult(url="https://www.cohesity.com/robots.txt", ok=True, status=200,
                          raw_html="User-agent: *\nDisallow: /platform/\n")
    run_discovery(session, "cohesity", ReplayFirecrawl({"https://www.cohesity.com/robots.txt": closed}))
    platform = session.scalar(select(Url).where(Url.url == "https://www.cohesity.com/platform/dataprotect/"))
    assert (platform.decision, platform.exclude_reason) == ("exclude", "robots")


def test_run_records_window_and_finishes(session):
    run, _ = run_discovery(session, "cohesity")
    stored = session.get(Run, run.id)
    assert stored.kind == "discover" and stored.window_start == date(2026, 6, 14)

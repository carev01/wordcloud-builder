"""Phase 5: a new run only scrapes what is new, changed or old; nothing else."""

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import ReplayFirecrawl, make_test_engine
from sqlalchemy import func, select
from test_scraper import T0, FakeClock, ScriptedFirecrawl, good

from cwc import queue
from cwc.config import load_site
from cwc.db import session_factory
from cwc.discovery.run import discover_site, start_run
from cwc.firecrawl_client import ScrapeResult
from cwc.models import Document, FetchJob, Run, Url, Vendor
from cwc.scraper import content_hash, run_scrape


@pytest.fixture
def db(tmp_path):
    factory = session_factory(make_test_engine(tmp_path))
    with factory() as s:
        run = start_run(s, "discover", today=T0.date())
        discover_site(s, load_site("cohesity"), ReplayFirecrawl(), run)
        s.commit()
    return factory


def vendor(session):
    return session.scalar(select(Vendor).where(Vendor.slug == "cohesity"))


def first_collection(db, limit=40, clock=None):
    """Scrape `limit` pages so there are documents fetched at T0."""
    clock = clock or FakeClock()
    with db() as s:
        run = start_run(s, "scrape", today=T0.date())
        queue.enqueue(s, run, vendor_ids=[vendor(s).id], limit_per_vendor=limit, now=clock.now())
        s.commit()
        run_id = run.id
    asyncio.run(run_scrape(db, run_id, [load_site("cohesity")], ScriptedFirecrawl(clock), clock=clock))
    return clock


def plan(db, now, **kwargs):
    """What a new run would queue: {reason: count}, plus the run id."""
    with db() as s:
        run = start_run(s, "scrape", today=now.date())
        queue.enqueue(s, run, vendor_ids=[vendor(s).id], now=now, **kwargs)
        s.commit()
        rows = s.execute(select(FetchJob.reason, func.count()).where(FetchJob.run_id == run.id).group_by(FetchJob.reason)).all()
        return dict(rows), run.id


def only_scraped(db):
    """Limit the inventory to the pages that have a document, so counts are about refresh only."""
    with db() as s:
        have = select(Document.url_id)
        for row in s.scalars(select(Url).where(Url.decision == "include", Url.id.not_in(have))):
            row.decision, row.exclude_reason, row.manual_override = "exclude", "manual", True
        s.commit()


def test_second_run_on_the_same_day_queues_nothing(db):
    clock = first_collection(db)
    only_scraped(db)
    reasons, _ = plan(db, clock.now() + timedelta(hours=2))
    assert reasons == {}


def test_page_never_scraped_is_queued_as_new(db):
    clock = first_collection(db, limit=5)
    reasons, _ = plan(db, clock.now())
    assert set(reasons) == {"new"} and reasons["new"] == 1176 - 5


def test_page_changed_on_the_site_since_it_was_fetched_is_queued(db):
    clock = first_collection(db)
    only_scraped(db)
    with db() as s:
        row = s.scalar(select(Url).join(Document, Document.url_id == Url.id).limit(1))
        row.sitemap_lastmod = clock.now() + timedelta(hours=1)
        s.commit()
    reasons, _ = plan(db, clock.now() + timedelta(hours=2))
    assert reasons == {"changed": 1}


def test_page_older_than_thirty_days_is_queued(db):
    clock = first_collection(db)
    only_scraped(db)
    assert plan(db, clock.now() + timedelta(days=29))[0] == {}
    reasons, _ = plan(db, clock.now() + timedelta(days=31))
    assert reasons == {"aged": 40}


def test_refresh_age_can_differ_by_page_type(db):
    clock = first_collection(db)
    only_scraped(db)
    with db() as s:
        types = dict(s.execute(select(Url.page_type, func.count()).join(Document, Document.url_id == Url.id).group_by(Url.page_type)).all())
    slow = next(iter(types))
    reasons, _ = plan(db, clock.now() + timedelta(days=31), refresh_days=lambda slug, page_type: 365 if page_type == slow else 30)
    assert reasons.get("aged", 0) == 40 - types[slow]


def test_recently_failed_page_is_left_alone_for_a_week_then_retried(db):
    clock = first_collection(db, limit=3)
    only_scraped(db)
    with db() as s:
        gone = Url(vendor_id=vendor(s).id, url="https://www.cohesity.com/gone/", url_norm="https://www.cohesity.com/gone", source="sitemap",
                   decision="include", page_type="other", first_seen_run=1, last_seen_run=1)
        s.add(gone)
        s.flush()
        s.add(FetchJob(url_id=gone.id, run_id=1, state="failed", attempts=1, last_error="HTTP 404", updated_at=clock.now()))
        s.commit()
    assert plan(db, clock.now() + timedelta(days=2))[0] == {}
    assert plan(db, clock.now() + timedelta(days=8))[0] == {"retry": 1}


def test_force_queues_everything(db):
    clock = first_collection(db)
    only_scraped(db)
    reasons, _ = plan(db, clock.now(), force=True)
    assert reasons == {"forced": 40}


def test_page_removed_from_the_site_is_not_queued(db):
    clock = first_collection(db)
    only_scraped(db)
    with db() as s:
        row = s.scalar(select(Url).join(Document, Document.url_id == Url.id).limit(1))
        row.removed_at = clock.now()
        s.commit()
    reasons, _ = plan(db, clock.now() + timedelta(days=31))
    assert reasons == {"aged": 39}


def test_unchanged_page_keeps_its_version_and_gets_a_new_fetch_time(db):
    clock = first_collection(db, limit=3)
    only_scraped(db)
    later = clock.now() + timedelta(days=31)
    _, run_id = plan(db, later)
    clock.t = later
    asyncio.run(run_scrape(db, run_id, [load_site("cohesity")], ScriptedFirecrawl(clock), clock=clock))
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 3
        assert s.scalar(select(func.min(Document.fetched_at))) >= later
    assert plan(db, clock.now() + timedelta(hours=1))[0] == {}  # fresh again


def test_markup_noise_does_not_create_a_new_version():
    a = "# Cyber vaulting\n\nRead [the brief](https://x.test/a?utm=1) today.\n\n![logo](https://x.test/1.png)\n"
    b = "Cyber vaulting\n===\n\nRead [the brief](https://x.test/b?session=9) today.\n\n![logo](https://cdn.test/2.png)\n"
    assert content_hash(a) == content_hash(b)
    assert content_hash(a) != content_hash(a.replace("today", "tomorrow"))
    assert content_hash(a).startswith("v2:")
    assert len(content_hash(a)) == Document.__table__.c.content_hash.type.length  # PostgreSQL enforces the width


def test_document_hashed_the_old_way_is_not_seen_as_changed(db):
    clock = first_collection(db, limit=2)
    only_scraped(db)
    import hashlib

    with db() as s:
        for doc in s.scalars(select(Document)):
            doc.content_hash = hashlib.sha256(doc.markdown.encode()).hexdigest()  # as Phase 2 stored it
        s.commit()
    later = clock.now() + timedelta(days=31)
    _, run_id = plan(db, later)
    clock.t = later
    asyncio.run(run_scrape(db, run_id, [load_site("cohesity")], ScriptedFirecrawl(clock), clock=clock))
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 2
        assert all(h.startswith("v2:") for h in s.scalars(select(Document.content_hash)))


# ---- pages that disappear from a site ------------------------------------------------------


def rediscover(db, client=None, today=None):
    with db() as s:
        run = start_run(s, "discover", today=today or T0.date())
        stats = discover_site(s, load_site("cohesity"), client or ReplayFirecrawl(), run)
        s.commit()
        return stats


def sitemap_without(db, dropped: int) -> ReplayFirecrawl:
    """The saved sitemap minus its last `dropped` URLs."""
    import re

    from conftest import load_response

    payload = load_response("cohesity", "sitemap-sitemap-us-xml")
    xml = payload["data"]["rawHtml"]
    blocks = re.findall(r"<url>.*?</url>", xml, re.S)
    for block in blocks[-dropped:]:
        xml = xml.replace(block, "")
    url = "https://www.cohesity.com/sitemap.us.xml"
    result = ScrapeResult.from_response(url, {**payload, "data": {**payload["data"], "rawHtml": xml}})
    return ReplayFirecrawl({url: result})


def test_url_missing_from_the_sitemap_is_marked_removed_and_kept(db):
    stats = rediscover(db, sitemap_without(db, 10))
    with db() as s:
        removed = s.scalars(select(Url).where(Url.removed_at.is_not(None))).all()
        assert len(removed) == 10 and stats.urls_removed == 10
        assert s.scalar(select(func.count()).select_from(Url)) == 2272  # history kept


def test_url_that_comes_back_is_no_longer_removed(db):
    rediscover(db, sitemap_without(db, 10))
    stats = rediscover(db)
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Url).where(Url.removed_at.is_not(None))) == 0
    assert stats.urls_removed == 0


def test_failed_sitemap_read_removes_nothing(db):
    denied = ScrapeResult(url="https://www.cohesity.com/sitemap.us.xml", ok=True, status=200, raw_html="<html><title>Access Denied</title></html>")
    stats = rediscover(db, ReplayFirecrawl({"https://www.cohesity.com/sitemap.us.xml": denied}))
    assert stats.errors
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Url).where(Url.removed_at.is_not(None))) == 0


def test_sitemap_that_lost_most_of_its_urls_is_not_trusted(db):
    stats = rediscover(db, sitemap_without(db, 1500))
    assert stats.urls_removed == 0 and any("fewer" in e for e in stats.errors)
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Url).where(Url.removed_at.is_not(None))) == 0

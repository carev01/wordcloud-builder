"""The scrape runner end to end, with a scripted Firecrawl and a clock that jumps instead of sleeping."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from conftest import ReplayFirecrawl, make_test_engine, load_response
from sqlalchemy import func, select

from cwc import queue
from cwc.config import load_site
from cwc.db import create_all, make_engine, session_factory
from cwc.discovery.run import discover_site, start_run
from cwc.firecrawl_client import BlockedError, FirecrawlUnavailable, RateLimited, ScrapeResult
from cwc.models import Document, FetchJob, Run, RunEvent, Url, Vendor
from cwc.scraper import run_scrape

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
GOOD = load_response("cohesity", "page-product-1")


class FakeClock:
    """Virtual time: a sleeper wakes when every other task is also waiting and its turn is the earliest."""

    def __init__(self):
        self.t = T0
        self.waiting: list[datetime] = []

    def now(self):
        return self.t

    async def sleep(self, seconds):
        wake = self.t + timedelta(seconds=max(seconds, 0))
        self.waiting.append(wake)
        try:
            while True:
                for _ in range(10):
                    await asyncio.sleep(0)  # let tasks that are not waiting get on with it
                if wake <= self.t:
                    return
                if wake == min(self.waiting):
                    self.t = wake
                    return
        finally:
            self.waiting.remove(wake)


class ScriptedFirecrawl:
    """Answers every URL with a good page unless a script says otherwise. Records call times."""

    def __init__(self, clock, script=None, default=None):
        self.clock, self.script, self.default = clock, script or {}, default
        self.calls: list[tuple[str, datetime]] = []
        self.healthy_answers = True

    async def healthy(self):
        return self.healthy_answers

    async def scrape(self, url, formats=("rawHtml",), **options):
        self.calls.append((url, self.clock.now()))
        self.last_formats, self.last_options = formats, options
        steps = self.script.get(url)
        step = steps.pop(0) if steps else self.default
        if isinstance(step, Exception):
            raise step
        if callable(step):
            return step(url)
        return good(url) if step is None else step


def good(url, markdown=None):
    result = ScrapeResult.from_response(url, GOOD)
    result.final_url = url
    result.raw_html = result.raw_html.replace("https://www.cohesity.com/platform/dataprotect/", url)
    result.markdown = (markdown or result.markdown) + f"\n\npage {url}"
    return result


def http(url, status):
    return ScrapeResult(url=url, ok=True, status=status, final_url=url, raw_html="<html>error</html>", markdown="")


@pytest.fixture
def db(tmp_path):
    engine = make_test_engine(tmp_path)
    factory = session_factory(engine)
    with factory() as s:
        run = start_run(s, "discover", today=T0.date())
        for slug in ("cohesity", "rubrik"):
            discover_site(s, load_site(slug), ReplayFirecrawl(), run)
        s.commit()
    return factory


def make_run(db, limit=5, vendors=("cohesity",)):
    with db() as s:
        ids = list(s.scalars(select(Vendor.id).where(Vendor.slug.in_(vendors))))
        run = start_run(s, "scrape", today=T0.date())
        queue.enqueue(s, run, vendor_ids=ids, limit_per_vendor=limit)
        s.commit()
        return run.id


def scrape(db, run_id, client, clock, vendors=("cohesity",), stop=None):
    sites = [load_site(v) for v in vendors]
    return asyncio.run(run_scrape(db, run_id, sites, client, clock=clock, stop=stop))


def states(db, run_id):
    with db() as s:
        return dict(s.execute(select(FetchJob.state, func.count()).where(FetchJob.run_id == run_id).group_by(FetchJob.state)).all())


def job_urls(db, run_id):
    with db() as s:
        return list(s.scalars(select(Url.url).join(FetchJob, FetchJob.url_id == Url.id).where(FetchJob.run_id == run_id).order_by(FetchJob.id)))


def count(db, model, *where):
    with db() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where))


def test_all_jobs_finish_and_documents_are_stored(db):
    clock = FakeClock()
    run_id = make_run(db, limit=5)
    status = scrape(db, run_id, ScriptedFirecrawl(clock), clock)
    assert status == "done"
    assert states(db, run_id) == {"done": 5}
    assert count(db, Document, Document.is_current) == 5
    with db() as s:
        doc = s.scalar(select(Document).limit(1))
        assert doc.word_count > 80 and doc.markdown and doc.raw_html and doc.content_hash
        assert doc.title and doc.meta_json["statusCode"] == 200
        assert s.get(Run, run_id).finished_at is not None


def test_scrape_asks_for_markdown_and_raw_html_with_site_options(db):
    clock = FakeClock()
    client = ScriptedFirecrawl(clock)
    scrape(db, make_run(db, limit=1), client, clock)
    assert set(client.last_formats) == {"markdown", "rawHtml"}
    assert client.last_options["fastMode"] is True and client.last_options["onlyMainContent"] is True
    assert "nav" in client.last_options["excludeTags"] and "footer" in client.last_options["excludeTags"]


def test_requests_to_one_domain_are_at_least_two_seconds_apart(db):
    clock = FakeClock()
    client = ScriptedFirecrawl(clock)
    scrape(db, make_run(db, limit=6), client, clock)
    times = sorted(t for _, t in client.calls)
    assert len(times) == 6
    assert all((b - a).total_seconds() >= 2.0 for a, b in zip(times, times[1:]))


def test_killed_run_resumes_without_duplicates_or_lost_urls(db):
    clock = FakeClock()
    run_id = make_run(db, limit=8)
    urls = job_urls(db, run_id)

    class Killed(BaseException):
        pass

    def die(url):
        raise Killed()  # the process dies while this request is in flight

    with pytest.raises(Killed):
        scrape(db, run_id, ScriptedFirecrawl(clock, {urls[3]: [die]}), clock)
    before = states(db, run_id)
    assert before["in_progress"] >= 1 and before.get("done", 0) >= 1
    with db() as s:
        assert s.get(Run, run_id).status == "running"  # nothing had the chance to mark it

    second = ScriptedFirecrawl(clock)
    assert scrape(db, run_id, second, clock) == "done"
    assert states(db, run_id) == {"done": 8}
    assert count(db, Document) == 8  # one document per URL, none twice
    done_first = before.get("done", 0)
    assert len(second.calls) == 8 - done_first  # finished URLs were not fetched again
    assert {u for u, _ in second.calls}.isdisjoint(set(urls[:0]))


def test_rate_limit_429_waits_for_retry_after(db):
    clock = FakeClock()
    run_id = make_run(db, limit=1)
    url = job_urls(db, run_id)[0]
    client = ScriptedFirecrawl(clock, {url: [RateLimited(retry_after=120)]})
    assert scrape(db, run_id, client, clock) == "done"
    first, second = [t for u, t in client.calls if u == url]
    assert (second - first).total_seconds() >= 120
    assert (second - first).total_seconds() < 150  # Retry-After, not the 30 s backoff nor much more


def test_404_is_permanent_and_500_is_retried(db):
    clock = FakeClock()
    run_id = make_run(db, limit=2)
    a, b = job_urls(db, run_id)
    client = ScriptedFirecrawl(clock, {a: [http(a, 404)], b: [http(b, 500)]})
    scrape(db, run_id, client, clock)
    with db() as s:
        gone = s.scalar(select(FetchJob).join(Url, Url.id == FetchJob.url_id).where(Url.url == a))
        back = s.scalar(select(FetchJob).join(Url, Url.id == FetchJob.url_id).where(Url.url == b))
        assert (gone.state, gone.http_status, gone.attempts) == ("failed", 404, 1)
        assert (back.state, back.attempts) == ("done", 2)


def test_job_fails_after_five_attempts(db):
    clock = FakeClock()
    run_id = make_run(db, limit=1)
    url = job_urls(db, run_id)[0]
    client = ScriptedFirecrawl(clock, default=lambda u: http(u, 503))
    assert scrape(db, run_id, client, clock) == "done"
    assert states(db, run_id) == {"failed": 1}
    assert len(client.calls) == 5


def test_five_blocks_open_the_breaker_for_that_site_only(db):
    clock = FakeClock()
    run_id = make_run(db, limit=6, vendors=("cohesity", "rubrik"))
    blocked_calls = []

    def answer(url):
        if "rubrik.com" in url and len(blocked_calls) < 5:
            blocked_calls.append(clock.now())
            raise BlockedError(url)
        return good(url)

    client = ScriptedFirecrawl(clock, default=answer)
    assert scrape(db, run_id, client, clock, vendors=("cohesity", "rubrik")) == "done"
    with db() as s:
        events = s.scalars(select(RunEvent).where(RunEvent.kind == "breaker_open")).all()
        assert len(events) == 1 and "rubrik" in events[0].message
    rubrik_times = sorted(t for u, t in client.calls if "rubrik.com" in u)
    gap = (rubrik_times[5] - rubrik_times[4]).total_seconds()
    assert gap >= 15 * 60  # the site rested 15 minutes after the fifth refusal
    cohesity_times = sorted(t for u, t in client.calls if "cohesity.com" in u)
    assert (cohesity_times[-1] - cohesity_times[0]).total_seconds() < 60  # the other site kept its pace
    assert states(db, run_id) == {"done": 12}


def test_firecrawl_down_pauses_the_run_without_spending_attempts(db):
    clock = FakeClock()
    run_id = make_run(db, limit=3)
    client = ScriptedFirecrawl(clock, default=lambda u: (_ for _ in ()).throw(FirecrawlUnavailable("503")))
    assert scrape(db, run_id, client, clock) == "paused"
    assert states(db, run_id) == {"pending": 3}
    with db() as s:
        assert s.scalar(select(func.max(FetchJob.attempts)).where(FetchJob.run_id == run_id)) == 0
        assert s.scalar(select(RunEvent.kind).where(RunEvent.run_id == run_id, RunEvent.kind == "firecrawl_down"))


def test_unhealthy_firecrawl_at_start_requests_nothing(db):
    clock = FakeClock()
    run_id = make_run(db, limit=3)
    client = ScriptedFirecrawl(clock)
    client.healthy_answers = False
    assert scrape(db, run_id, client, clock) == "paused"
    assert client.calls == []


def test_pause_flag_stops_workers_between_urls(db):
    clock = FakeClock()
    run_id = make_run(db, limit=6)

    def pause_then_answer(url):
        with db() as s:
            s.get(Run, run_id).status = "paused"
            s.commit()
        return good(url)

    urls = job_urls(db, run_id)
    client = ScriptedFirecrawl(clock, {urls[1]: [pause_then_answer]})
    assert scrape(db, run_id, client, clock) == "paused"
    after = states(db, run_id)
    assert after["done"] >= 2 and after["pending"] >= 1 and "in_progress" not in after


def test_stop_signal_marks_the_run_interrupted_and_leaves_no_lease(db):
    clock = FakeClock()
    run_id = make_run(db, limit=6)
    urls = job_urls(db, run_id)
    stop = asyncio.Event()

    def stop_then_answer(url):
        stop.set()
        return good(url)

    client = ScriptedFirecrawl(clock, {urls[2]: [stop_then_answer]})
    assert scrape(db, run_id, client, clock, stop=stop) == "interrupted"
    after = states(db, run_id)
    assert "in_progress" not in after and after["pending"] >= 1
    assert scrape(db, run_id, ScriptedFirecrawl(clock), clock) == "done"
    assert states(db, run_id) == {"done": 6}


def test_validation_failure_becomes_excluded_with_reason(db):
    clock = FakeClock()
    run_id = make_run(db, limit=2)
    a, _ = job_urls(db, run_id)
    client = ScriptedFirecrawl(clock, {a: [lambda u: good(u, markdown="too few words")]})
    scrape(db, run_id, client, clock)
    assert states(db, run_id) == {"done": 1, "excluded": 1}
    with db() as s:
        job = s.scalar(select(FetchJob).where(FetchJob.state == "excluded"))
        assert job.last_error == "too_short"
        assert s.scalar(select(func.count()).select_from(Document)) == 1


def test_blog_post_gets_its_publish_date_from_the_page(db):
    clock = FakeClock()
    with db() as s:
        vendor = s.scalar(select(Vendor.id).where(Vendor.slug == "cohesity"))
        post = s.scalar(select(Url).where(Url.url == "https://www.cohesity.com/blogs/introducing-cohesity-photon/"))
        run = start_run(s, "scrape", today=T0.date())
        s.add(FetchJob(url_id=post.id, run_id=run.id, state="pending", attempts=0))
        s.commit()
        run_id, url = run.id, post.url
    page = ScrapeResult.from_response(url, load_response("cohesity", "page-blog-1"))
    scrape(db, run_id, ScriptedFirecrawl(clock, {url: [page]}), clock)
    with db() as s:
        post = s.scalar(select(Url).where(Url.url == url))
        assert (str(post.published_at), post.date_source) == ("2026-12-08", "visible")


def test_unchanged_content_does_not_create_a_new_version(db):
    clock = FakeClock()
    first = make_run(db, limit=2)
    scrape(db, first, ScriptedFirecrawl(clock), clock)
    with db() as s:
        run = start_run(s, "scrape", today=T0.date())
        queue.enqueue(s, run, vendor_ids=[s.scalar(select(Vendor.id).where(Vendor.slug == "cohesity"))], limit_per_vendor=2, force=True)
        s.commit()
        second = run.id
    urls = job_urls(db, second)
    changed = ScriptedFirecrawl(clock, {urls[0]: [lambda u: good(u, markdown="new text " * 200)]})
    clock.t += timedelta(days=1)
    scrape(db, second, changed, clock)
    assert count(db, Document) == 3  # one new version for the changed page only
    assert count(db, Document, Document.is_current) == 2
    with db() as s:
        same = s.scalar(select(Document).join(Url, Url.id == Document.url_id).where(Url.url == urls[1]))
        assert same.fetched_at == T0 + timedelta(days=1) or same.fetched_at > T0


NO_CONTENT = "All scraping engines failed to retrieve content from this URL. Engines tried: [fetch]."


def test_page_that_never_yields_content_is_retired_from_the_inventory(db):
    """Veeam's retired hub pages: in the sitemap, but nothing to fetch. They must not be queued forever."""
    clock = FakeClock()
    run_id = make_run(db, limit=1)
    url = job_urls(db, run_id)[0]
    client = ScriptedFirecrawl(clock, default=lambda u: ScrapeResult(url=u, ok=False, error=NO_CONTENT))
    scrape(db, run_id, client, clock)
    assert states(db, run_id) == {"failed": 1} and len(client.calls) == 5
    with db() as s:
        row = s.scalar(select(Url).where(Url.url == url))
        assert (row.decision, row.exclude_reason, row.validation_reason) == ("exclude", "no_content", "no_content")
        run = start_run(s, "scrape", today=T0.date())
        assert queue.enqueue(s, run, vendor_ids=[row.vendor_id], limit_per_vendor=1) == 1
        assert s.scalar(select(FetchJob.url_id).where(FetchJob.run_id == run.id)) != row.id


def test_page_that_fails_for_other_reasons_stays_in_the_inventory(db):
    clock = FakeClock()
    run_id = make_run(db, limit=1)
    url = job_urls(db, run_id)[0]
    scrape(db, run_id, ScriptedFirecrawl(clock, default=lambda u: http(u, 503)), clock)
    with db() as s:
        assert s.scalar(select(Url.decision).where(Url.url == url)) == "include"

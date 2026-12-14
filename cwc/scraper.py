"""The scrape runner: asyncio workers per site, driven entirely by the fetch_jobs table.

Every step is written to the database before and after the request, so stopping the process at any
point loses nothing: a job caught mid-request keeps a lease that expires, and is then taken again.
Storing a document and marking its job done happen in one transaction.
"""

from __future__ import annotations

import asyncio
import hashlib
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from cwc import queue
from cwc.config import SiteConfig
from cwc.clean import markdown_lines
from cwc.extract import validate
from cwc.firecrawl_client import BlockedError, FirecrawlUnavailable, RateLimited, ScrapeResult
from cwc.models import Document, FetchJob, Run, RunEvent, Url, Vendor
from cwc.rules import normalize_url

SCRAPE_FORMATS = ("markdown", "rawHtml")
SCRAPE_OPTIONS = {"onlyMainContent": True, "excludeTags": ["nav", "header", "footer", "aside", "form"]}
IDLE_POLL_SECONDS = 5.0
RESUMABLE = ("running", "interrupted", "paused")
NO_CONTENT_ERROR = "All scraping engines failed"


class RealClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


@dataclass
class SiteState:
    site: SiteConfig
    vendor_id: int
    breaker: queue.CircuitBreaker = field(default_factory=queue.CircuitBreaker)
    next_allowed: datetime | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def content_hash(markdown: str) -> str:
    """Identity of a page's text: its readable lines, without markup, images, link targets or
    template tokens. A tracking parameter or a new image address is then not a new version.
    (Site-wide boilerplate is judged later, across pages, so it cannot be part of this.)"""
    lines = markdown_lines(markdown)
    # 3 + 61 = 64 characters: the width of documents.content_hash (PostgreSQL enforces it)
    return "v2:" + hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:61]


def store_document(session: Session, url: Url, result: ScrapeResult, outcome, now: datetime) -> Document:
    """Insert a new version only when the content changed; otherwise just note the fetch time."""
    new_hash = content_hash(result.markdown)
    current = session.scalar(select(Document).where(Document.url_id == url.id, Document.is_current))
    if current is not None and not current.content_hash.startswith("v2:"):
        # stored before hashes ignored markup: compare like with like, and upgrade the stored hash
        if content_hash(current.markdown or "") == new_hash:
            current.content_hash = new_hash
    if current is not None and current.content_hash == new_hash:
        current.fetched_at = now
        return current
    if current is not None:
        current.is_current = False
    document = Document(
        url_id=url.id,
        fetched_at=now,
        content_hash=new_hash,
        title=(outcome.title or "")[:1000] or None,
        raw_html=zlib.compress(result.raw_html.encode("utf-8"), 6),
        markdown=result.markdown,
        word_count=outcome.word_count,
        meta_json=result.metadata,
        is_current=True,
    )
    session.add(document)
    return document


def apply_result(session: Session, job: FetchJob, url: Url, result: ScrapeResult, site: SiteConfig, run: Run, now: datetime) -> str:
    """Turn one scrape result into the job's next state. The caller commits."""
    status = result.status
    if status in (404, 410):
        queue.mark_failed(session, job, f"HTTP {status}", status)
    elif not result.ok or status == 408 or (status is not None and status >= 500):
        state = queue.mark_retry(session, job, result.error or f"HTTP {status}", now, http_status=status)
        if state == "failed" and (result.error or "").startswith(NO_CONTENT_ERROR) and not url.manual_override:
            # Every attempt came back empty: a page that is still in the sitemap but retired
            # (Veeam's old hub pages). Remembered, so later runs do not spend five attempts on it.
            url.decision, url.exclude_reason, url.validation_reason = "exclude", "no_content", "no_content"
    elif status is not None and status >= 400:
        queue.mark_failed(session, job, f"HTTP {status}", status)
    else:
        def is_known_url(norm: str) -> bool:
            return session.scalar(
                select(Url.id).where(Url.url_norm == norm, Url.id != url.id, Url.decision == "include").limit(1)
            ) is not None

        outcome = validate(result, url, site, (run.window_start, run.window_end), is_known_url)
        if outcome.canonical:
            url.canonical_url = outcome.canonical[:2000]
        if outcome.published_at:
            url.published_at, url.date_source = outcome.published_at, outcome.date_source
        if outcome.keep:
            store_document(session, url, result, outcome, now)
            queue.mark_done(session, job, status)
        else:
            # remembered on the URL so discovery does not queue it again on the next run
            if not url.manual_override:
                url.decision, url.exclude_reason, url.validation_reason = "exclude", outcome.reason, outcome.reason
            queue.mark_excluded(session, job, outcome.reason, status)
    return job.state


async def _wait_turn(state: SiteState, clock) -> None:
    """At most one request start every `min_seconds_per_request` per domain, across its workers."""
    async with state.lock:
        now = clock.now()
        if state.next_allowed is not None and state.next_allowed > now:
            await clock.sleep((state.next_allowed - now).total_seconds())
        state.next_allowed = clock.now() + timedelta(seconds=state.site.min_seconds_per_request)


async def _worker(sessions: sessionmaker, run_id: int, state: SiteState, client, clock, stop: asyncio.Event) -> None:
    site = state.site
    while not stop.is_set():
        with sessions() as session:
            if session.scalar(select(Run.status).where(Run.id == run_id)) != "running":
                return
        now = clock.now()
        if state.breaker.is_open(now):
            await clock.sleep(min((state.breaker.open_until - now).total_seconds(), 30.0))
            continue
        with sessions() as session:
            job = queue.claim_next(session, run_id, state.vendor_id, now)
            if job is None:
                due = queue.next_due(session, run_id, state.vendor_id)
                if due is None:
                    return  # nothing left for this site
                wait = min(max((due - now).total_seconds(), 0.2), IDLE_POLL_SECONDS)
            else:
                job_id, target = job.id, session.get(Url, job.url_id).url
        if job is None:
            await clock.sleep(wait)
            continue

        await _wait_turn(state, clock)
        if state.breaker.is_open(clock.now()) or stop.is_set():
            # the breaker opened (or a stop arrived) while this worker was waiting its turn:
            # hand the job back untouched instead of sending one more request
            with sessions() as session:
                queue.release(session, session.get(FetchJob, job_id))
                session.commit()
            continue
        error: Exception | None = None
        result: ScrapeResult | None = None
        try:
            result = await client.scrape(target, formats=SCRAPE_FORMATS, **{**SCRAPE_OPTIONS, **site.scrape_options})
        except (FirecrawlUnavailable, RateLimited, BlockedError) as exc:
            error = exc

        now = clock.now()
        with sessions() as session:
            job = session.get(FetchJob, job_id)
            if job.state != "in_progress":
                continue  # the lease expired and someone else has it
            run = session.get(Run, run_id)
            if isinstance(error, FirecrawlUnavailable):
                queue.release(session, job)
                if run.status == "running":
                    run.status = "paused"
                    queue.add_event(session, run_id, "firecrawl_down", f"Firecrawl stopped answering: {error}. Run paused.", at=now)
                session.commit()
                return
            if error is not None:  # refused by the site: 429, 403 or a block page
                kind = "HTTP 429" if isinstance(error, RateLimited) else "blocked (403 or block page)"
                retry_after = error.retry_after if isinstance(error, RateLimited) else None
                queue.mark_retry(session, job, kind, now, http_status=429 if isinstance(error, RateLimited) else 403, retry_after=retry_after)
                if state.breaker.record_block(now):
                    queue.add_event(
                        session, run_id, "breaker_open",
                        f"{site.slug}: 5 consecutive refusals; site paused until {state.breaker.open_until:%H:%M:%S} UTC",
                        vendor_id=state.vendor_id, data={"until": state.breaker.open_until.isoformat()}, at=now,
                    )
            else:
                state.breaker.record_success()
                apply_result(session, job, session.get(Url, job.url_id), result, site, run, now)
            session.commit()


def _restore_breakers(session: Session, run_id: int, states: list[SiteState], now: datetime) -> None:
    """A breaker opened before a restart still holds: the pause is on the run's event log."""
    for state in states:
        event = session.scalar(
            select(RunEvent)
            .where(RunEvent.run_id == run_id, RunEvent.vendor_id == state.vendor_id, RunEvent.kind == "breaker_open")
            .order_by(RunEvent.id.desc())
            .limit(1)
        )
        if event and event.data_json.get("until"):
            until = datetime.fromisoformat(event.data_json["until"])
            if until > now:
                state.breaker.open_until = until


async def run_scrape(
    sessions: sessionmaker,
    run_id: int,
    sites: list[SiteConfig],
    client,
    clock=None,
    stop: asyncio.Event | None = None,
) -> str:
    """Work the run's queue until it is empty, paused, cancelled or told to stop. Returns the run status."""
    clock = clock or RealClock()
    stop = stop or asyncio.Event()
    with sessions() as session:
        run = session.get(Run, run_id)
        if run.status not in RESUMABLE:
            return run.status
        run.status, run.finished_at = "running", None
        states = []
        for site in sites:
            vendor_id = session.scalar(select(Vendor.id).where(Vendor.slug == site.slug))
            if vendor_id is not None:
                states.append(SiteState(site, vendor_id))
        _restore_breakers(session, run_id, states, clock.now())
        session.commit()

    if not await client.healthy():
        with sessions() as session:
            run = session.get(Run, run_id)
            run.status = "paused"
            queue.add_event(session, run_id, "firecrawl_down", "Firecrawl did not answer the health check. Run paused; nothing was requested.", at=clock.now())
            session.commit()
        return "paused"

    workers = [
        _worker(sessions, run_id, state, client, clock, stop)
        for state in states
        for _ in range(max(state.site.parallel, 1))
    ]
    await asyncio.gather(*workers)

    with sessions() as session:
        run = session.get(Run, run_id)
        if run.status == "running":
            if queue.open_jobs(session, run_id) == 0:
                run.status, run.finished_at = "done", clock.now()
            elif stop.is_set():
                run.status = "interrupted"
                queue.add_event(session, run_id, "interrupted", "Process asked to stop; the run resumes on the next start.", at=clock.now())
        session.commit()
        return run.status

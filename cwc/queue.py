"""The scrape queue: fetch_jobs is the queue, and every transition is a database write.

States (PLAN.md, "Resilience and resume"):
    pending -> in_progress -> done | excluded | failed | retry_wait -> in_progress ...
A killed process leaves in_progress jobs whose lease expires; they are then claimed again.
Claims are optimistic UPDATEs, so two processes can never hold the same job, on any database.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from cwc.models import Document, FetchJob, Run, RunEvent, Url, Vendor, utcnow

BACKOFF_SECONDS = (30, 120, 480, 1800, 7200)
MAX_ATTEMPTS = 5
LEASE = timedelta(minutes=5)
OPEN_STATES = ("pending", "retry_wait", "in_progress")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class CircuitBreaker:
    """Per-domain: five consecutive refusals (403, 429, block page) pause the site for 15 minutes."""

    def __init__(self, threshold: int = 5, pause: timedelta = timedelta(minutes=15)) -> None:
        self.threshold, self.pause = threshold, pause
        self.consecutive = 0
        self.open_until: datetime | None = None

    def record_success(self) -> None:
        self.consecutive = 0

    def record_block(self, now: datetime) -> bool:
        """Count a refusal; True when this one opens the breaker."""
        self.consecutive += 1
        if self.consecutive >= self.threshold:
            self.consecutive = 0
            self.open_until = now + self.pause
            return True
        return False

    def is_open(self, now: datetime) -> bool:
        return self.open_until is not None and now < self.open_until


DEFAULT_REFRESH_DAYS = 30
RETRY_FAILED_DAYS = 7


def enqueue(
    session: Session,
    run: Run,
    vendor_ids: list[int] | None = None,
    limit_per_vendor: int | None = None,
    force: bool = False,
    url_ids: list[int] | None = None,
    now: datetime | None = None,
    refresh_days: Callable[[str, str | None], int] | None = None,
) -> int:
    """Queue what this run has to fetch, and say why (PLAN.md, "Incremental refresh").

    An included URL that is still on the site is queued when it is:
      new      never scraped;
      retry    never stored, and its last failure is more than a week old;
      changed  the sitemap says it was modified after we fetched it;
      aged     fetched more than `refresh_days(vendor, page_type)` days ago (30 by default);
      forced   asked for explicitly (`force`), whatever its state.
    Everything else is left alone: that is what makes a second run cheap.
    """
    now = now or utcnow()
    vendors = vendor_ids or list(session.scalars(select(Vendor.id).where(Vendor.enabled)))
    slugs = dict(session.execute(select(Vendor.id, Vendor.slug)).all())
    last_failure = dict(
        session.execute(select(FetchJob.url_id, func.max(FetchJob.updated_at)).where(FetchJob.state == "failed").group_by(FetchJob.url_id)).all()
    )
    attempted = set(session.scalars(select(FetchJob.url_id).distinct()))
    in_run = set(session.scalars(select(FetchJob.url_id).where(FetchJob.run_id == run.id)))
    created = 0
    for vendor_id in vendors:
        query = (
            select(Url.id, Url.page_type, Url.sitemap_lastmod, Document.fetched_at)
            .outerjoin(Document, and_(Document.url_id == Url.id, Document.is_current))
            .where(Url.vendor_id == vendor_id, Url.decision == "include", Url.removed_at.is_(None))
            .order_by(Url.id)
        )
        if url_ids is not None:
            query = query.where(Url.id.in_(url_ids))
        queued = 0
        for url_id, page_type, lastmod, fetched_at in session.execute(query):
            if url_id in in_run:
                continue
            if force:
                reason = "forced"
            elif fetched_at is None:
                failed_at = last_failure.get(url_id)
                if failed_at is not None and now - failed_at < timedelta(days=RETRY_FAILED_DAYS):
                    continue  # it just failed (404, refused): asking again today changes nothing
                reason = "retry" if url_id in attempted else "new"
            elif lastmod is not None and lastmod > fetched_at:
                reason = "changed"
            else:
                days = refresh_days(slugs[vendor_id], page_type) if refresh_days else DEFAULT_REFRESH_DAYS
                if now - fetched_at <= timedelta(days=days):
                    continue
                reason = "aged"
            if limit_per_vendor is not None and queued >= limit_per_vendor:
                break
            session.add(FetchJob(url_id=url_id, run_id=run.id, state="pending", attempts=0, reason=reason))
            queued += 1
        created += queued
    session.flush()
    return created


def queue_reasons(session: Session, run_id: int) -> dict[str, int]:
    """Why this run's URLs were queued: {reason: count}."""
    rows = session.execute(select(FetchJob.reason, func.count()).where(FetchJob.run_id == run_id).group_by(FetchJob.reason)).all()
    return {reason or "unknown": count for reason, count in rows}


def _claimable(now: datetime):
    return or_(
        FetchJob.state == "pending",
        and_(FetchJob.state == "retry_wait", FetchJob.next_attempt_at <= now),
        and_(FetchJob.state == "in_progress", FetchJob.lease_until < now),
    )


def claim_next(session: Session, run_id: int, vendor_id: int, now: datetime) -> FetchJob | None:
    """Claim one job for this vendor and commit the claim. Returns None when nothing is due."""
    for _ in range(20):
        row = session.execute(
            select(FetchJob.id, FetchJob.state)
            .join(Url, Url.id == FetchJob.url_id)
            .where(FetchJob.run_id == run_id, Url.vendor_id == vendor_id, _claimable(now))
            .order_by(FetchJob.id)
            .limit(1)
        ).first()
        if row is None:
            return None
        claimed = session.execute(
            update(FetchJob)
            .where(FetchJob.id == row.id, FetchJob.state == row.state, _claimable(now))
            .values(state="in_progress", attempts=FetchJob.attempts + 1, lease_until=now + LEASE, next_attempt_at=None)
            .execution_options(synchronize_session=False)
        )
        session.commit()
        if claimed.rowcount == 1:
            job = session.get(FetchJob, row.id)
            session.refresh(job)
            return job
    return None


def next_due(session: Session, run_id: int, vendor_id: int) -> datetime | None:
    """When the next waiting job of this vendor becomes claimable; None when no job is open."""
    rows = session.execute(
        select(FetchJob.state, FetchJob.next_attempt_at, FetchJob.lease_until)
        .join(Url, Url.id == FetchJob.url_id)
        .where(FetchJob.run_id == run_id, Url.vendor_id == vendor_id, FetchJob.state.in_(OPEN_STATES))
    ).all()
    times = []
    for state, next_attempt_at, lease_until in rows:
        if state == "pending":
            return _EPOCH  # due now
        times.append(next_attempt_at if state == "retry_wait" else lease_until)
    return min((t for t in times if t is not None), default=None)


def mark_done(session: Session, job: FetchJob, http_status: int | None) -> None:
    job.state, job.http_status, job.lease_until, job.last_error = "done", http_status, None, None


def mark_excluded(session: Session, job: FetchJob, reason: str, http_status: int | None) -> None:
    job.state, job.http_status, job.lease_until, job.last_error = "excluded", http_status, None, reason


def mark_failed(session: Session, job: FetchJob, error: str, http_status: int | None = None) -> None:
    job.state, job.http_status, job.lease_until, job.last_error = "failed", http_status, None, error


def mark_retry(
    session: Session,
    job: FetchJob,
    error: str,
    now: datetime,
    http_status: int | None = None,
    retry_after: float | None = None,
    rng: random.Random | None = None,
) -> str:
    """Transient failure: wait and try again, or give up after MAX_ATTEMPTS. Returns the new state."""
    job.http_status, job.last_error, job.lease_until = http_status, error, None
    if job.attempts >= MAX_ATTEMPTS:
        job.state = "failed"
        return job.state
    if retry_after is not None:
        delay = float(retry_after)
    else:
        base = BACKOFF_SECONDS[min(job.attempts, len(BACKOFF_SECONDS)) - 1]
        delay = base * (rng or random).uniform(0.8, 1.2)
    job.state, job.next_attempt_at = "retry_wait", now + timedelta(seconds=delay)
    return job.state


def release(session: Session, job: FetchJob) -> None:
    """Give the job back untouched (used when Firecrawl itself is down): no attempt is spent."""
    job.state, job.lease_until, job.next_attempt_at = "pending", None, None
    job.attempts = max(job.attempts - 1, 0)


def resubmit_failed(session: Session, run_id: int) -> int:
    jobs = list(session.scalars(select(FetchJob).where(FetchJob.run_id == run_id, FetchJob.state == "failed")))
    for job in jobs:
        job.state, job.attempts, job.next_attempt_at, job.lease_until = "pending", 0, None, None
    session.flush()
    return len(jobs)


def progress(session: Session, run_id: int) -> dict[str, dict[str, int]]:
    rows = session.execute(
        select(Vendor.slug, FetchJob.state, func.count())
        .join(Url, Url.id == FetchJob.url_id)
        .join(Vendor, Vendor.id == Url.vendor_id)
        .where(FetchJob.run_id == run_id)
        .group_by(Vendor.slug, FetchJob.state)
    )
    result: dict[str, dict[str, int]] = {}
    for slug, state, count in rows:
        result.setdefault(slug, {})[state] = count
    return result


def open_jobs(session: Session, run_id: int) -> int:
    return session.scalar(
        select(func.count()).select_from(FetchJob).where(FetchJob.run_id == run_id, FetchJob.state.in_(OPEN_STATES))
    )


def add_event(session: Session, run_id: int, kind: str, message: str, vendor_id: int | None = None, data: dict | None = None, at: datetime | None = None) -> RunEvent:
    event = RunEvent(run_id=run_id, vendor_id=vendor_id, kind=kind, message=message, data_json=data or {})
    if at is not None:
        event.at = at
    session.add(event)
    return event

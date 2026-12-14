"""The fetch_jobs state machine: claims, leases, backoff, attempts."""

import random
from datetime import datetime, timedelta, timezone

import pytest
from conftest import ReplayFirecrawl, make_test_engine
from sqlalchemy import func, select

from cwc import queue
from cwc.config import load_site
from cwc.db import create_all, make_engine, session_factory
from cwc.discovery.run import discover_site, start_run
from cwc.models import FetchJob, Url, Vendor

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    engine = make_test_engine(tmp_path)
    factory = session_factory(engine)
    with factory() as s:
        run = start_run(s, "discover", today=T0.date())
        discover_site(s, load_site("cohesity"), ReplayFirecrawl(), run)
        s.commit()
    return factory


@pytest.fixture
def session(db):
    with db() as s:
        yield s


def new_run(session, **kwargs):
    run = start_run(session, "scrape", today=T0.date())
    created = queue.enqueue(session, run, **kwargs)
    session.commit()
    return run, created


def vendor_id(session):
    return session.scalar(select(Vendor.id).where(Vendor.slug == "cohesity"))


def test_enqueue_creates_one_pending_job_per_included_url(session):
    run, created = new_run(session)
    included = session.scalar(select(func.count()).select_from(Url).where(Url.decision == "include"))
    assert created == included == 1176
    assert session.scalar(select(func.count()).select_from(FetchJob).where(FetchJob.state == "pending")) == 1176


def test_enqueue_twice_adds_nothing(session):
    run, _ = new_run(session)
    assert queue.enqueue(session, run) == 0


def test_enqueue_respects_limit_per_vendor(session):
    _, created = new_run(session, limit_per_vendor=7)
    assert created == 7


def test_claim_moves_job_to_in_progress_with_a_five_minute_lease(session):
    run, _ = new_run(session, limit_per_vendor=2)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    assert (job.state, job.attempts) == ("in_progress", 1)
    assert job.lease_until == T0 + timedelta(minutes=5)


def test_each_job_is_claimed_once(session):
    run, _ = new_run(session, limit_per_vendor=3)
    claimed = [queue.claim_next(session, run.id, vendor_id(session), T0) for _ in range(4)]
    assert claimed[3] is None
    assert len({j.id for j in claimed[:3]}) == 3


def test_expired_lease_goes_back_to_the_queue(session):
    run, _ = new_run(session, limit_per_vendor=1)
    first = queue.claim_next(session, run.id, vendor_id(session), T0)
    assert queue.claim_next(session, run.id, vendor_id(session), T0 + timedelta(minutes=4)) is None
    again = queue.claim_next(session, run.id, vendor_id(session), T0 + timedelta(minutes=5, seconds=1))
    assert again.id == first.id and again.attempts == 2


@pytest.mark.parametrize(("attempt", "seconds"), [(1, 30), (2, 120), (3, 480), (4, 1800)])
def test_backoff_schedule_with_jitter(session, attempt, seconds):
    run, _ = new_run(session, limit_per_vendor=1)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    job.attempts = attempt
    state = queue.mark_retry(session, job, "timeout", T0, rng=random.Random(1))
    delay = (job.next_attempt_at - T0).total_seconds()
    assert state == job.state == "retry_wait"
    assert seconds * 0.8 <= delay <= seconds * 1.2
    assert job.last_error == "timeout" and job.lease_until is None


def test_fifth_failed_attempt_is_final(session):
    run, _ = new_run(session, limit_per_vendor=1)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    job.attempts = 5
    assert queue.mark_retry(session, job, "timeout", T0) == "failed"
    assert job.state == "failed"


def test_retry_after_overrides_backoff(session):
    run, _ = new_run(session, limit_per_vendor=1)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    queue.mark_retry(session, job, "429", T0, retry_after=77)
    assert job.next_attempt_at == T0 + timedelta(seconds=77)


def test_retry_wait_job_is_claimable_only_when_due(session):
    run, _ = new_run(session, limit_per_vendor=1)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    queue.mark_retry(session, job, "429", T0, retry_after=60)
    session.commit()
    assert queue.claim_next(session, run.id, vendor_id(session), T0 + timedelta(seconds=59)) is None
    assert queue.next_due(session, run.id, vendor_id(session)) == T0 + timedelta(seconds=60)
    assert queue.claim_next(session, run.id, vendor_id(session), T0 + timedelta(seconds=60)).id == job.id


def test_release_returns_job_without_spending_an_attempt(session):
    run, _ = new_run(session, limit_per_vendor=1)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    queue.release(session, job)
    assert (job.state, job.attempts, job.lease_until) == ("pending", 0, None)


def test_resubmit_failed_makes_them_pending_again(session):
    run, _ = new_run(session, limit_per_vendor=2)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    queue.mark_failed(session, job, "HTTP 404", 404)
    session.commit()
    assert queue.resubmit_failed(session, run.id) == 1
    assert (job.state, job.attempts) == ("pending", 0)


def test_progress_counts_states_per_vendor(session):
    run, _ = new_run(session, limit_per_vendor=3)
    job = queue.claim_next(session, run.id, vendor_id(session), T0)
    queue.mark_failed(session, job, "HTTP 404", 404)
    session.commit()
    assert queue.progress(session, run.id) == {"cohesity": {"pending": 2, "failed": 1}}


def test_circuit_breaker_opens_after_five_consecutive_blocks_for_fifteen_minutes():
    breaker = queue.CircuitBreaker()
    for _ in range(4):
        assert breaker.record_block(T0) is False
    breaker.record_success()
    for _ in range(4):
        assert breaker.record_block(T0) is False
    assert breaker.record_block(T0) is True
    assert breaker.is_open(T0 + timedelta(minutes=14))
    assert not breaker.is_open(T0 + timedelta(minutes=15))

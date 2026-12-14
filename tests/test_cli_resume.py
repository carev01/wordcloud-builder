"""Which run `cwc scrape` and `cwc collect` pick up again."""

from datetime import date

import pytest
from conftest import make_test_engine

from cwc import queue
from cwc.cli import resumable_run
from cwc.db import session_factory
from cwc.discovery.run import start_run


@pytest.fixture
def session(tmp_path):
    with session_factory(make_test_engine(tmp_path))() as s:
        yield s


def scrape_run(session, status, events=()):
    run = start_run(session, "scrape", today=date(2026, 12, 14))
    run.status = status
    for kind in events:
        queue.add_event(session, run.id, kind, kind)
    session.commit()
    return run


def test_no_run_means_nothing_to_resume(session):
    assert resumable_run(session) is None


@pytest.mark.parametrize("status", ["running", "interrupted"])
def test_unfinished_run_is_resumed(session, status):
    run = scrape_run(session, status)
    assert resumable_run(session).id == run.id


@pytest.mark.parametrize("status", ["done", "cancelled", "failed"])
def test_finished_run_is_not_resumed(session, status):
    scrape_run(session, status)
    assert resumable_run(session) is None


def test_run_paused_because_firecrawl_was_down_is_resumed(session):
    run = scrape_run(session, "paused", events=["started", "firecrawl_down"])
    assert resumable_run(session).id == run.id


def test_run_paused_by_hand_is_left_alone(session):
    scrape_run(session, "paused", events=["started", "firecrawl_down", "resumed", "paused"])
    assert resumable_run(session) is None


def test_only_the_latest_scrape_run_counts(session):
    scrape_run(session, "interrupted")
    scrape_run(session, "done")
    start_run(session, "discover", today=date(2026, 12, 14))
    session.commit()
    assert resumable_run(session) is None

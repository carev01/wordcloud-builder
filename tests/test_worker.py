"""The worker: the one process that executes runs requested by the UI, the CLI or a schedule."""

import asyncio
from datetime import date

import pytest
from conftest import ReplayFirecrawl, make_test_engine
from sqlalchemy import func, select
from test_scraper import T0, FakeClock, ScriptedFirecrawl, good

from cwc import queue
from cwc.db import session_factory
from cwc.models import Document, FetchJob, Run, RunEvent, Url
from cwc.worker import execute_run, next_run, request_run, set_run_status


@pytest.fixture
def db(tmp_path):
    return session_factory(make_test_engine(tmp_path))


def run_it(db, run_id, scrape_client=None, clock=None, stop=None, replay=None, analyze=None):
    clock = clock or FakeClock()
    calls = {"analyze": 0}

    def fake_analyze(session, run):
        calls["analyze"] += 1

    status = asyncio.run(
        execute_run(
            db, run_id,
            discovery_client=replay or ReplayFirecrawl(),
            scrape_client=scrape_client or ScriptedFirecrawl(clock),
            clock=clock, stop=stop, analyze=analyze or fake_analyze,
        )
    )
    return status, calls


def request(db, kind, **kwargs):
    with db() as s:
        run = request_run(s, kind, today=date(2026, 12, 14), **kwargs)
        s.commit()
        return run.id


def test_requested_run_is_queued_with_its_vendors_and_window(db):
    run_id = request(db, "full", vendors=["cohesity"])
    with db() as s:
        run = s.get(Run, run_id)
        assert (run.kind, run.status, run.params_json["vendors"]) == ("full", "queued", ["cohesity"])
        assert run.window_start == date(2026, 6, 14)


def test_unknown_kind_is_refused(db):
    with db() as s, pytest.raises(ValueError):
        request_run(s, "everything")


def test_interrupted_run_is_taken_before_a_queued_one(db):
    first = request(db, "discover", vendors=["cohesity"])
    second = request(db, "discover", vendors=["rubrik"])
    with db() as s:
        s.get(Run, second).status = "interrupted"
        s.commit()
        assert next_run(s).id == second
        s.get(Run, second).status = "done"
        s.commit()
        assert next_run(s).id == first


def test_run_paused_by_hand_waits_and_one_paused_by_an_outage_does_not(db):
    by_hand = request(db, "scrape", vendors=["cohesity"])
    with db() as s:
        set_run_status(s, by_hand, "paused", "paused", "Paused from the UI")
        s.commit()
        assert next_run(s) is None
        queue.add_event(s, by_hand, "firecrawl_down", "Firecrawl stopped answering")
        s.commit()
        assert next_run(s).id == by_hand


def test_discover_run_fills_the_inventory(db):
    run_id = request(db, "discover", vendors=["cohesity"])
    status, _ = run_it(db, run_id)
    assert status == "done"
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Url)) == 2272
        assert s.get(Run, run_id).finished_at is not None


def test_scrape_run_with_a_limit(db):
    run_it(db, request(db, "discover", vendors=["cohesity"]))
    run_id = request(db, "scrape", vendors=["cohesity"], params={"limit": 3})
    status, _ = run_it(db, run_id)
    assert status == "done"
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 3


def test_full_run_discovers_scrapes_and_analyzes_in_order(db):
    run_id = request(db, "full", vendors=["cohesity"], params={"limit": 4})
    status, calls = run_it(db, run_id)
    assert status == "done" and calls["analyze"] == 1
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 4
        kinds = [e.kind for e in s.scalars(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id))]
        assert [k for k in kinds if k.startswith("stage")] == ["stage_discover", "stage_scrape", "stage_analyze"]


def test_paused_full_run_resumes_at_scraping_without_discovering_again(db):
    clock, replay = FakeClock(), ReplayFirecrawl()
    run_id = request(db, "full", vendors=["cohesity"], params={"limit": 6})

    def pause(url):
        with db() as s:
            set_run_status(s, run_id, "paused", "paused", "Paused from the UI")
            s.commit()
        return good(url)

    class PauseOnThird(ScriptedFirecrawl):
        async def scrape(self, url, formats=("rawHtml",), **options):
            if len(self.calls) == 2:
                self.default = pause
            else:
                self.default = None
            return await super().scrape(url, formats, **options)

    status, calls = run_it(db, run_id, scrape_client=PauseOnThird(clock), clock=clock, replay=replay)
    assert status == "paused" and calls["analyze"] == 0
    discovery_requests = len(replay.requested)
    with db() as s:
        assert next_run(s) is None  # paused by hand
        set_run_status(s, run_id, "queued", "resumed", "Resumed from the UI")
        s.commit()
    status, calls = run_it(db, run_id, clock=clock, replay=replay)
    assert status == "done" and calls["analyze"] == 1
    assert len(replay.requested) == discovery_requests  # discovery was not repeated
    with db() as s:
        assert s.scalar(select(func.count()).select_from(Document)) == 6
        assert s.scalar(select(func.count()).select_from(FetchJob)) == 6


def test_stop_between_stages_leaves_the_run_interrupted(db):
    stop = asyncio.Event()
    stop.set()
    run_id = request(db, "full", vendors=["cohesity"], params={"limit": 2})
    status, _ = run_it(db, run_id, stop=stop)
    assert status == "interrupted"
    with db() as s:
        assert next_run(s).id == run_id


def test_run_for_chosen_urls_rescrapes_them_even_if_they_have_a_document(db):
    run_it(db, request(db, "discover", vendors=["cohesity"]))
    run_it(db, request(db, "scrape", vendors=["cohesity"], params={"limit": 3}))
    with db() as s:
        url_id = s.scalar(select(Document.url_id).limit(1))
    clock = FakeClock()
    client = ScriptedFirecrawl(clock)
    run_id = request(db, "scrape", vendors=["cohesity"], params={"url_ids": [url_id], "force": True})
    status, _ = run_it(db, run_id, scrape_client=client, clock=clock)
    assert status == "done" and len(client.calls) == 1


def test_failing_stage_marks_the_run_failed_with_the_reason(db):
    def broken(session, run):
        raise RuntimeError("model file missing")

    run_id = request(db, "analyze")
    status, _ = run_it(db, run_id, analyze=broken)
    assert status == "failed"
    with db() as s:
        event = s.scalar(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.kind == "failed"))
        assert "model file missing" in event.message

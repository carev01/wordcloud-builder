"""The worker: the only process that executes runs.

The UI, the CLI and the schedules only *request* a run (a row with status "queued"). One worker
picks requests up and executes them, so there is never more than one scraper and the per-domain
pacing holds. A run survives a restart: its stage and its queue are in the database.

Kinds and their stages:
    discover -> [discover]      scrape -> [scrape]      analyze -> [analyze]
    full     -> [discover, scrape, analyze]
"""

from __future__ import annotations

import asyncio
import traceback
from datetime import date
from typing import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from cwc import queue
from cwc.config import load_site, site_slugs
from cwc.discovery.run import discover_site, start_run
from cwc.models import AppState, FetchJob, Run, RunEvent, Vendor, utcnow
from cwc.scraper import RealClock, run_scrape

STAGES = {
    "discover": ["discover"],
    "scrape": ["scrape"],
    "analyze": ["analyze"],
    "full": ["discover", "scrape", "analyze"],
}
ACTIVE = ("running", "interrupted")


def request_run(session: Session, kind: str, vendors: list[str] | None = None, today: date | None = None, params: dict | None = None) -> Run:
    """Ask for a run. Nothing happens until the worker takes it."""
    if kind not in STAGES:
        raise ValueError(f"unknown run kind {kind!r}; expected one of {', '.join(STAGES)}")
    known = site_slugs()
    vendors = vendors or known
    if unknown := [v for v in vendors if v not in known]:
        raise ValueError(f"unknown vendor(s): {', '.join(unknown)}")
    run = start_run(session, kind, today, {**(params or {}), "vendors": vendors})
    run.status = "queued"
    queue.add_event(session, run.id, "requested", f"{kind} requested for {', '.join(vendors)}")
    session.flush()
    return run


def set_run_status(session: Session, run_id: int, status: str, kind: str, message: str) -> Run:
    run = session.get(Run, run_id)
    run.status = status
    if status in ("cancelled", "done", "failed"):
        run.finished_at = utcnow()
    queue.add_event(session, run_id, kind, message)
    session.flush()
    return run


def _last_event_kind(session: Session, run_id: int) -> str | None:
    return session.scalar(select(RunEvent.kind).where(RunEvent.run_id == run_id).order_by(RunEvent.id.desc()).limit(1))


def next_run(session: Session) -> Run | None:
    """What to execute next: an unfinished run first (oldest), then the oldest request.

    A run paused by hand waits for a resume. A run that paused itself because Firecrawl was down is
    taken again.
    """
    for run in session.scalars(select(Run).where(Run.status.in_(ACTIVE)).order_by(Run.id)):
        return run
    for run in session.scalars(select(Run).where(Run.status == "paused").order_by(Run.id)):
        if _last_event_kind(session, run.id) == "firecrawl_down":
            return run
    return session.scalar(select(Run).where(Run.status == "queued").order_by(Run.id).limit(1))


def default_analyze(session: Session, run: Run) -> None:
    """Clean and tokenize what changed, then count with the default settings."""
    from cwc.analysis import AnalysisConfig, load_stoplists, run_analysis
    from cwc.cli import _load_products, _load_synonyms
    from cwc.nlp import load_nlp
    from cwc.pipeline import process_documents

    synonyms, version = _load_synonyms(session)
    stats = process_documents(
        session, load_nlp(), synonyms, version,
        sites={slug: load_site(slug) for slug in site_slugs()}, products=_load_products(),
    )
    queue.add_event(session, run.id, "analyzed", f"{stats.seen} documents, {stats.processed} re-tokenized, {stats.dated} newly dated")
    session.commit()
    # the default count of this collection is kept as its snapshot, for comparisons over time
    run_analysis(session, analysis_window_run(session), load_stoplists(session), AnalysisConfig(), snapshot_run_id=run.id)


def analysis_window_run(session: Session) -> Run:
    """The run whose 6-month window analyses use: the latest collection, else the latest run of any kind."""
    run = session.scalar(select(Run).where(Run.kind.in_(("scrape", "full"))).order_by(Run.id.desc()).limit(1))
    run = run or session.scalar(select(Run).order_by(Run.id.desc()).limit(1))
    if run is None:
        run = start_run(session, "analyze")
        run.status, run.finished_at = "done", utcnow()
        session.commit()
    return run


async def _discover(sessions: sessionmaker, run_id: int, vendors: list[str], client) -> None:
    def work() -> None:
        with sessions() as session:
            run = session.get(Run, run_id)
            for slug in vendors:
                site = load_site(slug)
                if hasattr(client, "min_interval"):
                    client.min_interval = site.min_seconds_per_request
                stats = discover_site(session, site, client, run)
                for error in stats.errors:
                    queue.add_event(session, run_id, "discover_error", f"{slug}: {error}")
                queue.add_event(session, run_id, "discovered", f"{slug}: {stats.urls_seen} URLs, {stats.urls_new} new, {stats.urls_removed} no longer on the site")
                session.commit()

    await asyncio.to_thread(work)


async def execute_run(
    sessions: sessionmaker,
    run_id: int,
    discovery_client,
    scrape_client,
    clock=None,
    stop: asyncio.Event | None = None,
    analyze: Callable[[Session, Run], None] = default_analyze,
) -> str:
    """Execute a run from the stage it had reached. Returns its status afterwards."""
    clock = clock or RealClock()
    stop = stop or asyncio.Event()
    with sessions() as session:
        run = session.get(Run, run_id)
        stages = STAGES[run.kind]
        index = int(run.params_json.get("stage_index", 0))
        vendors = run.params_json.get("vendors") or site_slugs()
        params = dict(run.params_json)
        run.status, run.finished_at = "running", None
        session.commit()

    try:
        while index < len(stages):
            stage = stages[index]
            with sessions() as session:
                run = session.get(Run, run_id)
                if stop.is_set() and run.status == "running":
                    run.status = "interrupted"
                    queue.add_event(session, run_id, "interrupted", "Process asked to stop; the run resumes on the next start.")
                    session.commit()
                if run.status != "running":
                    return run.status
                run.params_json = {**run.params_json, "stage_index": index, "stage": stage}
                if not session.scalar(select(RunEvent.id).where(RunEvent.run_id == run_id, RunEvent.kind == f"stage_{stage}").limit(1)):
                    queue.add_event(session, run_id, f"stage_{stage}", f"Started: {stage}")
                session.commit()

            if stage == "discover":
                await _discover(sessions, run_id, vendors, discovery_client)
            elif stage == "scrape":
                with sessions() as session:
                    run = session.get(Run, run_id)
                    if not session.scalar(select(func.count()).select_from(FetchJob).where(FetchJob.run_id == run_id)):
                        vendor_ids = list(session.scalars(select(Vendor.id).where(Vendor.slug.in_(vendors))))
                        created = queue.enqueue(
                            session, run, vendor_ids=vendor_ids, limit_per_vendor=params.get("limit"),
                            force=bool(params.get("force")), url_ids=params.get("url_ids"), now=clock.now(),
                            refresh_days=lambda slug, page_type: load_site(slug).refresh_days(page_type),
                        )
                        reasons = queue.queue_reasons(session, run_id)
                        detail = ", ".join(f"{count} {reason}" for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]))
                        queue.add_event(session, run_id, "queued_urls", f"{created} URLs queued" + (f" ({detail})" if detail else ""))
                        session.commit()
                status = await run_scrape(sessions, run_id, [load_site(v) for v in vendors], scrape_client, clock=clock, stop=stop)
                if status != "done":
                    return status
                if index + 1 < len(stages):  # more stages follow: the run is not finished yet
                    with sessions() as session:
                        run = session.get(Run, run_id)
                        run.status, run.finished_at = "running", None
                        session.commit()
            elif stage == "analyze":
                def work() -> None:
                    with sessions() as session:
                        analyze(session, session.get(Run, run_id))
                        session.commit()

                await asyncio.to_thread(work)
            index += 1
    except Exception as exc:  # a stage blew up: record why, leave the run inspectable
        with sessions() as session:
            set_run_status(session, run_id, "failed", "failed", f"{type(exc).__name__}: {exc}"[:2000])
            session.commit()
        traceback.print_exc()
        return "failed"

    with sessions() as session:
        run = session.get(Run, run_id)
        if run.status == "running":
            run.status, run.finished_at = "done", clock.now()
            queue.add_event(session, run_id, "finished", "Done")
            session.commit()
        return run.status


def heartbeat(session: Session, current_run: int | None) -> None:
    state = session.get(AppState, "worker")
    if state is None:
        state = AppState(key="worker")
        session.add(state)
    state.value_json = {"run_id": current_run, "at": utcnow().isoformat()}
    state.updated_at = utcnow()
    session.commit()


async def run_worker(sessions: sessionmaker, firecrawl_url: str, stop: asyncio.Event, poll_seconds: float = 5.0) -> None:
    """Take runs until told to stop. Meant to be the single long-running worker process."""
    from cwc.firecrawl_client import AsyncFirecrawl, FirecrawlClient

    scrape_client = AsyncFirecrawl(firecrawl_url)
    discovery_client = FirecrawlClient(firecrawl_url)
    current: dict[str, int | None] = {"run": None}

    async def beat() -> None:
        while not stop.is_set():
            with sessions() as session:
                heartbeat(session, current["run"])
            try:
                await asyncio.wait_for(stop.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass

    beater = asyncio.create_task(beat())
    try:
        while not stop.is_set():
            with sessions() as session:
                run = next_run(session)
                run_id = run.id if run else None
            if run_id is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
                except asyncio.TimeoutError:
                    pass
                continue
            current["run"] = run_id
            print(f"worker: executing run {run_id}", flush=True)
            status = await execute_run(sessions, run_id, discovery_client, scrape_client, stop=stop)
            print(f"worker: run {run_id} is {status}", flush=True)
            current["run"] = None
            if status == "paused":  # Firecrawl is down: do not spin on the health check
                try:
                    await asyncio.wait_for(stop.wait(), timeout=60)
                except asyncio.TimeoutError:
                    pass
    finally:
        beater.cancel()
        await scrape_client.aclose()

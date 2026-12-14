"""Command line: init-db, discover, inventory, sample, scrape, collect, analyze, terms, status, pause, resume, cancel, retry-failed."""

from __future__ import annotations

import asyncio
import signal
from datetime import date
from typing import Annotated, Optional

import typer
from sqlalchemy import select

from cwc.config import Settings, load_site, site_slugs
from cwc.db import make_engine, session_factory, upgrade_to_head
from cwc.discovery.run import discover_site, finish_run, start_run
from cwc import queue
from cwc.firecrawl_client import AsyncFirecrawl, FirecrawlClient, FirecrawlUnavailable
from cwc.models import Run, RunEvent, Vendor
from cwc.scraper import run_scrape
from cwc.inventory import inventory as build_inventory
from cwc.inventory import sample_included

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Competitive word clouds: collection and analysis.")

VendorOption = Annotated[Optional[list[str]], typer.Option("--vendor", "-v", help="Vendor slug; repeat for several. Default: all.")]


def safe_url(database_url: str) -> str:
    """The database URL with its password masked, for logs."""
    from sqlalchemy.engine import make_url

    return make_url(database_url).render_as_string(hide_password=True)


def _vendors(chosen: list[str] | None) -> list[str]:
    known = site_slugs()
    for slug in chosen or []:
        if slug not in known:
            raise typer.BadParameter(f"unknown vendor {slug!r}; known: {', '.join(known)}")
    return chosen or known


def _session():
    settings = Settings.from_env()
    upgrade_to_head(settings.database_url)
    return session_factory(make_engine(settings.database_url))()


@app.command("init-db")
def init_db() -> None:
    """Create or migrate the database."""
    settings = Settings.from_env()
    upgrade_to_head(settings.database_url)
    typer.echo(f"Database ready: {safe_url(settings.database_url)}")


@app.command()
def discover(
    vendor: VendorOption = None,
    today: Annotated[Optional[str], typer.Option(help="Run date (YYYY-MM-DD) used for the 6-month window. Default: today.")] = None,
) -> None:
    """Read robots.txt and sitemaps, and store one include/exclude decision per URL."""
    if not _discover(_vendors(vendor), today):
        raise typer.Exit(1)


def _discover(slugs: list[str], today: str | None) -> bool:
    """Run discovery for these vendors and print the inventory. False when any site had an error."""
    settings = Settings.from_env()
    if not settings.firecrawl_url:
        typer.echo("FIRECRAWL_URL is not set", err=True)
        raise typer.Exit(2)
    client = FirecrawlClient(settings.firecrawl_url)
    if not client.healthy():
        typer.echo(f"Firecrawl does not answer at {settings.firecrawl_url}; nothing was requested", err=True)
        raise typer.Exit(1)
    failed = False
    with _session() as session:
        run = start_run(session, "discover", date.fromisoformat(today) if today else None, {"vendors": slugs})
        session.commit()
        typer.echo(f"Run {run.id}: blog window {run.window_start} to {run.window_end}")
        errors: dict[str, list[str]] = {}
        try:
            for slug in slugs:
                site = load_site(slug)
                client.min_interval = site.min_seconds_per_request
                stats = discover_site(session, site, client, run)
                session.commit()
                typer.echo(f"{slug}: {stats.fetched_sitemaps} sitemaps, {stats.urls_seen} URLs, {stats.urls_new} new")
                for error in stats.errors:
                    typer.echo(f"  ERROR {error}", err=True)
                if stats.errors:
                    errors[slug] = stats.errors
        except FirecrawlUnavailable as exc:
            session.rollback()
            errors["firecrawl"] = [str(exc)]
            typer.echo(f"Firecrawl stopped answering: {exc}", err=True)
        failed = bool(errors)
        run.params_json = {**run.params_json, "errors": errors}
        finish_run(session, run, "failed" if failed else "done")
        session.commit()
        _print_inventory(session, slugs)
    return not failed


def _print_inventory(session, slugs: list[str]) -> None:
    data = build_inventory(session)
    for slug in slugs:
        inv = data.get(slug)
        if inv is None:
            typer.echo(f"\n{slug}: no URLs in the inventory")
            continue
        typer.echo(f"\n{slug}: {inv.total} URLs, {inv.included} included, {inv.excluded} excluded")
        typer.echo("  included by page type:")
        for name, count in inv.included_by_type.most_common():
            typer.echo(f"    {name:<22}{count:>6}")
        typer.echo("  excluded by reason:")
        for name, count in inv.excluded_by_reason.most_common():
            typer.echo(f"    {name:<22}{count:>6}")


@app.command()
def inventory(vendor: VendorOption = None) -> None:
    """Totals per vendor: included by page type, excluded by reason."""
    with _session() as session:
        _print_inventory(session, _vendors(vendor))


@app.command()
def sample(
    vendor: VendorOption = None,
    n: Annotated[int, typer.Option(help="URLs per vendor.")] = 30,
    seed: Annotated[int, typer.Option(help="Same seed, same sample.")] = 0,
) -> None:
    """Random sample of included URLs per vendor, for a manual check of the rules."""
    with _session() as session:
        for slug in _vendors(vendor):
            typer.echo(f"\n{slug} (seed {seed})")
            for url in sample_included(session, slug, n=n, seed=seed):
                typer.echo(f"  {url.page_type or 'other':<12} {url.url}")


def _latest_scrape_run(session, run_id: int | None = None) -> Run | None:
    if run_id is not None:
        return session.get(Run, run_id)
    return session.scalar(select(Run).where(Run.kind.in_(("scrape", "full"))).order_by(Run.id.desc()).limit(1))


def _last_event_kind(session, run_id: int) -> str | None:
    return session.scalar(select(RunEvent.kind).where(RunEvent.run_id == run_id).order_by(RunEvent.id.desc()).limit(1))


def resumable_run(session) -> Run | None:
    """The latest scrape run, if it should be picked up again without being asked.

    That is a run that was interrupted or killed, or one that paused itself because Firecrawl was
    down. A run paused by hand stays paused until `cwc resume`.
    """
    run = _latest_scrape_run(session)
    if run is None:
        return None
    if run.status in ("running", "interrupted"):
        return run
    if run.status == "paused" and _last_event_kind(session, run.id) == "firecrawl_down":
        return run
    return None


def _print_progress(session, run: Run) -> None:
    typer.echo(f"Run {run.id} ({run.kind}): {run.status}, window {run.window_start} to {run.window_end}")
    for slug, states in sorted(queue.progress(session, run.id).items()):
        total = sum(states.values())
        parts = ", ".join(f"{name} {states[name]}" for name in ("done", "excluded", "failed", "pending", "retry_wait", "in_progress") if name in states)
        typer.echo(f"  {slug:<10} {total:>5} jobs: {parts}")


async def _scrape(sessions, run_id: int, slugs: list[str], firecrawl_url: str, report_every: float) -> str:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)  # finish the requests in flight, then leave the run resumable

    async def report() -> None:
        while True:
            await asyncio.sleep(report_every)
            with sessions() as session:
                _print_progress(session, session.get(Run, run_id))

    client = AsyncFirecrawl(firecrawl_url)
    reporter = asyncio.create_task(report())
    try:
        return await run_scrape(sessions, run_id, [load_site(s) for s in slugs], client, stop=stop)
    finally:
        reporter.cancel()
        await client.aclose()


def _run_scrape_command(run_id: int, report_every: float) -> None:
    settings = Settings.from_env()
    if not settings.firecrawl_url:
        typer.echo("FIRECRAWL_URL is not set", err=True)
        raise typer.Exit(2)
    sessions = session_factory(make_engine(settings.database_url))
    with sessions() as session:
        slugs = session.get(Run, run_id).params_json.get("vendors") or site_slugs()
    status = asyncio.run(_scrape(sessions, run_id, slugs, settings.firecrawl_url, report_every))
    with sessions() as session:
        run = session.get(Run, run_id)
        _print_progress(session, run)
        for event in session.scalars(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id.desc()).limit(5)):
            typer.echo(f"  event {event.at:%Y-%m-%d %H:%M:%S} {event.kind}: {event.message}")
    raise typer.Exit(0 if status == "done" else 1)


@app.command()
def scrape(
    vendor: VendorOption = None,
    limit: Annotated[Optional[int], typer.Option(help="At most this many URLs per vendor (for trial runs).")] = None,
    new: Annotated[bool, typer.Option("--new", help="Start a new run even if an unfinished one exists.")] = False,
    force: Annotated[bool, typer.Option("--force", help="Queue URLs that already have a document too.")] = False,
    today: Annotated[Optional[str], typer.Option(help="Run date (YYYY-MM-DD) for the 6-month window. Default: today.")] = None,
    report_every: Annotated[float, typer.Option(help="Seconds between progress lines.")] = 60.0,
) -> None:
    """Scrape the included URLs. Resumes the latest unfinished run if there is one."""
    with _session() as session:
        run = None if new else resumable_run(session)
        latest = _latest_scrape_run(session)
        if run is None and not new and latest is not None and latest.status == "paused":
            typer.echo(f"Run {latest.id} was paused by hand. Use `cwc resume {latest.id}`, or `cwc scrape --new`.", err=True)
            raise typer.Exit(1)
        if run is not None:
            typer.echo(f"Resuming run {run.id} ({run.status})")
        else:
            slugs = _vendors(vendor)
            vendor_ids = list(session.scalars(select(Vendor.id).where(Vendor.slug.in_(slugs))))
            run = start_run(session, "scrape", date.fromisoformat(today) if today else None, {"vendors": slugs, "limit": limit, "force": force})
            created = queue.enqueue(session, run, vendor_ids=vendor_ids, limit_per_vendor=limit, force=force,
                                    refresh_days=lambda slug, page_type: load_site(slug).refresh_days(page_type))
            queue.add_event(session, run.id, "started", f"{created} URLs queued for {', '.join(slugs)}")
            session.commit()
            typer.echo(f"Run {run.id}: {created} URLs queued")
        run_id = run.id
    _run_scrape_command(run_id, report_every)


@app.command()
def collect(
    vendor: VendorOption = None,
    report_every: Annotated[float, typer.Option(help="Seconds between progress lines.")] = 60.0,
) -> None:
    """Discover, then scrape: the whole collection in one command (what the cluster job runs).

    If a scrape run is unfinished, it is resumed and discovery is skipped, so a restarted pod carries
    on where the last one stopped.
    """
    with _session() as session:
        unfinished = resumable_run(session)
        latest = _latest_scrape_run(session)
        if unfinished is None and latest is not None and latest.status == "paused":
            typer.echo(f"Run {latest.id} was paused by hand; nothing to do until `cwc resume {latest.id}`.")
            raise typer.Exit(0)
    if unfinished is None:
        if not _discover(_vendors(vendor), None):
            typer.echo("Discovery had errors (see above); scraping what the inventory has.", err=True)
    scrape(vendor=vendor, limit=None, new=False, force=False, today=None, report_every=report_every)


@app.command()
def resume(
    run_id: Annotated[Optional[int], typer.Argument(help="Run to resume. Default: the latest scrape run.")] = None,
    report_every: Annotated[float, typer.Option(help="Seconds between progress lines.")] = 60.0,
) -> None:
    """Resume a paused or interrupted run."""
    with _session() as session:
        run = _latest_scrape_run(session, run_id)
        if run is None or run.status in ("done", "cancelled"):
            typer.echo("No run to resume.", err=True)
            raise typer.Exit(1)
        queue.add_event(session, run.id, "resumed", f"Resumed (was {run.status})")
        run.status = "running"
        session.commit()
        run_id = run.id
    _run_scrape_command(run_id, report_every)


def _set_status(run_id: int | None, status: str, kind: str, message: str) -> None:
    with _session() as session:
        run = _latest_scrape_run(session, run_id)
        if run is None or run.status in ("done", "cancelled"):
            typer.echo("No unfinished run.", err=True)
            raise typer.Exit(1)
        run.status = status
        queue.add_event(session, run.id, kind, message)
        session.commit()
        typer.echo(f"Run {run.id}: {status}. Workers stop after the request they are on.")


@app.command()
def pause(run_id: Annotated[Optional[int], typer.Argument()] = None) -> None:
    """Pause a run; a running scraper notices between URLs."""
    _set_status(run_id, "paused", "paused", "Paused by hand")


@app.command()
def cancel(run_id: Annotated[Optional[int], typer.Argument()] = None) -> None:
    """Cancel a run for good. Finished documents are kept."""
    _set_status(run_id, "cancelled", "cancelled", "Cancelled by hand")


@app.command("retry-failed")
def retry_failed(run_id: Annotated[Optional[int], typer.Argument()] = None) -> None:
    """Put a run's failed jobs back in the queue; then `cwc resume`."""
    with _session() as session:
        run = _latest_scrape_run(session, run_id)
        if run is None:
            typer.echo("No scrape run.", err=True)
            raise typer.Exit(1)
        count = queue.resubmit_failed(session, run.id)
        if count and run.status == "done":
            run.status, run.finished_at = "interrupted", None
        session.commit()
        typer.echo(f"Run {run.id}: {count} failed jobs back in the queue")


@app.command()
def status(run_id: Annotated[Optional[int], typer.Argument()] = None) -> None:
    """Progress of a scrape run per vendor, and its latest events."""
    with _session() as session:
        run = _latest_scrape_run(session, run_id)
        if run is None:
            typer.echo("No scrape run yet.")
            return
        _print_progress(session, run)
        for event in session.scalars(select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.id.desc()).limit(10)):
            typer.echo(f"  event {event.at:%Y-%m-%d %H:%M:%S} {event.kind}: {event.message}")


def _load_synonyms(session=None):
    """Synonyms from config/synonyms.yaml plus the ones added from the UI (the `synonyms` table)."""
    import yaml

    from cwc.config import ROOT
    from cwc.models import Synonym
    from cwc.nlp import Synonyms
    from cwc.pipeline import synonyms_fingerprint

    mapping = yaml.safe_load((ROOT / "config" / "synonyms.yaml").read_text()) or {}
    mapping = {str(k): [str(v) for v in vs] for k, vs in mapping.items()}
    if session is not None:
        for row in session.scalars(select(Synonym)):
            mapping.setdefault(row.canonical, []).append(row.variant)
    return Synonyms(mapping), synonyms_fingerprint(mapping)


def _load_products():
    import yaml

    from cwc.config import ROOT
    from cwc.nlp import ProductNames

    path = ROOT / "config" / "products.yaml"
    catalog = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    return {slug: ProductNames([str(n) for n in names or []]) for slug, names in catalog.items()}


def _analysis_run(session) -> Run:
    """The run whose 6-month window the analysis uses (the latest collection)."""
    from cwc.worker import analysis_window_run

    return analysis_window_run(session)


def _print_top(rows, vendor: str, top: int, view: str, page_types: set[str] | None) -> None:
    from cwc.analysis import drop_subsumed, mixed_view, slice_terms

    terms = slice_terms(rows, vendor, page_types)
    if view == "mixed":
        terms = mixed_view(terms)
    elif view == "words":
        terms = {k: v for k, v in terms.items() if v.n == 1}
    elif view == "phrases":
        terms = drop_subsumed({k: v for k, v in terms.items() if v.n > 1})
    ranked = sorted(terms.items(), key=lambda kv: (-kv[1].tf_capped, kv[0]))[:top]
    typer.echo(f"\n{vendor}: top {len(ranked)} ({view}), weight = occurrences capped at 5 per page")
    for rank, (term, t) in enumerate(ranked, 1):
        typer.echo(f"  {rank:>3}. {term:<34}{t.tf_capped:>7}  pages {t.df:>5}  raw {t.tf:>7}")


@app.command()
def analyze(
    vendor: VendorOption = None,
    top: Annotated[int, typer.Option(help="Terms to print per vendor.")] = 20,
    skip_process: Annotated[bool, typer.Option("--skip-process", help="Only count; do not clean or tokenize.")] = False,
) -> None:
    """Clean and tokenize new or changed documents, then count terms with the default settings."""
    from cwc.analysis import AnalysisConfig, load_stoplists, run_analysis, stored_rows
    from cwc.nlp import load_nlp
    from cwc.pipeline import process_documents

    with _session() as session:
        if not skip_process:
            synonyms, version = _load_synonyms(session)
            typer.echo("Cleaning and tokenizing documents...")
            stats = process_documents(
                session, load_nlp(), synonyms, version,
                progress=lambda done, total: typer.echo(f"  {done}/{total}") if done % 500 == 0 else None,
                sites={slug: load_site(slug) for slug in site_slugs()},
                products=_load_products(),
            )
            typer.echo(f"Documents: {stats.seen} current, {stats.processed} (re)processed, {stats.non_english} not English, {stats.dated} newly dated")
        analysis = run_analysis(session, _analysis_run(session), load_stoplists(session), AnalysisConfig())
        rows = stored_rows(session, analysis)
        typer.echo(f"Analysis {analysis.id}: {analysis.config_json.get('documents')} documents, {len(rows)} term rows")
        for slug in _vendors(vendor):
            _print_top(rows, slug, top, "mixed", None)


@app.command()
def terms(
    vendor: VendorOption = None,
    top: Annotated[int, typer.Option(help="Terms per vendor.")] = 50,
    view: Annotated[str, typer.Option(help="mixed, words or phrases.")] = "mixed",
    types: Annotated[Optional[str], typer.Option(help="Comma-separated page types to include, e.g. product,solution,blog. Default: all.")] = None,
    show: Annotated[Optional[str], typer.Option(help="Comma-separated layers to switch OFF (show their words): web, marketing, brands, persons.")] = None,
    distinctive_terms: Annotated[bool, typer.Option("--distinctive", help="Terms that set each vendor apart from the other two.")] = False,
    press_history: Annotated[bool, typer.Option("--press-history", help="Count press releases of every year, not only the last 6 months.")] = False,
) -> None:
    """Top terms per vendor from the stored tokens. Changing layers recounts; nothing is scraped or re-tokenized."""
    from cwc.analysis import LAYERS, AnalysisConfig, distinctive, load_stoplists, run_analysis, stored_rows

    off = {x.strip() for x in (show or "").split(",") if x.strip()}
    unknown = off - set(LAYERS)
    if unknown or view not in ("mixed", "words", "phrases"):
        raise typer.BadParameter(f"unknown layer or view; layers: {', '.join(LAYERS)}; views: mixed, words, phrases")
    page_types = {x.strip() for x in types.split(",")} if types else None
    with _session() as session:
        config = AnalysisConfig(layers=frozenset(set(LAYERS) - off), **({"recent_only": frozenset()} if press_history else {}))
        analysis = run_analysis(session, _analysis_run(session), load_stoplists(session), config)
        rows = stored_rows(session, analysis)
        for slug in _vendors(vendor):
            if distinctive_terms:
                typer.echo(f"\n{slug}: most distinctive terms against the other vendors")
                for rank, (term, score) in enumerate(distinctive(rows, slug, top=top, page_types=page_types), 1):
                    typer.echo(f"  {rank:>3}. {term:<34}{score:>7.1f}")
            else:
                _print_top(rows, slug, top, view, page_types)


@app.command()
def enqueue(
    kind: Annotated[str, typer.Argument(help="discover, scrape, analyze or full (all three in order).")],
    vendor: VendorOption = None,
    limit: Annotated[Optional[int], typer.Option(help="At most this many URLs per vendor.")] = None,
) -> None:
    """Request a run; the worker executes it. This is what the schedules call."""
    from cwc.worker import request_run

    with _session() as session:
        try:
            run = request_run(session, kind, _vendors(vendor) if vendor else None, params={"limit": limit} if limit else None)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        session.commit()
        typer.echo(f"Run {run.id} ({kind}) requested")


@app.command()
def worker() -> None:
    """Execute requested runs, one at a time, until stopped. Run exactly one of these."""
    from cwc.worker import run_worker

    settings = Settings.from_env()
    if not settings.firecrawl_url:
        typer.echo("FIRECRAWL_URL is not set", err=True)
        raise typer.Exit(2)
    upgrade_to_head(settings.database_url)
    sessions = session_factory(make_engine(settings.database_url))

    async def main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        typer.echo("worker: waiting for runs")
        await run_worker(sessions, settings.firecrawl_url, stop)
        typer.echo("worker: stopped")

    asyncio.run(main())


@app.command()
def web(
    host: Annotated[str, typer.Option()] = "0.0.0.0",
    port: Annotated[int, typer.Option()] = 8000,
) -> None:
    """Serve the web UI."""
    import uvicorn

    upgrade_to_head(Settings.from_env().database_url)
    uvicorn.run("web.main:app", host=host, port=port, log_level="info")


if __name__ == "__main__":
    app()

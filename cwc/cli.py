"""Command line: init-db, discover, inventory, sample. (scrape, analyze, run, status come in later phases.)"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Optional

import typer

from cwc.config import Settings, load_site, site_slugs
from cwc.db import make_engine, session_factory, upgrade_to_head
from cwc.discovery.run import discover_site, finish_run, start_run
from cwc.firecrawl_client import FirecrawlClient, FirecrawlUnavailable
from cwc.inventory import inventory as build_inventory
from cwc.inventory import sample_included

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Competitive word clouds: collection and analysis.")

VendorOption = Annotated[Optional[list[str]], typer.Option("--vendor", "-v", help="Vendor slug; repeat for several. Default: all.")]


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
    typer.echo(f"Database ready: {settings.database_url}")


@app.command()
def discover(
    vendor: VendorOption = None,
    today: Annotated[Optional[str], typer.Option(help="Run date (YYYY-MM-DD) used for the 6-month window. Default: today.")] = None,
) -> None:
    """Read robots.txt and sitemaps, and store one include/exclude decision per URL."""
    settings = Settings.from_env()
    if not settings.firecrawl_url:
        typer.echo("FIRECRAWL_URL is not set", err=True)
        raise typer.Exit(2)
    client = FirecrawlClient(settings.firecrawl_url)
    if not client.healthy():
        typer.echo(f"Firecrawl does not answer at {settings.firecrawl_url}; nothing was requested", err=True)
        raise typer.Exit(1)
    slugs = _vendors(vendor)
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
    if failed:
        raise typer.Exit(1)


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


if __name__ == "__main__":
    app()

"""Discovery: robots.txt, then sitemaps, then one decision per URL stored in the inventory."""

from __future__ import annotations

import calendar
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from cwc.config import SiteConfig
from cwc.discovery.sitemap import SitemapEntry, parse_sitemap
from cwc.firecrawl_client import BlockedError, ScrapeResult
from cwc.models import Run, Url, Vendor, utcnow
from cwc.robots import Robots
from cwc.rules import normalize_url


@dataclass
class DiscoveryStats:
    site: str
    fetched_sitemaps: int = 0
    urls_seen: int = 0
    urls_new: int = 0
    urls_removed: int = 0
    decisions: Counter = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)


def six_months_before(day: date) -> date:
    month = day.month - 6
    year = day.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def start_run(session: Session, kind: str, today: date | None = None, params: dict | None = None) -> Run:
    today = today or date.today()
    run = Run(kind=kind, window_start=six_months_before(today), window_end=today, params_json=params or {})
    session.add(run)
    session.flush()
    return run


def finish_run(session: Session, run: Run, status: str) -> None:
    run.status, run.finished_at = status, utcnow()
    session.flush()


def ensure_vendor(session: Session, site: SiteConfig) -> Vendor:
    vendor = session.scalar(select(Vendor).where(Vendor.slug == site.slug))
    if vendor is None:
        vendor = Vendor(slug=site.slug)
        session.add(vendor)
    vendor.name, vendor.base_url, vendor.rules_file = site.name, site.base_url, site.rules_file
    session.flush()
    return vendor


def _fetch(client, url: str, site: SiteConfig) -> ScrapeResult | str:
    """Return the result, or a one-line description of why the URL could not be read."""
    try:
        result = client.scrape(url, **site.scrape_options)
    except BlockedError:
        return f"{url}: the site refused the request (block page)"
    if result.blocked:
        return f"{url}: the site refused the request (block page)"
    if not result.ok:
        return f"{url}: Firecrawl error: {result.error}"
    return result


def read_robots(client, site: SiteConfig) -> Robots | str:
    url = site.base_url + "/robots.txt"
    result = _fetch(client, url, site)
    if isinstance(result, str):
        return result
    if result.status in (404, 410):
        return Robots("")  # no robots.txt: nothing is disallowed
    if not Robots.looks_like_robots(result.text):
        return f"{url}: the answer is not a robots.txt file (status {result.status})"
    return Robots(result.text)


def collect_entries(client, site: SiteConfig, robots: Robots, stats: DiscoveryStats) -> list[SitemapEntry]:
    host = urlsplit(site.base_url).netloc
    queue = [(source.url, source.follow) for source in site.sitemaps]
    seen: set[str] = set()
    entries: list[SitemapEntry] = []
    while queue:
        url, follow = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        if not robots.allows(url):
            stats.errors.append(f"{url}: robots.txt disallows this sitemap")
            continue
        result = _fetch(client, url, site)
        if isinstance(result, str):
            stats.errors.append(result)
            continue
        if result.status not in (None, 200):
            stats.errors.append(f"{url}: HTTP {result.status}")
            continue
        sitemap = parse_sitemap(result.text)
        stats.fetched_sitemaps += 1
        if sitemap.kind == "sitemapindex":
            for child in sitemap.entries:
                if urlsplit(child.loc).netloc == host and (follow is None or re.search(follow, child.loc)):
                    queue.append((child.loc, follow))
        elif sitemap.kind == "urlset":
            entries.extend(sitemap.entries)
        else:
            stats.errors.append(f"{url}: not a sitemap")
    return entries


def discover_site(session: Session, site: SiteConfig, client, run: Run) -> DiscoveryStats:
    """Fill or refresh the URL inventory of one site. Requests nothing if robots.txt cannot be read."""
    stats = DiscoveryStats(site.slug)
    vendor = ensure_vendor(session, site)
    robots = read_robots(client, site)
    if isinstance(robots, str):
        stats.errors.append(robots)
        return stats
    asked = robots.crawl_delay()
    if asked is not None and asked > site.min_seconds_per_request:
        # We promised to honor robots.txt: stop here until the site's YAML is slowed down to match.
        stats.errors.append(
            f"{site.slug}: robots.txt asks for Crawl-delay: {asked:g} seconds, but the configured pace is one request every "
            f"{site.min_seconds_per_request:g} seconds; set scrape.min_seconds_per_request to at least {asked:g}"
        )
        return stats

    window = (run.window_start, run.window_end)
    existing = {u.url_norm: u for u in session.scalars(select(Url).where(Url.vendor_id == vendor.id))}
    seen_this_run: set[str] = set()
    for entry in collect_entries(client, site, robots, stats):
        norm = normalize_url(entry.loc)
        if norm in seen_this_run:
            continue
        seen_this_run.add(norm)
        decision = site.rules.classify(entry.loc, lastmod=entry.lastmod, hreflang=entry.hreflang, window=window, robots=robots)
        row = existing.get(norm)
        if row is None:
            row = Url(vendor_id=vendor.id, url=entry.loc, url_norm=norm, source="sitemap", first_seen_run=run.id)
            session.add(row)
            stats.urls_new += 1
        row.sitemap_lastmod = entry.lastmod
        row.last_seen_run = run.id
        if row.validation_reason and not row.manual_override:
            # dropped after scraping; the sitemap cannot know that, so the earlier verdict stands
            row.decision, row.exclude_reason = "exclude", row.validation_reason
            row.page_type = decision.page_type or row.page_type
        elif not row.manual_override:
            row.decision, row.exclude_reason = decision.decision, decision.exclude_reason
            row.page_type, row.lang_guess = decision.page_type, decision.lang_guess
            if decision.published_at and row.date_source in (None, "url_path"):
                row.published_at, row.date_source = decision.published_at, decision.date_source
        stats.decisions[(row.decision, row.exclude_reason or row.page_type)] += 1
    stats.urls_seen = len(seen_this_run)
    _mark_removed(existing, seen_this_run, stats)
    session.flush()
    return stats


def _mark_removed(existing: dict[str, Url], seen: set[str], stats: DiscoveryStats) -> None:
    """Flag URLs the site no longer lists, and unflag the ones that came back. Rows are never deleted.

    Only a clean, plausible discovery may remove anything: a sitemap that failed to load, or that
    suddenly lists under half of what we know, says more about the fetch than about the site.
    """
    for norm, row in existing.items():
        if norm in seen and row.removed_at is not None:
            row.removed_at = None
    if stats.errors:
        return
    active = [row for row in existing.values() if row.removed_at is None and row.source == "sitemap"]
    if active and len(seen) < 0.5 * len(active):
        stats.errors.append(
            f"{stats.site}: the sitemaps list far fewer URLs ({len(seen)}) than the inventory ({len(active)}); nothing was marked as removed"
        )
        return
    now = utcnow()
    for row in active:
        if row.url_norm not in seen:
            row.removed_at = now
            stats.urls_removed += 1

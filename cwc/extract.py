"""Post-scrape validation (PLAN.md pipeline step 4) and the facts read from a scraped page.

Boilerplate removal and language detection on the cleaned text belong to Phase 3.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable

from cwc.config import SiteConfig
from cwc.firecrawl_client import ScrapeResult
from cwc.rules import normalize_url

MIN_WORDS = 80
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
# No word boundary before the month: Rubrik prints "TechnologyNov 13, 202612 min read".
VISIBLE_DATE = re.compile(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d{2})")
CANONICAL = re.compile(r"<link\b[^>]*\brel=[\"']canonical[\"'][^>]*>", re.I)
HREF = re.compile(r"\bhref=[\"']([^\"']+)[\"']", re.I)
HTML_LANG = re.compile(r"<html\b[^>]*\blang=[\"']?([A-Za-z_-]+)", re.I)


@dataclass(frozen=True)
class Outcome:
    keep: bool
    reason: str | None = None
    title: str | None = None
    canonical: str | None = None
    lang: str | None = None
    published_at: date | None = None
    date_source: str | None = None
    word_count: int = 0


def publish_date(result: ScrapeResult) -> tuple[date, str] | None:
    """Publish date of a post: the meta tag when the site has one, else the date shown at the top.

    Modification dates (article:modified_time, "Last updated") are never used.
    """
    for key in ("article:published_time", "publishedTime"):
        value = result.metadata.get(key)
        if isinstance(value, str) and value:
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).date(), "meta"
            except ValueError:
                pass
    match = VISIBLE_DATE.search(result.markdown[:1500])
    if match:
        try:
            return date(int(match.group(3)), MONTHS[match.group(1).lower()], int(match.group(2))), "visible"
        except ValueError:
            return None
    return None


def canonical_url(result: ScrapeResult) -> str | None:
    tag = CANONICAL.search(result.raw_html)
    if tag and (href := HREF.search(tag.group(0))):
        return href.group(1).strip()
    return None


def declared_language(result: ScrapeResult) -> str | None:
    """Language the page declares: <html lang>, then the meta tags some templates use instead."""
    if match := HTML_LANG.search(result.raw_html[:5000]):
        return match.group(1).lower()
    for key in ("language", "lang", "og:locale", "ogLocale"):
        value = result.metadata.get(key)
        if isinstance(value, str) and value:
            return value.lower().replace("_", "-")
    return None


def validate(
    result: ScrapeResult,
    url_row,
    site: SiteConfig,
    window: tuple[date, date],
    is_known_url: Callable[[str], bool],
) -> Outcome:
    """Decide whether a scraped page is kept. `is_known_url(url_norm)` says if another inventory URL has that key."""
    own = normalize_url(url_row.url)
    final = result.final_url or url_row.url
    redirected = normalize_url(final) != own
    if redirected:
        target = site.rules.classify(final)
        if target.decision == "exclude":
            return Outcome(False, f"redirected_to_{target.exclude_reason}")

    lang = declared_language(result)
    if lang and not lang.startswith("en"):
        return Outcome(False, "language", lang=lang)

    canonical = canonical_url(result) or (final if redirected else None)
    if canonical:
        if site.rules.classify(canonical).exclude_reason == "language":
            return Outcome(False, "language", lang=lang, canonical=canonical)
        if normalize_url(canonical) == own:
            canonical = None
        elif is_known_url(normalize_url(canonical)):
            return Outcome(False, "duplicate_of_canonical", lang=lang, canonical=canonical)

    words = len(result.markdown.split())
    title = result.metadata.get("title") if isinstance(result.metadata.get("title"), str) else None
    published, source = None, None
    if url_row.page_type == site.rules.blog_type:
        if found := publish_date(result):
            published, source = found
            if not (window[0] <= published <= window[1]):
                return Outcome(False, "blog_outside_window", title, canonical, lang, published, source, words)
    if words < MIN_WORDS:
        return Outcome(False, "too_short", title, canonical, lang, published, source, words)
    return Outcome(True, None, title, canonical, lang, published, source, words)

"""Settings from the environment and site rules from config/sites/*.yaml."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from cwc.rules import SiteRules

ROOT = Path(__file__).resolve().parent.parent
SITES_DIR = ROOT / "config" / "sites"


@dataclass(frozen=True)
class Settings:
    firecrawl_url: str | None
    database_url: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            firecrawl_url=os.environ.get("FIRECRAWL_URL"),
            database_url=os.environ.get("DATABASE_URL", f"sqlite:///{ROOT / 'data' / 'cwc.sqlite3'}"),
        )


@dataclass(frozen=True)
class SitemapSource:
    url: str
    follow: str | None = None  # for a sitemap index: regex the child URL must match


@dataclass(frozen=True)
class SiteConfig:
    slug: str
    name: str
    base_url: str
    rules_file: str
    scrape_options: dict[str, Any]
    min_seconds_per_request: float
    parallel: int
    sitemaps: tuple[SitemapSource, ...]
    rules: SiteRules
    refresh_default_days: int = 30
    refresh_by_type: tuple[tuple[str, int], ...] = ()

    def refresh_days(self, page_type: str | None) -> int:
        """After how many days a stored page of this type is fetched again even if the sitemap shows no change."""
        return dict(self.refresh_by_type).get(page_type or "other", self.refresh_default_days)


@lru_cache
def load_site(slug: str) -> SiteConfig:
    path = SITES_DIR / f"{slug}.yaml"
    spec = yaml.safe_load(path.read_text())
    scrape = spec.get("scrape") or {}
    return SiteConfig(
        slug=spec["slug"],
        name=spec["name"],
        base_url=spec["base_url"].rstrip("/"),
        rules_file=str(path.relative_to(ROOT)),
        scrape_options=scrape.get("options") or {},
        min_seconds_per_request=float(scrape.get("min_seconds_per_request", 2)),
        parallel=int(scrape.get("parallel", 1)),
        sitemaps=tuple(SitemapSource(s["url"], s.get("follow")) for s in spec["sitemaps"]),
        rules=SiteRules(spec),
        refresh_default_days=int((spec.get("refresh") or {}).get("default_days", 30)),
        refresh_by_type=tuple(sorted(((spec.get("refresh") or {}).get("by_type") or {}).items())),
    )


def site_slugs() -> list[str]:
    return sorted(p.stem for p in SITES_DIR.glob("*.yaml"))

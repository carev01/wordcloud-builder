"""Shared helpers: fixture loading and a Firecrawl stand-in that replays saved responses."""

import gzip
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from cwc.db import create_all, make_engine
from cwc.firecrawl_client import ScrapeResult
from cwc.models import Base

FIX = Path(__file__).resolve().parent / "fixtures"


def load_response(site: str, name: str) -> dict:
    gz = FIX / site / f"{name}.json.gz"
    if gz.exists():
        return json.loads(gzip.decompress(gz.read_bytes()))
    return json.loads((FIX / site / f"{name}.json").read_text())


def load_urls(site: str, name: str) -> list[dict]:
    return json.loads((FIX / site / f"urls-{name}.json").read_text())


def make_test_engine(tmp_path, name="test"):
    """A fresh, empty database: SQLite in tmp_path, or TEST_DATABASE_URL (e.g. PostgreSQL) when set."""
    import os

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        engine = make_engine(f"sqlite:///{tmp_path / (name + '.sqlite3')}")
    else:
        engine = make_engine(url)
        Base.metadata.drop_all(engine)
    create_all(engine)
    return engine


class ReplayFirecrawl:
    """Answers scrape() from tests/fixtures, the way the real client would. Records every URL asked."""

    def __init__(self, overrides: dict[str, ScrapeResult] | None = None) -> None:
        self.requested: list[str] = []
        self.overrides = overrides or {}

    def scrape(self, url: str, **options) -> ScrapeResult:
        self.requested.append(url)
        if url in self.overrides:
            return self.overrides[url]
        parts = urlsplit(url)
        site = parts.netloc.split(".")[1]
        if parts.path == "/robots.txt":
            name = "robots"
        else:
            name = "sitemap-" + re.sub(r"[^a-z0-9]+", "-", parts.path.lower()).strip("-")
        return ScrapeResult.from_response(url, load_response(site, name))


@pytest.fixture
def replay() -> ReplayFirecrawl:
    return ReplayFirecrawl()

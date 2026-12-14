"""Data model (PLAN.md, "Data model"). Portable SQLAlchemy 2: no SQLite-only types or queries."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator):
    """Timezone-aware datetimes stored as UTC (SQLite would otherwise drop the offset)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; pass a timezone-aware value")
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect):
        if value is None:
            return None
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime, dict[str, Any]: JSON}


class Vendor(Base):
    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    base_url: Mapped[str] = mapped_column(String(500))
    rules_file: Mapped[str] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    urls: Mapped[list["Url"]] = relationship(back_populates="vendor")


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # discover, scrape, analyze, full
    # queued (requested, waiting for the worker), running, paused (by the user or because Firecrawl
    # is down), interrupted (process stopped), done, failed, cancelled
    status: Mapped[str] = mapped_column(String(20), default="running")
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]
    window_start: Mapped[date] = mapped_column(Date)
    window_end: Mapped[date] = mapped_column(Date)
    params_json: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Url(Base):
    """Single inventory of URLs, each with its include or exclude decision."""

    __tablename__ = "urls"
    __table_args__ = (
        Index("ix_urls_vendor_decision", "vendor_id", "decision"),
        Index("ix_urls_vendor_page_type", "vendor_id", "page_type"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"))
    url: Mapped[str] = mapped_column(String(2000))  # as published; this is the form that is fetched
    url_norm: Mapped[str] = mapped_column(String(2000), unique=True)  # dedup key
    canonical_url: Mapped[str | None] = mapped_column(String(2000))
    source: Mapped[str] = mapped_column(String(20))  # sitemap, map, rss, listing
    page_type: Mapped[str | None] = mapped_column(String(30))
    lang_guess: Mapped[str | None] = mapped_column(String(10))
    decision: Mapped[str] = mapped_column(String(10))  # include, exclude
    exclude_reason: Mapped[str | None] = mapped_column(String(40))
    manual_override: Mapped[bool] = mapped_column(Boolean, default=False)
    # set when the page was dropped after scraping (too_short, language, redirect, date); discovery keeps it excluded
    validation_reason: Mapped[str | None] = mapped_column(String(40))
    # when discovery stopped finding the URL in the site's sitemaps; the row and its documents are kept
    removed_at: Mapped[datetime | None]
    sitemap_lastmod: Mapped[datetime | None]
    published_at: Mapped[date | None] = mapped_column(Date)
    date_source: Mapped[str | None] = mapped_column(String(20))  # url_path, meta, visible, rss
    first_seen_run: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    last_seen_run: Mapped[int] = mapped_column(ForeignKey("runs.id"))

    vendor: Mapped[Vendor] = relationship(back_populates="urls")


class RunEvent(Base):
    """Things worth showing on a run: circuit breaker opened, run paused, Firecrawl down."""

    __tablename__ = "run_events"
    __table_args__ = (Index("ix_run_events_run", "run_id", "at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"))
    at: Mapped[datetime] = mapped_column(default=utcnow)
    kind: Mapped[str] = mapped_column(String(30))  # breaker_open, firecrawl_down, paused, interrupted, started, finished
    message: Mapped[str] = mapped_column(Text)
    data_json: Mapped[dict[str, Any]] = mapped_column(default=dict)


class AppState(Base):
    """Small facts shared between processes, such as the worker's heartbeat."""

    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class FetchJob(Base):
    """State of each scrape: this table is the queue (Phase 2)."""

    __tablename__ = "fetch_jobs"
    __table_args__ = (
        UniqueConstraint("url_id", "run_id"),
        Index("ix_fetch_jobs_state_next", "state", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"))
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    state: Mapped[str] = mapped_column(String(20), default="pending")  # pending, in_progress, retry_wait, done, excluded, failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None]
    lease_until: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None]
    reason: Mapped[str | None] = mapped_column(String(20))  # why it was queued: new, changed, aged, retry, forced
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Document(Base):
    """Scraped content; a new row only when content_hash changes."""

    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_url_current", "url_id", "is_current"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"))
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)
    content_hash: Mapped[str] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(String(1000))
    raw_html: Mapped[bytes | None] = mapped_column(LargeBinary)  # compressed
    markdown: Mapped[str | None] = mapped_column(Text)
    clean_text: Mapped[str | None] = mapped_column(Text)
    word_count: Mapped[int | None]
    lang_detected: Mapped[str | None] = mapped_column(String(10))
    lang_confidence: Mapped[float | None] = mapped_column(Float)
    meta_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)


class DocTokens(Base):
    """Content words of a document, ready for counting (Phase 3). Rebuilt when the cleaned text changes."""

    __tablename__ = "doc_tokens"

    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), primary_key=True)
    segments: Mapped[str] = mapped_column(Text)  # one segment per line, tokens separated by spaces
    n_tokens: Mapped[int] = mapped_column(Integer)
    clean_hash: Mapped[str] = mapped_column(String(64))
    nlp_version: Mapped[str] = mapped_column(String(30))


class Analysis(Base):
    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    config_hash: Mapped[str] = mapped_column(String(64))
    config_json: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class TermCount(Base):
    """Analysis output per slice; can always be rebuilt from documents."""

    __tablename__ = "term_counts"

    analysis_id: Mapped[int] = mapped_column(ForeignKey("analyses.id"), primary_key=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), primary_key=True)
    page_type: Mapped[str] = mapped_column(String(30), primary_key=True)
    term: Mapped[str] = mapped_column(String(200), primary_key=True)
    n: Mapped[int] = mapped_column(Integer)  # 1 to 3 words
    tf: Mapped[int] = mapped_column(Integer)
    tf_capped: Mapped[int] = mapped_column(Integer)  # at most PAGE_CAP occurrences counted per page
    tf_mixed: Mapped[int] = mapped_column(Integer, default=0)  # each word occurrence given to one term only
    tf_mixed_capped: Mapped[int] = mapped_column(Integer, default=0)
    df: Mapped[int] = mapped_column(Integer)
    tf_per_10k: Mapped[float] = mapped_column(Float)


class Stopword(Base):
    __tablename__ = "stopwords"
    __table_args__ = (UniqueConstraint("term", "scope"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    term: Mapped[str] = mapped_column(String(200))
    scope: Mapped[str] = mapped_column(String(50))  # global, vendor:<slug>, category:<name>
    reason: Mapped[str | None] = mapped_column(String(200))


class Synonym(Base):
    __tablename__ = "synonyms"

    id: Mapped[int] = mapped_column(primary_key=True)
    variant: Mapped[str] = mapped_column(String(200), unique=True)
    canonical: Mapped[str] = mapped_column(String(200))

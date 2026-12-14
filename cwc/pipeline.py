"""Clean and tokenize stored documents (pipeline steps 5 and 6), only where something changed."""

from __future__ import annotations

import hashlib
import json
import zlib
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from cwc.clean import ARTICLE_TYPES, boilerplate_keys, clean_document, markdown_lines
from cwc.models import DocTokens, Document, Url, Vendor
from cwc.config import SiteConfig
from cwc.extract import publish_date
from cwc.firecrawl_client import ScrapeResult
from cwc.nlp import NLP_VERSION, ProductNames, Synonyms, detect_language, tokenize


@dataclass
class ProcessStats:
    seen: int = 0
    processed: int = 0
    non_english: int = 0
    dated: int = 0  # pages that got a publish date from their stored text


def synonyms_fingerprint(mapping: dict) -> str:
    return hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()[:12]


def process_documents(
    session: Session,
    nlp,
    synonyms: Synonyms,
    synonyms_version: str | None = None,
    progress: Callable[[int, int], None] | None = None,
    batch: int = 50,
    sites: dict[str, SiteConfig] | None = None,
    products: dict[str, ProductNames] | None = None,
) -> ProcessStats:
    """Bring clean_text, detected language and tokens up to date for every current document.

    Boilerplate is judged per site over all its current pages, so one new page can change the
    verdict for others; every page is therefore re-cleaned (cheap), but only pages whose cleaned
    text actually changed are tokenized again (the expensive part).
    """
    version = f"{NLP_VERSION}:{synonyms_version or hashlib.sha256(repr(sorted(synonyms._targets.items())).encode()).hexdigest()[:12]}"
    products = products or {}
    index = session.execute(
        select(Document.id, Vendor.slug, Url.page_type, Url.id)
        .join(Url, Url.id == Document.url_id)
        .join(Vendor, Vendor.id == Url.vendor_id)
        .where(Document.is_current)
        .order_by(Document.id)
    ).all()
    stats = ProcessStats(seen=len(index))

    # pass 1: which lines are boilerplate on each site
    by_vendor: dict[str, list[tuple[str | None, list[str]]]] = defaultdict(list)
    for doc_id, slug, page_type, _url_id in index:
        markdown = session.scalar(select(Document.markdown).where(Document.id == doc_id)) or ""
        by_vendor[slug].append((page_type, markdown_lines(markdown)))
    boilerplate = {slug: boilerplate_keys(docs) for slug, docs in by_vendor.items()}
    del by_vendor

    # pass 2: clean every page, tokenize the ones that changed
    for done, (doc_id, slug, page_type, url_id) in enumerate(index, 1):
        document = session.get(Document, doc_id)
        if sites and slug in sites and (prefer := sites[slug].rules.date_preference(page_type)):
            # dates for pages collected before their type was dated (press releases): read from the stored page
            url = session.get(Url, url_id)
            if url.published_at is None:
                html = zlib.decompress(document.raw_html).decode("utf-8", "replace") if prefer == "jsonld" and document.raw_html else ""
                stored = ScrapeResult(url=url.url, ok=True, markdown=document.markdown or "", raw_html=html, metadata=document.meta_json or {})
                if found := publish_date(stored, prefer):
                    url.published_at, url.date_source = found
                    stats.dated += 1
        raw_html = None
        if page_type in ARTICLE_TYPES and document.raw_html:
            raw_html = zlib.decompress(document.raw_html).decode("utf-8", "replace")
        clean = clean_document(document.markdown or "", raw_html, page_type, boilerplate[slug], document.title)
        names = products.get(slug)
        names_version = hashlib.sha256("|".join(names.names).encode()).hexdigest()[:12] if names else "-"
        clean_hash = hashlib.sha256(f"{version}:{names_version}\n{clean}".encode()).hexdigest()
        tokens = session.get(DocTokens, doc_id)
        if tokens is None or tokens.clean_hash != clean_hash:
            language, confidence = detect_language(clean)
            segments = tokenize(nlp, clean, synonyms, names) if language in (None, "en") else []
            document.clean_text, document.lang_detected, document.lang_confidence = clean, language, confidence
            text = "\n".join(" ".join(segment) for segment in segments)
            n_tokens = sum(len(segment) for segment in segments)
            if tokens is None:
                session.add(DocTokens(document_id=doc_id, segments=text, n_tokens=n_tokens, clean_hash=clean_hash, nlp_version=version))
            else:
                tokens.segments, tokens.n_tokens, tokens.clean_hash, tokens.nlp_version = text, n_tokens, clean_hash, version
            stats.processed += 1
            if language not in (None, "en"):
                stats.non_english += 1
        if done % batch == 0:
            session.commit()
            session.expunge_all()  # keep memory flat: raw HTML is large
            if progress:
                progress(done, len(index))
    session.commit()
    return stats

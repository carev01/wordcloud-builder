"""Cleaning and tokenizing stored documents, end to end on the saved pages."""

import zlib

import pytest
from conftest import load_response, make_test_engine
from sqlalchemy import func, select

from cwc.db import session_factory
from cwc.discovery.run import start_run
from cwc.models import DocTokens, Document, Url, Vendor
from cwc.nlp import Synonyms, load_nlp
from cwc.pipeline import process_documents

PAGES = [
    ("veeam", "page-blog-1", "blog"), ("veeam", "page-blog-2", "blog"), ("veeam", "page-product-1", "product"),
    ("cohesity", "page-blog-1", "blog"), ("cohesity", "page-product-1", "product"), ("rubrik", "page-product-1", "product"),
]
SYN = Synonyms({"AI": ["artificial intelligence", "ai"], "Microsoft 365": ["m365", "office 365"]})


@pytest.fixture(scope="module")
def nlp():
    return load_nlp()


@pytest.fixture
def session(tmp_path):
    with session_factory(make_test_engine(tmp_path))() as s:
        run = start_run(s, "scrape")
        vendors = {}
        for i, (site, name, page_type) in enumerate(PAGES):
            if site not in vendors:
                vendors[site] = Vendor(slug=site, name=site, base_url=f"https://www.{site}.com", rules_file="x")
                s.add(vendors[site])
                s.flush()
            data = load_response(site, name)["data"]
            url = Url(vendor_id=vendors[site].id, url=f"https://www.{site}.com/{i}", url_norm=f"https://www.{site}.com/{i}",
                      source="sitemap", decision="include", page_type=page_type, first_seen_run=run.id, last_seen_run=run.id)
            s.add(url)
            s.flush()
            s.add(Document(url_id=url.id, content_hash=str(i), markdown=data["markdown"], title=data["metadata"].get("title"),
                           raw_html=zlib.compress(data["rawHtml"].encode()), is_current=True))
        s.commit()
        yield s


def test_documents_get_clean_text_language_and_tokens(session, nlp):
    stats = process_documents(session, nlp, SYN)
    assert (stats.seen, stats.processed) == (6, 6)
    assert session.scalar(select(func.count()).select_from(DocTokens)) == 6
    doc = session.scalar(select(Document).join(Url, Url.id == Document.url_id).where(Url.url == "https://www.veeam.com/0"))
    assert doc.lang_detected == "en" and doc.lang_confidence > 0.9
    assert doc.clean_text.startswith("Microsoft 365 Data Readiness") and "Table of Contents" not in doc.clean_text
    tokens = session.get(DocTokens, doc.id)
    words = tokens.segments.replace("\n", " ").split(" ")
    assert "Microsoft_365" in words and "backup" in words
    assert tokens.n_tokens == len(words) > 300


def test_second_pass_does_no_work(session, nlp):
    process_documents(session, nlp, SYN)
    assert process_documents(session, nlp, SYN).processed == 0


def test_changed_synonyms_retokenize_everything(session, nlp):
    process_documents(session, nlp, SYN)
    other = Synonyms({"AI": ["artificial intelligence", "ai"]})
    assert process_documents(session, nlp, other).processed == 6


def test_non_english_document_is_marked_and_keeps_no_tokens_in_the_analysis(session, nlp):
    from cwc.analysis import load_docs

    doc = session.scalar(select(Document).limit(1))
    doc.markdown = ("Schützen Sie Ihre Daten in hybriden Cloud-Umgebungen mit unveränderlichen Backups. "
                    "Die Wiederherstellung erfolgt schnell und zuverlässig nach einem Ransomware-Angriff.\n\n") * 5
    doc.title, doc.raw_html = "Datensicherung", None
    session.commit()
    process_documents(session, nlp, SYN)
    session.refresh(doc)
    assert doc.lang_detected == "de"
    run = start_run(session, "analyze")
    docs, _ = load_docs(session, run)
    assert doc.id not in {d.doc_id for d in docs} and len(docs) == 5


def test_press_release_gets_its_date_from_the_stored_text(session, nlp):
    """Backfill: press pages were collected before dates were read for them."""
    from datetime import date

    from cwc.config import load_site

    doc = session.scalar(select(Document).join(Url, Url.id == Document.url_id).where(Url.url == "https://www.cohesity.com/4"))
    url = session.get(Url, doc.url_id)
    url.page_type = "press"
    doc.markdown = "Loading\n\nAugust 10 2021\n\nPress Release\n\n" + "Cohesity announced a new capability for cyber resilience. " * 30
    doc.meta_json = {"publishedTime": "2025-07-27T18:37:20+00:00"}
    session.commit()
    process_documents(session, nlp, SYN, sites={"cohesity": load_site("cohesity")})
    session.refresh(url)
    assert (url.published_at, url.date_source) == (date(2021, 8, 10), "visible")

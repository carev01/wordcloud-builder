"""What the screens and exports show, computed from stored analyses. No scraping, no tokenizing."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from cwc.analysis import (
    LAYERS, AnalysisConfig, Stoplists, TermRow, corpus_fingerprint, distinctive, drop_subsumed, load_stoplists,
    mixed_view, pairings, run_analysis, slice_terms, stored_rows,
)
from cwc.models import Analysis, DocTokens, Document, Run, Url, Vendor
from cwc.worker import analysis_window_run

VIEWS = ("mixed", "words", "phrases")
VIEW_LABELS = {"mixed": "Words and phrases", "words": "Single words", "phrases": "Phrases"}

# What a reader chooses instead of thirteen page types. "custom" means the types are picked one by one.
SCOPES: dict[str, tuple[str, frozenset[str] | None]] = {
    "all": ("Everything", None),
    "products": ("Products and solutions", frozenset({"product", "solution", "competitive"})),
    "blog": ("Blog", frozenset({"blog"})),
    "press": ("Press releases", frozenset({"press"})),
    "customers": ("Customer stories", frozenset({"customer"})),
    "education": ("Guides and resources", frozenset({"educational", "resource"})),
    "events": ("Events and campaigns", frozenset({"event", "campaign"})),
}
VENDOR_ORDER = ("veeam",)  # shown first; the others follow alphabetically


def vendor_list(session: Session) -> list[tuple[str, str]]:
    """(slug, name) of every vendor that has analyzed pages, in display order.

    A vendor whose first collection is still running has URLs but nothing to count yet; showing it
    would put an empty cloud in front of readers.
    """
    analyzed = set(
        session.scalars(
            select(Vendor.slug).join(Url, Url.vendor_id == Vendor.id).join(Document, Document.url_id == Url.id)
            .join(DocTokens, DocTokens.document_id == Document.id).where(Vendor.enabled).distinct()
        )
    )
    rows = [r for r in session.execute(select(Vendor.slug, Vendor.name).order_by(Vendor.name)).all() if r[0] in analyzed]
    return sorted(((slug, name) for slug, name in rows), key=lambda r: (r[0] not in VENDOR_ORDER, r[1]))


@dataclass(frozen=True)
class CloudQuery:
    """Everything the word-cloud screen lets the user choose."""

    layers: frozenset[str] = frozenset(LAYERS)
    press_history: bool = False
    page_types: frozenset[str] | None = None  # None = all
    view: str = "mixed"
    top: int = 80
    scope: str = "all"  # which preset produced page_types ("custom" when picked one by one)

    def config(self) -> AnalysisConfig:
        return AnalysisConfig(layers=self.layers, recent_only=frozenset() if self.press_history else frozenset({"press"}))

    def describe(self) -> str:
        hidden = [name for name in LAYERS if name in self.layers]
        types = "all page types" if self.page_types is None else ", ".join(sorted(self.page_types))
        press = "press releases of every year" if self.press_history else "press releases of the last 6 months"
        return f"{VIEW_LABELS[self.view]}, top {self.top}; {types}; {press}; hidden: {', '.join(hidden) or 'nothing'}"

    def plain(self) -> str:
        """One sentence for a reader: what is on screen, without the machinery."""
        scope = SCOPES.get(self.scope, ("Selected page types", None))[0].lower() if self.scope != "all" else "all pages"
        names = "" if "brands" in self.layers else ", product names shown"
        return f"{VIEW_LABELS[self.view]} from {scope}{names}"


def config_hash(session: Session, run: Run, stop: Stoplists, config: AnalysisConfig) -> str:
    corpus, _ = corpus_fingerprint(session, run, config)
    settings = {**config.as_json(), "stoplists": stop.fingerprint(), "corpus": corpus,
                "window": [run.window_start.isoformat(), run.window_end.isoformat()]}
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def find_analysis(session: Session, query: CloudQuery) -> tuple[Analysis | None, str]:
    """The stored analysis for these settings, if it has been counted already, and its key."""
    run = analysis_window_run(session)
    key = config_hash(session, run, load_stoplists(session), query.config())
    return session.scalar(select(Analysis).where(Analysis.config_hash == key).order_by(Analysis.id.desc()).limit(1)), key


def ensure_analysis(session: Session, query: CloudQuery) -> Analysis:
    return run_analysis(session, analysis_window_run(session), load_stoplists(session), query.config())


@lru_cache(maxsize=6)
def _rows_cached(database_url: str, analysis_id: int) -> tuple[TermRow, ...]:
    from cwc.db import make_engine, session_factory

    with session_factory(make_engine(database_url))() as session:
        return tuple(stored_rows(session, session.get(Analysis, analysis_id)))


def analysis_rows(session: Session, analysis: Analysis) -> tuple[TermRow, ...]:
    return _rows_cached(str(session.get_bind().url.render_as_string(hide_password=False)), analysis.id)


@dataclass
class CloudTerm:
    term: str
    weight: int      # occurrences, capped at 5 per page
    pages: int
    rate: float      # weight per 10,000 counted occurrences of this vendor's slice


@dataclass
class VendorCloud:
    slug: str
    name: str
    terms: list[CloudTerm] = field(default_factory=list)
    documents: int = 0


def vendor_clouds(session: Session, analysis: Analysis, query: CloudQuery) -> list[VendorCloud]:
    rows = analysis_rows(session, analysis)
    page_types = set(query.page_types) if query.page_types is not None else None
    docs = document_counts(session, analysis, query)
    clouds = []
    for slug, name in vendor_list(session):
        terms = slice_terms(rows, slug, page_types)
        base = sum(t.tf_capped for t in terms.values() if t.n == 1) or 1
        if query.view == "mixed":
            terms = mixed_view(terms)
        elif query.view == "words":
            terms = {k: t for k, t in terms.items() if t.n == 1}
        else:
            terms = drop_subsumed({k: t for k, t in terms.items() if t.n > 1})
        ranked = sorted(terms.items(), key=lambda kv: (-kv[1].tf_capped, kv[0]))[: query.top]
        clouds.append(
            VendorCloud(slug, name, [CloudTerm(term, t.tf_capped, t.df, t.tf_capped / base * 10_000) for term, t in ranked], docs.get(slug, 0))
        )
    return clouds


def _corpus_documents(session: Session, query: CloudQuery):
    from cwc.analysis import _corpus_query

    run = analysis_window_run(session)
    return _corpus_query(run, query.config(), Vendor.slug, PAGE_TYPE, DocTokens.n_tokens, Url.published_at)


def document_counts(session: Session, analysis: Analysis, query: CloudQuery) -> dict[str, int]:
    counts: Counter = Counter()
    for slug, page_type, _tokens, _published in session.execute(_corpus_documents(session, query)):
        if query.page_types is None or page_type in query.page_types:
            counts[slug] += 1
    return dict(counts)


# One expression object, with a literal default: PostgreSQL must see the same expression in SELECT and GROUP BY.
PAGE_TYPE = func.coalesce(Url.page_type, literal_column("'other'"))


def page_type_choices(session: Session) -> list[tuple[str, int]]:
    """Page types that have documents, with how many, for the filter list."""
    kind = PAGE_TYPE.label("kind")
    rows = session.execute(
        select(kind, func.count())
        .join(Document, Document.url_id == Url.id)
        .where(Document.is_current, Url.decision == "include")
        .group_by(kind)
    ).all()
    return sorted(((name, count) for name, count in rows), key=lambda pair: -pair[1])


@dataclass
class VendorSummary:
    slug: str
    name: str
    pages_by_type: dict[str, int]
    pages: int
    blog_posts: int
    words: int
    top_terms: list[tuple[str, float, int]]      # term, occurrences per 10,000 words, pages
    distinctive: list[tuple[str, float]]         # term, score


def summary(session: Session, analysis: Analysis, query: CloudQuery) -> list[VendorSummary]:
    rows = analysis_rows(session, analysis)
    page_types = set(query.page_types) if query.page_types is not None else None
    by_vendor: dict[str, dict] = {}
    for slug, page_type, tokens, _published in session.execute(_corpus_documents(session, query)):
        if page_types is not None and page_type not in page_types:
            continue
        entry = by_vendor.setdefault(slug, {"types": Counter(), "words": 0})
        entry["types"][page_type] += 1
        entry["words"] += tokens or 0
    result = []
    for slug, name in vendor_list(session):
        entry = by_vendor.get(slug, {"types": Counter(), "words": 0})
        terms = mixed_view(slice_terms(rows, slug, page_types))
        words = entry["words"] or 1
        top = sorted(terms.items(), key=lambda kv: (-kv[1].tf, kv[0]))[:20]
        result.append(
            VendorSummary(
                slug, name, dict(entry["types"].most_common()), sum(entry["types"].values()), entry["types"].get("blog", 0),
                entry["words"], [(term, t.tf / words * 10_000, t.df) for term, t in top],
                distinctive(rows, slug, top=10, page_types=page_types),
            )
        )
    return result


def collection_changes(session: Session, query: CloudQuery, top: int = 8):
    """How each vendor's terms moved since the previous collection: (earlier date, {slug: Changes}).

    None until two collections with different content have been analyzed. Uses the snapshots the
    worker keeps for each analysis run, which are counted with the default settings.
    """
    from cwc.analysis import rate_changes

    snapshots = [a for a in session.scalars(select(Analysis).order_by(Analysis.id.desc())) if (a.config_json or {}).get("snapshot_of_run")]
    if len(snapshots) < 2:
        return None
    latest = snapshots[0]
    # an earlier collection, not a recount of the latest one, and counted under the same rules: after a
    # synonym, product-name or stopword change the difference would be ours, not the vendor's
    rules = latest.config_json.get("rules")
    earlier = next((a for a in snapshots[1:] if a.run_id != latest.run_id
                    and a.config_json.get("corpus") != latest.config_json.get("corpus")
                    and rules and a.config_json.get("rules") == rules), None)
    if earlier is None:
        return None
    new_rows, old_rows = analysis_rows(session, latest), analysis_rows(session, earlier)
    page_types = set(query.page_types) if query.page_types is not None else None
    slugs = [slug for slug, _name in vendor_list(session)]
    moved = {slug: rate_changes(old_rows, new_rows, slug, page_types, top) for slug in slugs}
    # a vendor with nothing to report (first collection, or no notable movement) gets no note
    return earlier.created_at, {slug: m for slug, m in moved.items() if m.rising or m.falling}


def find_term(session: Session, analysis: Analysis, text: str) -> str:
    """A typed word or phrase as it is spelled in the counts: spaces tidied, and the case the vendors use."""
    typed = " ".join(text.split())
    best: dict[str, int] = {}
    for row in analysis_rows(session, analysis):
        if row.term == typed:
            return typed
        if row.term.lower() == typed.lower():
            best[row.term] = best.get(row.term, 0) + row.tf
    return max(best, key=best.get) if best else typed.lower()


def term_across(session: Session, analysis: Analysis, query: CloudQuery, term: str) -> list[tuple[VendorCloud, CloudTerm | None]]:
    """One term's numbers for every vendor. Counted as the screen counts it when the term is in that view
    (a word inside a phrase, in the mixed view), otherwise every occurrence: a searched phrase has numbers
    even when the screen shows single words."""
    rows = analysis_rows(session, analysis)
    page_types = set(query.page_types) if query.page_types is not None else None
    across = []
    for slug, name in vendor_list(session):
        terms = slice_terms(rows, slug, page_types)
        base = sum(t.tf_capped for t in terms.values() if t.n == 1) or 1
        found = (mixed_view(terms) if query.view == "mixed" else terms).get(term) or terms.get(term)
        match = CloudTerm(term, found.tf_capped, found.df, found.tf_capped / base * 10_000) if found and found.tf else None
        across.append((VendorCloud(slug, name), match))
    return across


def term_pairings(session: Session, analysis: Analysis, query: CloudQuery, term: str, top: int = 6) -> dict[str, list]:
    """Per vendor, the phrases a term is most often part of, over the page types on screen. Vendors with none are left out."""
    rows = analysis_rows(session, analysis)
    page_types = set(query.page_types) if query.page_types is not None else None
    found = {slug: pairings(slice_terms(rows, slug, page_types), term, top) for slug, _ in vendor_list(session)}
    return {slug: items for slug, items in found.items() if items}


def pages_with_term(session: Session, query: CloudQuery, vendor: str, term: str, limit: int = 200) -> list[tuple[str, str, int, str]]:
    """Pages of a vendor where a term appears: (url, page type, occurrences, title), most occurrences first."""
    import re

    from cwc.analysis import _corpus_query

    words = term.strip().split(" ")
    token = r"[~^]?" + r"[ _]".join(re.escape(w) for w in words)
    pattern = re.compile(r"(?:(?<=\s)|^)" + token + r"(?=\s|$)", re.I | re.M)
    run = analysis_window_run(session)
    like = "%" + words[0].replace("%", "").replace("_", r"\_") + "%"
    rows = session.execute(
        _corpus_query(run, query.config(), Url.url, PAGE_TYPE, DocTokens.segments, Document.title)
        .where(Vendor.slug == vendor, DocTokens.segments.ilike(like))
    )
    found = []
    for url, page_type, segments, title in rows:
        if query.page_types is not None and page_type not in query.page_types:
            continue
        count = len(pattern.findall(segments))
        if count:
            found.append((url, page_type, count, (title or "").split(" | ")[0].strip() or url))
    found.sort(key=lambda row: (-row[2], row[0]))
    return found[:limit]


def collection_facts(session: Session, analysis: Analysis | None) -> dict:
    """When the data was collected and how much is counted, for the line under the page title."""
    run = analysis_window_run(session)
    last = session.scalar(
        select(func.max(Run.finished_at)).where(Run.kind.in_(("scrape", "full")), Run.status == "done")
    )
    return {
        "collected": last,
        "window": (run.window_start, run.window_end),
        "documents": (analysis.config_json or {}).get("documents") if analysis is not None else None,
    }

"""Counting (PLAN.md pipeline steps 7 and 8): stopword layers, n-grams, per-slice counts,
the mixed view and distinctive terms.

Nothing here runs spaCy: it reads the stored tokens, so changing a stopword or a layer is a recount
of a few seconds and never a new scrape or a new tokenization.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import yaml
from sqlalchemy import delete, func, insert, select, true
from sqlalchemy.orm import Session

from cwc.config import ROOT
from cwc.models import Analysis, DocTokens, Document, Run, Stopword, TermCount, Url, Vendor

LAYERS = ("web", "marketing", "brands", "persons")
PAGE_CAP = 5
MIN_DF_NGRAM = 3


@dataclass(frozen=True)
class AnalysisConfig:
    layers: frozenset[str] = frozenset(LAYERS)  # which stopword layers are applied
    page_types: frozenset[str] | None = None    # None = every page type
    max_n: int = 3
    min_df_ngram: int = MIN_DF_NGRAM
    page_cap: int = PAGE_CAP
    strong_share: float = 0.2  # a phrase is "strong" when it is at least this share of its rarest word
    # Page types counted only when published inside the run's window (pages without a readable date
    # are left out too). Empty = the whole history. Blog posts are always limited to the window.
    recent_only: frozenset[str] = frozenset({"press"})

    def as_json(self) -> dict:
        return {
            "layers": sorted(self.layers),
            "page_types": sorted(self.page_types) if self.page_types is not None else None,
            "max_n": self.max_n, "min_df_ngram": self.min_df_ngram, "page_cap": self.page_cap,
            "strong_share": self.strong_share, "recent_only": sorted(self.recent_only),
        }


@dataclass
class Stoplists:
    english: set[str] = field(default_factory=set)    # always applied: months, weekdays, leftovers
    web: set[str] = field(default_factory=set)        # learn more, download, webinar, cookie ...
    marketing: set[str] = field(default_factory=set)  # solution, platform, customer ...
    brands: dict[str, set[str]] = field(default_factory=dict)  # per vendor: own name and products
    persons: set[str] = field(default_factory=set)    # names the tagger misses; hidden by the persons layer

    def fingerprint(self) -> str:
        payload = json.dumps(
            [sorted(self.english), sorted(self.web), sorted(self.marketing), {k: sorted(v) for k, v in sorted(self.brands.items())}, sorted(self.persons)]
        )
        return hashlib.sha256(payload.encode()).hexdigest()


def _read_list(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {line.split("#", 1)[0].strip().lower() for line in path.read_text().splitlines() if line.split("#", 1)[0].strip()}


def load_stoplists(session: Session | None = None) -> Stoplists:
    """Lists from config/stopwords/, plus the rows of the `stopwords` table (edited from the UI later)."""
    base = ROOT / "config" / "stopwords"
    brands_file = base / "brands.yaml"
    brands = {k: {str(x).lower() for x in v} for k, v in (yaml.safe_load(brands_file.read_text()) or {}).items()} if brands_file.exists() else {}
    stop = Stoplists(_read_list(base / "english.txt"), _read_list(base / "web.txt"), _read_list(base / "marketing.txt"), brands,
                     _read_list(base / "persons.txt"))
    if session is not None:
        for row in session.scalars(select(Stopword)):
            term, scope = row.term.lower(), row.scope
            if scope.startswith("vendor:"):
                stop.brands.setdefault(scope.split(":", 1)[1], set()).add(term)
            elif scope in ("web", "marketing", "english", "persons"):
                getattr(stop, scope).add(term)
            else:  # "global" and anything else: always hidden
                stop.english.add(term)
    return stop


@dataclass(frozen=True)
class Doc:
    doc_id: object
    vendor: str
    page_type: str
    segments: list[list[str]]


@dataclass(frozen=True)
class TermRow:
    vendor: str
    page_type: str
    term: str
    n: int
    tf: int
    tf_capped: int
    df: int
    tf_per_10k: float
    tf_mixed: int = 0         # occurrences when every word belongs to exactly one term (see count_terms)
    tf_mixed_capped: int = 0


@dataclass
class Term:
    n: int
    tf: int = 0
    tf_capped: int = 0
    df: int = 0
    tf_mixed: int = 0
    tf_mixed_capped: int = 0


def _display(token: str) -> str:
    return token.lstrip("~^").replace("_", " ")


def _keep(tokens: tuple[str, ...], vendor: str, stop: Stoplists, config: AnalysisConfig) -> bool:
    words = [_display(t).lower() for t in tokens]
    if any(w in stop.english for w in words):
        return False
    if "persons" in config.layers and (any(t.startswith("~") for t in tokens) or any(w in stop.persons for w in words)):
        return False
    if "brands" in config.layers:
        if any(t.startswith("^") for t in tokens):  # a product or company name, tokenized as one unit
            return False
        own = stop.brands.get(vendor, set())
        phrase = " " + " ".join(words) + " "
        if any((" " + brand + " ") in phrase for brand in own):
            return False
    web = stop.web if "web" in config.layers else set()
    marketing = stop.marketing if "marketing" in config.layers else set()
    if len(words) == 1:
        return words[0] not in web and words[0] not in marketing
    if words[0] in web or words[-1] in web:
        return False
    return not all(w in web or w in marketing for w in words)


def _grams(segment: list[str], max_n: int):
    for n in range(1, max_n + 1):
        for i in range(len(segment) - n + 1):
            yield tuple(segment[i : i + n])


def _name(gram: tuple[str, ...]) -> str:
    return " ".join(_display(t) for t in gram)


def count_terms(docs: Iterable[Doc], stop: Stoplists, config: AnalysisConfig) -> list[TermRow]:
    """Counts per (vendor, page type, term). Phrases of 2 and 3 words need `min_df_ngram` pages in the vendor.

    Two kinds of count are produced. `tf` counts every occurrence of every term, so a word inside
    a phrase is counted for the word and for the phrase: right for a words-only or phrases-only
    view. `tf_mixed` gives each word occurrence to one term only, the longest strong phrase that
    covers it or else the word itself: right for a cloud that shows words and phrases together.
    """
    docs = [d for d in docs if config.page_types is None or d.page_type in config.page_types]
    tf: dict[tuple[str, str], Counter] = defaultdict(Counter)
    capped: dict[tuple[str, str], Counter] = defaultdict(Counter)
    df: dict[tuple[str, str], Counter] = defaultdict(Counter)
    vendor_df: dict[str, Counter] = defaultdict(Counter)
    vendor_tf: dict[str, Counter] = defaultdict(Counter)
    raw_words: dict[str, Counter] = defaultdict(Counter)  # every word, before any stopword layer
    size: Counter = Counter()
    kinds: dict[str, int] = {}
    kept: dict[tuple[str, tuple[str, ...]], bool] = {}

    def keep(vendor: str, gram: tuple[str, ...]) -> bool:
        key = (vendor, gram)
        if key not in kept:
            kept[key] = _keep(gram, vendor, stop, config)
        return kept[key]

    for doc in docs:
        key = (doc.vendor, doc.page_type)
        page: Counter = Counter()
        for segment in doc.segments:
            size[key] += len(segment)
            raw_words[doc.vendor].update(_display(t) for t in segment)
            for gram in _grams(segment, config.max_n):
                if keep(doc.vendor, gram):
                    term = _name(gram)
                    page[term] += 1
                    kinds[term] = len(gram)
        for term, count in page.items():
            tf[key][term] += count
            capped[key][term] += min(count, config.page_cap)
            df[key][term] += 1
            vendor_df[doc.vendor][term] += 1
            vendor_tf[doc.vendor][term] += count

    # strong phrases, per vendor
    strong: dict[str, set[str]] = defaultdict(set)
    for vendor, counter in vendor_tf.items():
        for term, count in counter.items():
            if kinds[term] > 1 and vendor_df[vendor][term] >= config.min_df_ngram:
                rarest = min(raw_words[vendor][word] for word in _split_term(term, raw_words[vendor]))
                if count >= config.strong_share * rarest:
                    strong[vendor].add(term)

    # second pass: one term per word occurrence, longest strong phrase first
    mixed: dict[tuple[str, str], Counter] = defaultdict(Counter)
    mixed_capped: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for doc in docs:
        key = (doc.vendor, doc.page_type)
        page = Counter()
        for segment in doc.segments:
            i = 0
            while i < len(segment):
                for n in range(min(config.max_n, len(segment) - i), 1, -1):
                    term = _name(tuple(segment[i : i + n]))
                    if term in strong[doc.vendor]:
                        page[term] += 1
                        i += n
                        break
                else:
                    gram = (segment[i],)
                    if keep(doc.vendor, gram):
                        page[_name(gram)] += 1
                    i += 1
        for term, count in page.items():
            mixed[key][term] += count
            mixed_capped[key][term] += min(count, config.page_cap)

    rows = []
    for key, counter in tf.items():
        vendor, page_type = key
        total = size[key] or 1
        for term, count in counter.items():
            n = kinds[term]
            if n > 1 and vendor_df[vendor][term] < config.min_df_ngram:
                continue
            rows.append(
                TermRow(vendor, page_type, term, n, count, capped[key][term], df[key][term], count / total * 10_000,
                        mixed[key][term], mixed_capped[key][term])
            )
    return rows


def _split_term(term: str, vocabulary: Counter) -> list[str]:
    """Words of a phrase. A joined name such as "Microsoft 365" is one word that contains a space."""
    words, parts, i = [], term.split(" "), 0
    while i < len(parts):
        for j in range(len(parts), i, -1):
            candidate = " ".join(parts[i:j])
            if j - i == 1 or candidate in vocabulary:
                words.append(candidate)
                i = j
                break
    return words


def slice_terms(rows: Iterable, vendor: str, page_types: set[str] | None = None) -> dict[str, Term]:
    """One vendor's terms over the chosen page types, added together."""
    terms: dict[str, Term] = {}
    for row in rows:
        if row.vendor != vendor or (page_types is not None and row.page_type not in page_types):
            continue
        term = terms.setdefault(row.term, Term(row.n))
        term.tf += row.tf
        term.tf_capped += row.tf_capped
        term.df += row.df
        term.tf_mixed += row.tf_mixed
        term.tf_mixed_capped += row.tf_mixed_capped
    return terms


def mixed_view(terms: dict[str, Term]) -> dict[str, Term]:
    """Words and phrases for one cloud, with nothing counted twice (uses the `tf_mixed` counts)."""
    return {
        name: Term(t.n, t.tf_mixed, t.tf_mixed_capped, t.df, t.tf_mixed, t.tf_mixed_capped)
        for name, t in terms.items()
        if t.tf_mixed > 0
    }


def drop_subsumed(terms: dict[str, Term], share: float = 0.8) -> dict[str, Term]:
    """For a phrases-only view: drop a phrase that nearly always occurs inside a longer shown phrase
    ("trust data" inside "zero trust data security")."""
    longer: dict[str, int] = {}
    for name, t in terms.items():
        words = name.split(" ")
        if len(words) < 3:
            continue
        for size in range(2, len(words)):
            for i in range(len(words) - size + 1):
                part = " ".join(words[i : i + size])
                longer[part] = max(longer.get(part, 0), t.tf)
    return {name: t for name, t in terms.items() if longer.get(name, 0) < share * t.tf}


@dataclass(frozen=True)
class Pairing:
    phrase: str
    pages: int
    share: float  # of the term's own occurrences


def pairings(terms: dict[str, Term], term: str, top: int = 6) -> list[Pairing]:
    """The phrases one word longer that contain a term, most used first: what a word is usually paired with."""
    own = terms.get(term)
    if own is None or not own.tf:
        return []
    inside = " " + term + " "
    found = [(name, t) for name, t in terms.items() if t.n == own.n + 1 and inside in " " + name + " "]
    found.sort(key=lambda item: (-item[1].tf, item[0]))
    return [Pairing(name, t.df, t.tf / own.tf) for name, t in found[:top]]


def distinctive(rows: Iterable, vendor: str, top: int = 10, page_types: set[str] | None = None, min_df: int = 3) -> list[tuple[str, float]]:
    """Terms that set one vendor apart from the others: log-odds ratio with an informative
    Dirichlet prior (Monroe, Colaresi and Quinn 2008), on per-page capped counts. Higher is more distinctive."""
    rows = list(rows)
    mine = slice_terms(rows, vendor, page_types)
    others: Counter = Counter()
    for other in {r.vendor for r in rows} - {vendor}:
        for term, t in slice_terms(rows, other, page_types).items():
            others[term] += t.tf_capped
    n_mine = sum(t.tf_capped for t in mine.values())
    n_others = sum(others.values())
    if not n_mine or not n_others:
        return []
    prior_total = 0.1 * (n_mine + n_others)  # prior weight: a tenth of the evidence, shaped like the pooled counts
    scored = []
    for term, t in mine.items():
        if t.df < min_df:
            continue
        y_i, y_j = t.tf_capped, others.get(term, 0)
        a = prior_total * (y_i + y_j) / (n_mine + n_others)
        delta = math.log((y_i + a) / (n_mine + prior_total - y_i - a)) - math.log((y_j + a) / (n_others + prior_total - y_j - a))
        variance = 1 / (y_i + a) + 1 / (y_j + a)
        scored.append((term, delta / math.sqrt(variance)))
    scored.sort(key=lambda pair: -pair[1])
    return scored[:top]


# ---- database -----------------------------------------------------------------


def _corpus_query(run: Run, config: "AnalysisConfig | None", *columns):
    recent = sorted((config or AnalysisConfig()).recent_only)
    in_window = Url.published_at.between(run.window_start, run.window_end)
    return (
        select(*columns)
        .join(Document, Document.id == DocTokens.document_id)
        .join(Url, Url.id == Document.url_id)
        .join(Vendor, Vendor.id == Url.vendor_id)
        .where(
            Document.is_current,
            Url.decision == "include",
            Url.removed_at.is_(None),  # pages the site has taken down are kept, not counted
            Document.lang_detected.in_(("en",)) | Document.lang_detected.is_(None),
            # blog posts whose publish date is outside the window stay in the database but are not counted
            (func.coalesce(Url.page_type, "other") != "blog") | Url.published_at.is_(None) | in_window,
            # page types limited to the window (press by default): undated pages are left out as well
            func.coalesce(Url.page_type, "other").not_in(recent) | in_window if recent else true(),
        )
        .order_by(DocTokens.document_id)
    )


def corpus_fingerprint(session: Session, run: Run, config: "AnalysisConfig | None" = None) -> tuple[str, int]:
    """Identity of the set of documents an analysis would read, without loading their tokens."""
    digest, count = hashlib.sha256(), 0
    for doc_id, clean_hash in session.execute(_corpus_query(run, config, DocTokens.document_id, DocTokens.clean_hash)):
        digest.update(f"{doc_id}:{clean_hash};".encode())
        count += 1
    return digest.hexdigest(), count


def load_docs(session: Session, run: Run, config: "AnalysisConfig | None" = None) -> tuple[list[Doc], str]:
    """Tokens of every current English document of an included URL, and the corpus fingerprint."""
    rows = session.execute(_corpus_query(run, config, DocTokens.document_id, DocTokens.segments, Vendor.slug, Url.page_type))
    docs = [
        Doc(doc_id, slug, page_type or "other", [line.split(" ") for line in segments.split("\n") if line])
        for doc_id, segments, slug, page_type in rows
    ]
    return docs, corpus_fingerprint(session, run, config)[0]


def rules_fingerprint(session: Session, run: Run, stop: Stoplists, config: "AnalysisConfig | None" = None) -> str:
    """Identity of the counting rules: tokenization and synonyms, product names, stopword lists.

    Two collections counted under different rules differ because of our change, not the vendors'.
    """
    versions = sorted({v for (v,) in session.execute(_corpus_query(run, config, DocTokens.nlp_version))})
    names = ROOT / "config" / "products.yaml"
    names_digest = hashlib.sha256(names.read_bytes()).hexdigest() if names.exists() else "-"
    return hashlib.sha256(json.dumps([versions, names_digest, stop.fingerprint()]).encode()).hexdigest()[:16]


KEEP_RECENT = 12     # analyses made by trying settings in the UI
KEEP_SNAPSHOTS = 6   # one per collection, for comparing collections over time


def prune_analyses(session: Session, keep_recent: int = KEEP_RECENT, keep_snapshots: int = KEEP_SNAPSHOTS) -> int:
    """Drop old analyses and their counts. Counts can always be rebuilt from the stored tokens."""
    snapshots, others = [], []
    for analysis in session.scalars(select(Analysis).order_by(Analysis.id.desc())):
        (snapshots if (analysis.config_json or {}).get("snapshot_of_run") else others).append(analysis)
    doomed = snapshots[keep_snapshots:] + others[keep_recent:]
    for analysis in doomed:
        drop_analysis(session, analysis)
    session.flush()
    return len(doomed)


def run_analysis(session: Session, run: Run, stop: Stoplists, config: AnalysisConfig, snapshot_run_id: int | None = None) -> Analysis:
    """Count and store, or return the stored analysis when corpus, lists and settings are unchanged.

    `snapshot_run_id` marks the analysis as the record of that run's collection: it is kept when
    other analyses are pruned, so collections can be compared later.
    """
    corpus, documents = corpus_fingerprint(session, run, config)
    settings = {**config.as_json(), "stoplists": stop.fingerprint(), "corpus": corpus,
                "window": [run.window_start.isoformat(), run.window_end.isoformat()]}
    config_hash = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    existing = session.scalar(select(Analysis).where(Analysis.config_hash == config_hash).order_by(Analysis.id.desc()).limit(1))
    if existing is not None:
        added = {}
        if snapshot_run_id is not None and not existing.config_json.get("snapshot_of_run"):
            added["snapshot_of_run"] = snapshot_run_id
        if not existing.config_json.get("rules"):
            added["rules"] = rules_fingerprint(session, run, stop, config)
        if added:
            existing.config_json = {**existing.config_json, **added}
            session.commit()
        return existing
    docs, _ = load_docs(session, run, config)
    details = {**settings, "documents": documents, "rules": rules_fingerprint(session, run, stop, config)}
    if snapshot_run_id is not None:
        details["snapshot_of_run"] = snapshot_run_id
    analysis = Analysis(run_id=run.id, config_hash=config_hash, config_json=details)
    session.add(analysis)
    session.flush()
    vendor_ids = dict(session.execute(select(Vendor.slug, Vendor.id)).all())
    rows = [
        {"analysis_id": analysis.id, "vendor_id": vendor_ids[r.vendor], "page_type": r.page_type, "term": r.term[:200],
         "n": r.n, "tf": r.tf, "tf_capped": r.tf_capped, "df": r.df, "tf_per_10k": r.tf_per_10k,
         "tf_mixed": r.tf_mixed, "tf_mixed_capped": r.tf_mixed_capped}
        for r in count_terms(docs, stop, config)
    ]
    for start in range(0, len(rows), 5000):
        session.execute(insert(TermCount), rows[start : start + 5000])
    session.commit()
    prune_analyses(session)
    session.commit()
    return analysis


@dataclass
class Changes:
    rising: list[tuple[str, float, float]] = field(default_factory=list)   # term, rate before, rate now
    falling: list[tuple[str, float, float]] = field(default_factory=list)


def rate_changes(old_rows: Iterable, new_rows: Iterable, vendor: str, page_types: set[str] | None = None,
                 top: int = 8, min_df: int = 3, min_change: float = 0.2) -> Changes:
    """Terms a vendor says more, or less, than in an earlier collection.

    Rates are occurrences per 10,000 counted words (capped at 5 per page), so a collection with
    more pages does not look like more of everything. A term must move by at least `min_change`
    of its larger rate to be reported.
    """
    def rates(rows):
        terms = slice_terms(rows, vendor, page_types)
        base = sum(t.tf_capped for t in terms.values() if t.n == 1) or 1
        return {name: (t.tf_capped / base * 10_000, t.df) for name, t in terms.items()}

    old, new = rates(old_rows), rates(new_rows)
    if not old or not new:  # a vendor collected for the first time has nothing to compare with
        return Changes()
    moved = []
    for term in set(old) | set(new):
        before, df_before = old.get(term, (0.0, 0))
        now, df_now = new.get(term, (0.0, 0))
        if max(df_before, df_now) < min_df:
            continue
        if abs(now - before) < min_change * max(before, now):  # a recount shifts every rate a little
            continue
        moved.append((term, before, now))
    rising = sorted((m for m in moved if m[2] > m[1]), key=lambda m: m[1] - m[2])[:top]
    falling = sorted((m for m in moved if m[2] < m[1]), key=lambda m: m[2] - m[1])[:top]
    return Changes(rising, falling)


def stored_rows(session: Session, analysis: Analysis, vendor: str | None = None) -> list[TermRow]:
    c = TermCount
    query = select(Vendor.slug, c.page_type, c.term, c.n, c.tf, c.tf_capped, c.df, c.tf_per_10k, c.tf_mixed, c.tf_mixed_capped).join(
        Vendor, Vendor.id == c.vendor_id
    ).where(c.analysis_id == analysis.id)
    if vendor is not None:
        query = query.where(Vendor.slug == vendor)
    return [TermRow(*row) for row in session.execute(query)]


def drop_analysis(session: Session, analysis: Analysis) -> None:
    session.execute(delete(TermCount).where(TermCount.analysis_id == analysis.id))
    session.delete(analysis)


__all__ = ["AnalysisConfig", "Doc", "Stoplists", "Term", "TermRow", "count_terms", "distinctive", "load_docs",
           "load_stoplists", "mixed_view", "drop_subsumed", "corpus_fingerprint", "run_analysis", "prune_analyses", "rate_changes", "Changes", "slice_terms", "stored_rows", "drop_analysis"]

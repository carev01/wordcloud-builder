"""Boilerplate removal (PLAN.md pipeline step 5): from Firecrawl's markdown to the text that is analyzed.

Three filters, in order:
  1. markdown syntax, link-only lines, images, code, table rules and template tokens are dropped;
  2. lines that repeat across a site (or across one page type of a site) are dropped;
  3. on article pages, trafilatura's reading of the raw HTML is a second opinion: short lines it did
     not keep (related-post cards, share bars) are dropped.
"""

from __future__ import annotations

import re
import warnings
from collections import Counter, defaultdict
from typing import Iterable

ARTICLE_TYPES = frozenset({"blog", "press", "educational", "customer"})
SITE_THRESHOLD = 0.30   # PLAN.md: a line on more than 30% of a site's pages is boilerplate
GROUP_THRESHOLD = 0.20  # same idea within one page type (blog furniture is rare site-wide)
MIN_GROUP = 10
KEEP_UNCONFIRMED_WORDS = 15  # an unconfirmed line this long is prose, not a card title

# Words that page templates leak as lines of their own (Rubrik's newer template, Cohesity's loader).
LAYOUT_TOKENS = frozenset(
    "true false split button primary secondary tertiary md sm lg xl xs full _self _blank white black dark light "
    "left right center top bottom loading menu close open submit ok back next previous".split()
)

FENCE = re.compile(r"```.*?```", re.S)
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
BARE_URL = re.compile(r"https?://\S+|www\.\S+")
RULE = re.compile(r"^[\s|:\-=*_]+$")
MARKERS = re.compile(r"^(\s*([#>]+|[*+\-]|\d+[.)])\s+)+")
EMPHASIS = re.compile(r"(\*\*|__|\*|`|~~|\\)")
RANDOM_ID = re.compile(r"^(?=.*\d)(?=.*[a-z])[a-z0-9]{8,}$")
STYLE_TOKEN = re.compile(r"^[a-z]+-\d+$|^_\w+$|^\d+%?$")
LAST_UPDATED = re.compile(r"^(last updated|updated on|published on)\b", re.I)
WORD = re.compile(r"[A-Za-z]{2,}")


def line_key(line: str) -> str:
    """Form used to compare lines across pages: lowercase, letters and digits only."""
    return re.sub(r"[^a-z0-9]+", " ", line.lower()).strip()


def _clean_line(raw: str) -> str | None:
    line = raw.strip()
    if not line or RULE.match(line):
        return None
    line = IMAGE.sub("", line)
    body = MARKERS.sub("", line).strip()
    # A line made only of links is navigation or a call to action, not copy.
    if LINK.search(body) and not WORD.search(LINK.sub("", body)):
        return None
    is_table_row = body.startswith("|") or body.endswith("|")
    body = LINK.sub(r"\1", body)
    body = BARE_URL.sub("", body)
    body = EMPHASIS.sub("", body)
    if is_table_row:
        body = " ".join(cell.strip() for cell in body.split("|") if cell.strip())
        if len(WORD.findall(body)) < 5:  # a spec row ("RTO | 15"), not a sentence
            return None
    body = re.sub(r"\s+", " ", body).strip(" |")
    if not WORD.search(body) or LAST_UPDATED.match(body):
        return None
    if " " not in body:
        token = body.lower()
        if token in LAYOUT_TOKENS or RANDOM_ID.match(token) or STYLE_TOKEN.match(token):
            return None
    return body


def markdown_lines(markdown: str) -> list[str]:
    """Readable lines of a markdown page, without syntax, link-only lines, code or template tokens."""
    text = FENCE.sub("\n", markdown)
    lines = []
    for raw in text.split("\n"):
        cleaned = _clean_line(raw)
        if cleaned:
            lines.append(cleaned)
    return lines


def boilerplate_keys(docs: Iterable[tuple[str | None, list[str]]]) -> frozenset[str]:
    """Keys of lines that repeat too widely on one site. `docs` is (page_type, lines) per page."""
    site: Counter = Counter()
    groups: dict[str | None, Counter] = defaultdict(Counter)
    sizes: Counter = Counter()
    total = 0
    for page_type, lines in docs:
        total += 1
        sizes[page_type] += 1
        keys = {line_key(line) for line in lines}
        keys.discard("")
        site.update(keys)
        groups[page_type].update(keys)
    flagged = set()
    if total >= MIN_GROUP:
        flagged.update(key for key, count in site.items() if count > SITE_THRESHOLD * total)
    for page_type, counter in groups.items():
        if sizes[page_type] >= MIN_GROUP:
            flagged.update(key for key, count in counter.items() if count > GROUP_THRESHOLD * sizes[page_type])
    return frozenset(flagged)


def _second_opinion(raw_html: str) -> str:
    """trafilatura's main text, as a key string to search lines in. Empty when it finds nothing."""
    import trafilatura

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            text = trafilatura.extract(raw_html, include_comments=False, include_tables=True, favor_recall=True)
    except Exception:  # a parser failure must not lose the page
        return ""
    return " " + line_key(text or "") + " "


def clean_document(
    markdown: str,
    raw_html: str | None,
    page_type: str | None,
    boilerplate: frozenset[str],
    title: str | None = None,
) -> str:
    """The text of one page that goes into the analysis, one line per block."""
    lines = [line for line in markdown_lines(markdown) if line_key(line) not in boilerplate]
    if page_type in ARTICLE_TYPES and raw_html:
        opinion = _second_opinion(raw_html)
        total_words = sum(len(line.split()) for line in lines)
        if total_words and len(opinion.split()) >= 0.3 * total_words:
            lines = [
                line for line in lines
                if f" {line_key(line)} " in opinion or len(line.split()) >= KEEP_UNCONFIRMED_WORDS
            ]
    if title:
        head = title.split(" | ")[0].strip()
        if head and line_key(head) not in boilerplate:
            lines.insert(0, head)
    seen: set[str] = set()
    unique = []
    for line in lines:
        key = line_key(line)
        if key and key not in seen:
            seen.add(key)
            unique.append(line)
    return "\n".join(unique)

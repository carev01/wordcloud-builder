"""Sitemap and sitemap-index parsing (lastmod and hreflang alternates included)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from lxml import etree


@dataclass(frozen=True)
class SitemapEntry:
    loc: str
    lastmod: datetime | None = None
    hreflang: tuple[str, ...] = ()


@dataclass(frozen=True)
class Sitemap:
    kind: str  # "urlset", "sitemapindex" or "other"
    entries: tuple[SitemapEntry, ...] = ()


def parse_lastmod(value: str | None) -> datetime | None:
    if not value or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _local(tag) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def parse_sitemap(xml: str) -> Sitemap:
    try:
        root = etree.fromstring(xml.encode("utf-8"), etree.XMLParser(recover=True, resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        return Sitemap("other")
    if root is None or _local(root.tag) not in ("urlset", "sitemapindex"):
        return Sitemap("other")
    entries = []
    for node in root:
        if _local(node.tag) not in ("url", "sitemap"):
            continue
        loc, lastmod, langs = None, None, set()
        for child in node:
            name = _local(child.tag)
            if name == "loc":
                loc = (child.text or "").strip()
            elif name == "lastmod":
                lastmod = parse_lastmod(child.text)
            elif name == "link" and child.get("hreflang"):
                langs.add(child.get("hreflang"))
        if loc:
            entries.append(SitemapEntry(loc, lastmod, tuple(sorted(langs))))
    return Sitemap(_local(root.tag), tuple(entries))

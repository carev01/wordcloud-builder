"""URL normalization and the include/exclude decision for one URL, driven by a site's YAML rules.

Order of the checks (PLAN.md, pipeline step 2): allowed domain, language, excluded paths,
robots.txt, page type, six-month window for blog posts. Every exclusion carries a reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from cwc.robots import Robots

TRACKING = re.compile(r"^(utm_.*|gclid|fbclid|mc_cid|mc_eid)$", re.I)


def normalize_url(url: str) -> str:
    """Dedup key: lowercased, no fragment, no trailing slash, no tracking parameters.

    Never fetch this form: some sites have case-sensitive paths. Fetch the original URL.
    """
    parts = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(k)])
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}".lower() + (f"?{query}" if query else "")


@dataclass(frozen=True)
class Decision:
    decision: str  # "include" or "exclude"
    exclude_reason: str | None = None
    page_type: str | None = None
    lang_guess: str | None = None
    published_at: date | None = None
    date_source: str | None = None


class SiteRules:
    def __init__(self, spec: dict[str, Any]) -> None:
        self.allowed_hosts = {h.lower() for h in spec["allowed_hosts"]}
        lang = spec.get("language") or {}
        prefixes = sorted(lang.get("prefixes") or [], key=len, reverse=True)
        self._lang_prefix = re.compile("^/(" + "|".join(re.escape(p) for p in prefixes) + ")(/|$)") if prefixes else None
        self._lang_patterns = [re.compile(p) for p in lang.get("patterns") or []]
        self._require_hreflang = lang.get("require_hreflang")
        self._exclude = [(re.compile(e["pattern"]), e["reason"]) for e in spec.get("exclude") or []]
        self._page_types = [(re.compile(t["pattern"]), t["type"], t.get("exclude")) for t in spec.get("page_types") or []]
        blog = spec.get("blog") or {}
        self.blog_type = blog.get("page_type", "blog")
        self.blog_date_source = blog.get("date_source")
        self._path_date = re.compile(blog["path_date"]) if blog.get("path_date") else None
        self._dates = dict(spec.get("dates") or {})
        self.default_page_type = spec.get("default_page_type", "other")

    def date_preference(self, page_type: str | None) -> str | None:
        """How the publish date of this page type is read ("meta" or "visible"); None when it has none."""
        if page_type in self._dates:
            return self._dates[page_type]
        return "meta" if page_type == self.blog_type else None

    def _language(self, path: str, hreflang: tuple[str, ...]) -> str | None:
        """Return the non-English language of the URL, or None when it looks English."""
        if self._lang_prefix and (m := self._lang_prefix.match(path)):
            return m.group(1)
        for pattern in self._lang_patterns:
            if m := pattern.match(path):
                # a short capture is a language code ("de"); a long one is a translated word in the path
                code = m.group(1) if m.groups() else ""
                return code if 0 < len(code) <= 5 else "other"
        if self._require_hreflang and hreflang:
            wanted = self._require_hreflang
            if not any(h == wanted or h.startswith(wanted + "-") for h in hreflang):
                return hreflang[0]
        return None

    def classify(
        self,
        url: str,
        lastmod: datetime | None = None,
        hreflang: tuple[str, ...] = (),
        window: tuple[date, date] | None = None,
        robots: Robots | None = None,
    ) -> Decision:
        parts = urlsplit(url)
        if parts.netloc.lower() not in self.allowed_hosts:
            return Decision("exclude", "other_domain")
        path = (parts.path or "/").lower()
        target = path + ("?" + parts.query if parts.query else "")

        if language := self._language(path, hreflang):
            return Decision("exclude", "language", lang_guess=language)
        for pattern, reason in self._exclude:
            # the path alone as well, so "...\.html$" still matches when a query string follows
            if pattern.search(target) or pattern.search(path):
                return Decision("exclude", reason, lang_guess="en")
        if robots is not None and not robots.allows(url):
            return Decision("exclude", "robots", lang_guess="en")

        page_type, type_exclusion = self.default_page_type, None
        for pattern, name, exclusion in self._page_types:
            if pattern.search(target):
                page_type, type_exclusion = name, exclusion
                break
        if type_exclusion:
            return Decision("exclude", type_exclusion, page_type, "en")
        if page_type != self.blog_type:
            return Decision("include", None, page_type, "en")
        return self._blog(path, page_type, lastmod, window)

    def _blog(self, path: str, page_type: str, lastmod: datetime | None, window: tuple[date, date] | None) -> Decision:
        published, source = None, None
        outside = False
        if self._path_date and (m := self._path_date.match(path)):
            year = int(m.group("year"))
            year += 2000 if year < 100 else 0
            month = int(m.group("month")) if m.group("month") else None
            if month:
                published, source = date(year, month, 1), "url_path"
                if window:
                    start, end = window
                    outside = (year, month) < (start.year, start.month) or (year, month) > (end.year, end.month)
            elif window:
                outside = year < window[0].year or year > window[1].year
        # A post is never published after its last modification, so an old lastmod rules it out.
        if window and not outside and lastmod is not None and lastmod.date() < window[0]:
            outside = True
        if outside:
            return Decision("exclude", "blog_outside_window", page_type, "en", published, source)
        return Decision("include", None, page_type, "en", published, source)

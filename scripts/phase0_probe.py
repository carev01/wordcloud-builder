"""Phase 0 probe: robots.txt, sitemaps, feeds and sample pages through self-hosted Firecrawl.

Every network request goes through Firecrawl's POST /v2/scrape at FIRECRAWL_URL,
with no API key. The script:

  * reads robots.txt for each site first and refuses any URL it disallows;
  * sends at most one request every MIN_INTERVAL seconds per target domain;
  * saves every Firecrawl response as JSON under tests/fixtures/<site>/;
  * writes tests/fixtures/phase0_summary.json with the facts the report uses.

Usage:
    FIRECRAWL_URL=http://host:3002 uv run python scripts/phase0_probe.py [stage ...]

Stages: robots, sitemaps, feeds, listings, pages (default: all, in that order).
Responses already saved are reused unless --refresh is given, so a run that
was interrupted resumes without repeating requests.
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
MIN_INTERVAL = 2.0  # seconds between requests to the same domain
USER_AGENTS = ("FirecrawlAgent", "*")  # both must be allowed by robots.txt


class Robots:
    """robots.txt matcher with RFC 9309 wildcards (* and $); the stdlib parser ignores them.

    The longest matching rule wins and Allow wins a tie.
    """

    def __init__(self, text: str = "", allow_all: bool = False, disallow_all: bool = False) -> None:
        self.allow_all, self.disallow_all = allow_all, disallow_all
        self.groups: dict[str, list[tuple[bool, str]]] = {}
        agents: list[str] = []
        in_rules = False
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            field, value = (part.strip() for part in line.split(":", 1))
            field = field.lower()
            if field == "user-agent":
                if in_rules:
                    agents, in_rules = [], False
                agents.append(value.lower())
                self.groups.setdefault(value.lower(), [])
            elif field in ("allow", "disallow"):
                in_rules = True
                if value:
                    for agent in agents:
                        self.groups[agent].append((field == "allow", value))

    @staticmethod
    def _pattern(rule: str) -> re.Pattern:
        anchored = rule.endswith("$")
        body = ".*".join(re.escape(part) for part in rule.rstrip("$").split("*"))
        return re.compile("^" + body + ("$" if anchored else ""))

    def can_fetch(self, agent: str, url: str) -> bool:
        if self.allow_all:
            return True
        if self.disallow_all:
            return False
        parts = urlsplit(url)
        target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        rules = self.groups.get(agent.lower())
        if rules is None:
            rules = self.groups.get("*", [])
        best = (-1, True)
        for allow, rule in rules:
            if self._pattern(rule).match(target):
                best = max(best, (len(rule), allow))
        return best[1]

# Plain HTTP engine: no JavaScript, real status codes and redirects, and the only engine Akamai
# accepts on Cohesity and Rubrik. This build has no engine for `location`, so the language
# preference is sent as a header instead.
PLAIN_ENGINE = {"fastMode": True, "headers": {"Accept-Language": "en-US,en;q=0.9"}}

SITES: dict[str, dict] = {
    "veeam": {
        "base": "https://www.veeam.com",
        # robots.txt, sitemaps and the listing were saved with the browser engine before the
        # switch; page-*.browser.json keeps the browser version of the five pages for comparison
        "scrape_options": PLAIN_ENGINE,
        "sitemap_guesses": ["/sitemap.xml", "/blog/sitemap_index.xml"],
        # per-language sitemaps are listed in robots.txt; they are recorded, not fetched
        "sitemap_skip": r"^/[a-z]{2}(-[a-z]{2,3})?/sitemap\.xml$",
        "feeds": [],
        "listings": ["/blog/"],
        "pages": {
            "product": [
                "/products/veeam-data-platform",
                "/products/saas/backup-microsoft-office-365.html",
            ],
            # in the 6-month window according to post-sitemap3.xml lastmod
            "blog": [
                "/blog/microsoft-365-data-readiness.html",
                "/blog/data-ai-trust-resolutions-2027.html",
                "/blog/q4-2026-innovation-pulse-resilience-security-stack.html",
            ],
        },
    },
    "cohesity": {
        "base": "https://www.cohesity.com",
        # Akamai denies the headless browser engine; Firecrawl's plain HTTP engine is accepted
        "scrape_options": PLAIN_ENGINE,
        "sitemap_guesses": [],
        # language sitemaps from robots.txt (de, fr, jp, es, br, kr) are recorded, not fetched
        "sitemap_skip": r"^/sitemap\.(?!us\.)[a-z]{2}\.xml$",
        "feeds": ["/feed/?rss", "/feed/?paged=2"],
        "listings": ["/blogs/"],
        "pages": {
            "product": ["/platform/dataprotect/", "/platform/fortknox/"],
            "blog": [
                "/blogs/introducing-cohesity-photon/",
                "/blogs/cohesity-supports-federal-guidance-on-post-quantum-cryptography/",
                "/blogs/3-entra-id-recovery-moves-to-rehearse-before-you-need-them/",
            ],
        },
    },
    "rubrik": {
        "base": "https://www.rubrik.com",
        "scrape_options": PLAIN_ENGINE,
        "sitemap_guesses": [],
        "sitemap_skip": r"^/[a-z_]{2,5}\.sitemap\.xml$",
        "feeds": [],
        "listings": ["/blog"],
        "pages": {
            "product": ["/products/data-protection", "/products/identity-recovery"],
            "blog": [
                "/blog/technology/26/11/when-microsoft-365-is-disrupted-what-keeps-your-business-running",
                "/blog/company/26/12/rubrik-aligns-with-federal-guidance-on-post-quantum-cryptography-and-our-work-is-accelerating",
                "/blog/technology/26/11/detect-investigate-and-recover-introducing-cyber-recovery-for-github-and-azure-devops",
            ],
        },
    },
}


BLOCK_MARKERS = ("errors.edgesuite.net", "<title>Access Denied</title>")


def is_block_page(response: dict | None) -> bool:
    """Akamai answers 403 with a tiny 'Access Denied' page; Firecrawl still reports statusCode 200."""
    raw = ((response or {}).get("data") or {}).get("rawHtml") or ""
    return len(raw) < 2000 and any(marker.lower() in raw.lower() for marker in BLOCK_MARKERS)


class Probe:
    def __init__(self, firecrawl_url: str, refresh: bool = False) -> None:
        self.fc = firecrawl_url.rstrip("/")
        self.refresh = refresh
        self.http = httpx.Client(timeout=httpx.Timeout(180.0, connect=10.0))
        self.last_request: dict[str, float] = {}
        self.robots: dict[str, Robots] = {}
        self.blocked: set[str] = set()  # sites whose WAF refused us; no further requests are sent
        self.log: list[dict] = []

    # ---- politeness -----------------------------------------------------
    def _wait_turn(self, host: str) -> None:
        last = self.last_request.get(host)
        if last is not None:
            delay = MIN_INTERVAL - (time.monotonic() - last)
            if delay > 0:
                time.sleep(delay)

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.path == "/robots.txt":
            return True
        parser = self.robots.get(parts.netloc)
        if parser is None:
            raise RuntimeError(f"robots.txt for {parts.netloc} not loaded; run the robots stage first")
        return all(parser.can_fetch(agent, url) for agent in USER_AGENTS)

    # ---- firecrawl --------------------------------------------------------
    def scrape(self, site: str, name: str, url: str, **options) -> dict | None:
        """Scrape one URL through Firecrawl and save the response as a fixture."""
        # sitemap responses are megabytes of XML: stored gzipped
        path = FIXTURES / site / (f"{name}.json.gz" if name.startswith("sitemap-") else f"{name}.json")
        if path.exists() and not self.refresh:
            saved = json.loads(read_fixture(path))
            if not is_block_page(saved):
                return saved
        if site in self.blocked:
            print(f"  SKIP (site blocked us) {url}")
            return None
        if not self.allowed(url):
            print(f"  SKIP (robots.txt disallows) {url}")
            self.log.append({"site": site, "name": name, "url": url, "skipped": "robots"})
            return None
        host = urlsplit(url).netloc
        # maxAge is not sent: this self-hosted build rejects it as an unrecognized key
        body = {"url": url, "formats": ["rawHtml"], **SITES[site].get("scrape_options", {}), **options}
        response = None
        for attempt in range(1, 7):
            self._wait_turn(host)
            started = time.monotonic()
            try:
                r = self.http.post(f"{self.fc}/v2/scrape", json=body)
                self.last_request[host] = time.monotonic()
                try:
                    response = r.json()
                except ValueError:
                    response = {"success": False, "error": r.text[:500]}
                response["_probe"] = {
                    "requested_url": url,
                    "request_body": body,
                    "http_status_from_firecrawl": r.status_code,
                    "seconds": round(time.monotonic() - started, 2),
                    "attempt": attempt,
                }
                # 502/503/504 here come from Firecrawl itself (restart, ingress), not the site
                if r.status_code in (502, 503, 504):
                    raise httpx.TransportError(f"firecrawl answered {r.status_code}")
                break
            except httpx.TransportError as exc:
                self.last_request[host] = time.monotonic()
                wait = min(15 * attempt, 60)
                print(f"  firecrawl unreachable ({exc!r}); retry {attempt}/6 in {wait}s")
                time.sleep(wait)
        if response is None:
            raise SystemExit("Firecrawl is unreachable; fix FIRECRAWL_URL or the service and rerun")
        path.parent.mkdir(parents=True, exist_ok=True)
        blocked = is_block_page(response)
        if blocked:
            self.blocked.add(site)
            path = path.with_suffix(".blocked.json")
        elif not response.get("success"):
            # keep failures out of the reusable fixtures so a rerun tries again
            path = path.with_suffix(".error.json")
        payload = json.dumps(response, ensure_ascii=False, indent=1)
        # Pages embed their owner's client-side keys (Rubrik: a Google Maps key in a <meta> tag).
        # They are public on the site, but fixtures are committed, so they are masked.
        payload = re.sub(r"AIza[0-9A-Za-z_\-]{35}", "REDACTED-THIRD-PARTY-API-KEY", payload)
        if path.suffix == ".gz":
            path.write_bytes(gzip.compress(payload.encode()))
        else:
            path.write_text(payload)
        data = response.get("data") or {}
        meta = data.get("metadata") or {}
        print(
            f"  {name}: firecrawl={response['_probe']['http_status_from_firecrawl']} "
            f"site={meta.get('statusCode')} rawHtml={len(data.get('rawHtml') or '')}B "
            f"md={len(data.get('markdown') or '')}B {response['_probe']['seconds']}s"
            + (f" error={response.get('error')!r:.200}" if not response.get("success") else "")
            + (" BLOCKED (Access Denied page)" if blocked else "")
        )
        self.log.append(
            {
                "site": site,
                "name": name,
                "url": url,
                "success": bool(response.get("success")) and not blocked,
                "blocked": blocked,
                "site_status": meta.get("statusCode"),
                "final_url": meta.get("url"),
                "content_type": meta.get("contentType"),
                "raw_bytes": len(data.get("rawHtml") or ""),
                "seconds": response["_probe"]["seconds"],
            }
        )
        return None if blocked else response


def read_fixture(path: Path) -> str:
    return gzip.decompress(path.read_bytes()).decode() if path.suffix == ".gz" else path.read_text()


def raw_text(response: dict | None) -> str:
    """Return the body of a text resource (robots.txt, XML) from a Firecrawl response."""
    if not response:
        return ""
    raw = (response.get("data") or {}).get("rawHtml") or ""
    # A browser engine wraps plain text in <html><body><pre>…</pre>
    m = re.search(r"<pre[^>]*>(.*?)</pre>", raw, re.S)
    if m and "<urlset" not in raw and "<sitemapindex" not in raw and "<rss" not in raw:
        return html.unescape(m.group(1))
    return raw


def status(response: dict | None) -> int | None:
    return ((response or {}).get("data") or {}).get("metadata", {}).get("statusCode")


def slug(path: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-") or "root"


def parse_sitemap(xml: str) -> dict:
    """Parse a sitemap or sitemap index with regexes (tolerant of browser-wrapped XML)."""
    # Chrome's XML viewer returns the document twice: the source inside a hidden div, then a
    # pretty-printed copy made of <span>s. Keep only the source.
    marker = 'id="webkit-xml-viewer-source-xml">'
    if marker in xml:
        xml = xml.split(marker, 1)[1].split("</div>", 1)[0]
    kind = "sitemapindex" if "<sitemapindex" in xml else "urlset" if "<urlset" in xml else "other"
    entries = []
    for block in re.findall(r"<(?:url|sitemap)>(.*?)</(?:url|sitemap)>", xml, re.S):
        loc = re.search(r"<loc>\s*(.*?)\s*</loc>", block, re.S)
        lastmod = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", block, re.S)
        if loc:
            entries.append(
                {
                    "loc": html.unescape(loc.group(1).replace("<![CDATA[", "").replace("]]>", "")),
                    "lastmod": lastmod.group(1) if lastmod else None,
                    "hreflang": sorted(set(re.findall(r'hreflang="([^"]+)"', block))),
                }
            )
    return {"kind": kind, "entries": entries}


def first_segments(urls: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for u in urls:
        seg = urlsplit(u).path.strip("/").split("/")[0]
        counts[seg] = counts.get(seg, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))


# ---- stages ------------------------------------------------------------------


def stage_robots(p: Probe, summary: dict) -> None:
    for site, cfg in SITES.items():
        print(f"[robots] {site}")
        url = cfg["base"] + "/robots.txt"
        resp = p.scrape(site, "robots", url)
        if site in p.blocked or resp is None:
            # No robots.txt means no permission: nothing else is requested from this site.
            p.blocked.add(site)
            summary[site]["robots"] = {"status": "blocked", "sitemaps": []}
            continue
        text = raw_text(resp)
        # The browser engine always reports status 200, so the body decides: it must look like
        # a robots file. (A real 404 would also arrive as "200" with an HTML error page.)
        if re.search(r"(?im)^\s*(user-agent|sitemap|disallow)\s*:", text):
            parser = Robots(text)
        else:
            raise SystemExit(f"could not read {url} (status {status(resp)}); refusing to continue without robots.txt")
        p.robots[urlsplit(url).netloc] = parser
        (FIXTURES / site / "robots.txt").write_text(text)
        summary[site]["robots"] = {
            "status": status(resp),
            "sitemaps": re.findall(r"(?im)^\s*sitemap:\s*(\S+)", text),
            "crawl_delay": re.findall(r"(?im)^\s*crawl-delay:\s*(\S+)", text),
            "user_agents": re.findall(r"(?im)^\s*user-agent:\s*(.+?)\s*$", text),
            "disallow_count": len(re.findall(r"(?im)^\s*disallow:\s*\S", text)),
        }


def stage_sitemaps(p: Probe, summary: dict, max_children: int = 60) -> None:
    for site, cfg in SITES.items():
        print(f"[sitemaps] {site}")
        queue = list(summary[site]["robots"]["sitemaps"])
        queue += [cfg["base"] + g for g in cfg["sitemap_guesses"] if cfg["base"] + g not in queue]
        seen: set[str] = set()
        out: dict[str, dict] = {}
        while queue and len(seen) < max_children:
            url = queue.pop(0)
            if url in seen or urlsplit(url).netloc != urlsplit(cfg["base"]).netloc:
                continue
            if cfg.get("sitemap_skip") and re.search(cfg["sitemap_skip"], urlsplit(url).path):
                out[url] = {"status": "not fetched (per-language sitemap)"}
                continue
            seen.add(url)
            resp = p.scrape(site, "sitemap-" + slug(urlsplit(url).path), url)
            parsed = parse_sitemap(raw_text(resp))
            locs = [e["loc"] for e in parsed["entries"]]
            info = {
                "status": status(resp),
                "final_url": ((resp or {}).get("data") or {}).get("metadata", {}).get("url"),
                "kind": parsed["kind"],
                "count": len(locs),
                "with_lastmod": sum(1 for e in parsed["entries"] if e["lastmod"]),
                "with_hreflang": sum(1 for e in parsed["entries"] if e["hreflang"]),
            }
            if parsed["kind"] == "sitemapindex":
                info["children"] = locs
                queue += locs
            elif parsed["kind"] == "urlset":
                info["first_segments"] = dict(list(first_segments(locs).items())[:40])
                info["blog_urls"] = sum(1 for u in locs if "/blog" in urlsplit(u).path)
                (FIXTURES / site / ("urls-" + slug(urlsplit(url).path) + ".json")).write_text(
                    json.dumps(parsed["entries"], indent=0)
                )
            out[url] = info
        summary[site]["sitemaps"] = out


def stage_feeds(p: Probe, summary: dict) -> None:
    for site, cfg in SITES.items():
        feeds = {}
        for path in cfg["feeds"]:
            print(f"[feeds] {site} {path}")
            url = cfg["base"] + path
            resp = p.scrape(site, "feed-" + slug(path), url)
            xml = raw_text(resp)
            items = []
            for block in re.findall(r"<item>(.*?)</item>", xml, re.S):
                link = re.search(r"<link>\s*(.*?)\s*</link>", block, re.S)
                date = re.search(r"<pubDate>\s*(.*?)\s*</pubDate>", block, re.S)
                items.append({"link": link.group(1) if link else None, "pubDate": date.group(1) if date else None})
            feeds[url] = {
                "status": status(resp),
                "is_rss": "<rss" in xml,
                "items": len(items),
                "first": items[0] if items else None,
                "last": items[-1] if items else None,
                "all_items": items,
            }
        summary[site]["feeds"] = feeds


def stage_listings(p: Probe, summary: dict) -> None:
    for site, cfg in SITES.items():
        listings = {}
        for path in cfg["listings"]:
            print(f"[listings] {site} {path}")
            url = cfg["base"] + path
            resp = p.scrape(site, "listing-" + slug(path), url)
            raw = ((resp or {}).get("data") or {}).get("rawHtml") or ""
            hrefs = sorted(set(re.findall(r'href="([^"#?]+)', raw)))
            listings[url] = {
                "status": status(resp),
                "raw_bytes": len(raw),
                "hrefs": len(hrefs),
                "blog_hrefs": [h for h in hrefs if "/blog" in h],
                "hreflang": sorted(set(re.findall(r'hreflang="([^"]+)"', raw))),
            }
        summary[site]["listings"] = listings


def stage_pages(p: Probe, summary: dict) -> None:
    for site, cfg in SITES.items():
        pages = {}
        for kind, paths in cfg["pages"].items():
            for i, path in enumerate(paths, 1):
                print(f"[pages] {site} {kind} {path}")
                url = cfg["base"] + path
                resp = p.scrape(
                    site,
                    f"page-{kind}-{i}",
                    url,
                    formats=["markdown", "rawHtml"],
                    onlyMainContent=True,
                )
                data = (resp or {}).get("data") or {}
                raw = data.get("rawHtml") or ""
                pages[url] = {
                    "kind": kind,
                    "status": status(resp),
                    "data_keys": sorted(data.keys()),
                    "metadata_keys": sorted((data.get("metadata") or {}).keys()),
                    "markdown_words": len((data.get("markdown") or "").split()),
                    "html_lang": (re.search(r"<html[^>]*\blang=\"([^\"]+)\"", raw) or [None, None])[1],
                    "canonical": (re.search(r'<link[^>]*rel="canonical"[^>]*href="([^"]+)"', raw) or [None, None])[1],
                    "hreflang": sorted(set(re.findall(r'hreflang="([^"]+)"', raw))),
                }
        summary[site]["pages"] = pages


STAGES = {
    "robots": stage_robots,
    "sitemaps": stage_sitemaps,
    "feeds": stage_feeds,
    "listings": stage_listings,
    "pages": stage_pages,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("stages", nargs="*", default=list(STAGES), choices=list(STAGES) + [[]])
    ap.add_argument("--refresh", action="store_true", help="ignore saved responses and fetch again")
    ap.add_argument("--sites", nargs="+", choices=list(SITES), default=list(SITES))
    args = ap.parse_args()
    firecrawl_url = os.environ.get("FIRECRAWL_URL")
    if not firecrawl_url:
        print("FIRECRAWL_URL is not set", file=sys.stderr)
        return 2
    summary_path = FIXTURES / "phase0_summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    for site in list(SITES):
        if site not in args.sites:
            del SITES[site]
            continue
        summary.setdefault(site, {})
    p = Probe(firecrawl_url, refresh=args.refresh)
    stages = list(args.stages)
    if "robots" not in stages:
        stages.insert(0, "robots")  # robots.txt is always loaded first (from fixtures when saved)
    for name in STAGES:
        if name in stages:
            STAGES[name](p, summary)
            summary_path.write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    log_path = FIXTURES / "phase0_requests.jsonl"
    with log_path.open("a") as fh:
        for row in p.log:
            fh.write(json.dumps(row) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

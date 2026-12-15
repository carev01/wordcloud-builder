# Commvault: probe, rules and first collection

Backlog item 4, done on 2026-12-14 and 2026-12-15. Scope answered by the owner: `www.commvault.com`
only, same rules as the other vendors, no stop for review before the report.

## What the site allows

- **robots.txt** is readable and sets `Crawl-delay: 5`. We send one request every 5 seconds, one at
  a time (`min_seconds_per_request: 5`, `parallel: 1` in `config/sites/commvault.yaml`). Discovery
  now refuses to run against any site whose crawl delay is longer than our configured pace.
- **Sitemaps:** a WordPress index (`wp-sitemap.xml`) with one sitemap per content type and locale.
  Only the 22 US-English ones are followed. Staff biographies (282 URLs) are not followed.
- **Engine:** the plain HTTP engine is accepted, as for the other three sites.
- **Dates:** blog posts and press releases carry `datePublished` in JSON-LD; the sitemap has no
  publish date, so a recently changed post's age is only known once it is read.

## Run 10 (full, Commvault only)

Started 2026-12-14 23:14 UTC, finished 2026-12-15 03:48 UTC (4 h 34 min, almost all of it the
5-second pace).

| | URLs |
|---|---|
| Found in the sitemaps | 3,356 |
| Excluded by rule before any request | 624 (472 blog posts last changed more than 6 months ago; the rest legal, forms, listings, language, utility) |
| Requested | 2,732 |
| Kept | 1,195 |
| Dropped after reading | 1,502 |
| Failed | 35 |

Dropped after reading:

| Reason | Pages | What they are |
|---|---|---|
| Too short (under 80 words) | 1,111 | 940 resource pages that are only a download or video link; 98 old page shells with an empty body; 43 case-study stubs |
| Blog post older than 6 months | 57 | By the post's real date, read from the page |
| Duplicate of another URL | 241 | The page names another URL as canonical |
| Redirects to another domain | 72 | Mostly events and webinars hosted elsewhere |
| Redirects to a listing, language or legal page | 21 | |

The empty shells were checked by hand on `/air-gap-protect`: the page body is empty with the
plain engine and with the browser engine alike, so nothing is being missed by not running JavaScript.

Failed: 17 pages answer 404; 9 fetches failed in Firecrawl after five attempts with no usable answer, and those pages are set aside as "no content"; 9 event
pages answered 403. The 403s are single past-event pages, spread over ten minutes, with normal
pages succeeding in between: the site was not refusing us, so nothing was retried or worked around.

## What is stored

1,195 pages, 1.3 million words. 24 are not English (French, German, Italian, Spanish case studies
and pages with untranslated slugs) and are left out of the counts.

| Page type | Pages |
|---|---|
| Press releases | 292 (40 from the last 6 months; the rest only count with the history toggle) |
| Product | 206 |
| Guides (`/learn`, `/explore`) | 160 |
| Blog (15 June to 10 December 2026) | 114 |
| Resource | 114 |
| Campaign | 86 |
| Event | 60 |
| Customer | 52 |
| Partner | 52 |
| Solution | 34 |
| Competitive | 16 |
| Company | 9 |

## Terms

- The top 100 terms show no menu, footer or cookie-banner leftovers.
- Product names were first seeded from page names, then refined from the collected text with the
  method used for the other vendors (`config/products.yaml`). Names that are also ordinary phrases
  are only matched with "Commvault" in front, so "identity resilience" still counts as a phrase.
- Brand words: commvault, metallic, clumio, appranix, hyperscale, arlie, threatwise, satori, cvlt,
  readiverse, airgap (`config/stopwords/brands.yaml`).

## Known limits

- Most of Commvault's resource library (datasheets, white papers, videos) is behind download links;
  only the landing text is public, and it is usually too short to count.
- A full Commvault refresh takes hours whenever many pages are due, because of the 5-second pace.
  Routine runs only fetch new, changed or aged pages.

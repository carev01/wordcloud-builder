# First full collection, in the cluster (2026-12-14)

Job `collect-initial` in namespace `wordcloud-builder`: discovery, then scraping of every included
URL. One pod, no restarts, 1 h 51 min. No circuit breaker opened and Firecrawl never went down.

## Result

| | Veeam | Cohesity | Rubrik | Total |
| --- | ---: | ---: | ---: | ---: |
| URLs queued | 2,113 | 1,176 | 1,591 | 4,880 |
| **Documents stored** | **1,752** | **1,126** | **1,281** | **4,159** |
| Dropped at validation | 338 | 50 | 275 | 663 |
| Failed | 23 | 0 | 35 | 58 |
| Words stored (markdown, before cleaning) | 1.63 M | 1.26 M | 0.97 M | 3.86 M |

Integrity: 4,880 jobs for 4,880 distinct URLs; 4,159 documents for 4,159 distinct URLs; no job is
`done` without a document. 4,842 jobs needed one attempt; 38 used all five and failed.

Blog posts inside the window, with a publish date read from every one:

| | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| Posts stored | 111 | 40 | 96 |
| Earliest and latest | 17 Jun to 14 Dec | 18 Jun to 8 Dec | 16 Jun to 11 Dec |
| Pre-filter candidates | 199 | 74 | 105 |

## Documents by page type

| Page type | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| press | 746 | 419 | 327 |
| resource | 319 | 150 | 156 |
| customer | 301 | 120 | 74 |
| educational | 73 | 179 | 191 |
| blog | 111 | 40 | 96 |
| campaign | 15 | 32 | 194 |
| event | – | 7 | 123 |
| product | 85 | 64 | 33 |
| solution | 26 | 67 | 62 |
| partner | 25 | 32 | 19 |
| company | 17 | 9 | 5 |
| competitive | 6 | 3 | – |
| other | 28 | 4 | 1 |

## Why pages were dropped or failed

| Reason | Veeam | Cohesity | Rubrik | What it is |
| --- | ---: | ---: | ---: | --- |
| `too_short` | 136 | 9 | 64 | Under 80 words. On Veeam, 93 are gated white-paper pages (a title and a form). |
| `duplicate_of_canonical` | 111 | 6 | 36 | The page names another inventory URL as its canonical. Veeam keeps many old `.html` aliases of newer pages. |
| `blog_outside_window` | 86 | 34 | – | The publish date on the page is before 14 Jun; the sitemap only showed a later edit. |
| `redirected_to_other_domain` | 3 | – | 163 | **Rubrik webinars redirect to `rubrik.ondemand.goldcast.io`**, a webinar platform. |
| `redirected_to_listing` and others | 2 | 1 | 12 | Redirects to an index, a file or a login. |
| Failed: HTTP 404 | 2 | – | 18 | In the sitemap but gone. Five of Rubrik's were index pages my rules took for posts or events (others of the same kind redirected to a listing); fixed. |
| Failed: Firecrawl got no content | 21 | – | 11 | See below. |
| Failed: refused (403 or block page) | – | – | 6 | Five event pages and one landing page, refused on all five attempts while other Rubrik pages succeeded. |

## Open items

1. **21 Veeam hub pages have no content to scrape:** `/products`, `/solutions`, `/pricing`,
   `/workloads` and their siblings. The server sends a 5 KB shell, and even the browser engine with a
   4-second wait renders an empty `<main>` (only the navigation has text). They are menus rather than
   copy, so the loss is probably small, but they are Veeam's top-level pages. Not solved.
2. **Rubrik's event messaging is thinner than expected.** Of 308 event pages, 123 were stored and 163
   live on Goldcast, outside the three `www` hosts. Scraping Goldcast would be a scope change and
   needs its own robots.txt check. Your call.
3. **Six Rubrik pages are refused individually** (three Gartner event pages, two `/company/sp/`
   pages, one landing page). Cause unknown; I did not retry beyond the five attempts.
4. **Veeam's 93 gated white papers** contribute nothing. If their titles and summaries matter, the
   80-word minimum could be lowered for the `resource` type.

## Fixed after the run

- Rubrik month indexes (`/blog/company/26/11`) and webinar category indexes
  (`/resources/webinars/virtual`) are now excluded as listings, with test cases.
- The database password was printed in a pod log by `cwc init-db`. The code now masks it, the
  password was rotated after the run, and the finished job (with the log) was deleted.

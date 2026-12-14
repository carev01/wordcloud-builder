# Phase 0 report: probe of Veeam, Cohesity and Rubrik through self-hosted Firecrawl

Run on 2026-12-14 with `scripts/phase0_probe.py`. Every response is saved under `tests/fixtures/<site>/`;
the numbers below come from `tests/fixtures/phase0_summary.json` and the `urls-*.json` lists.

## Outcome

All three sites can be probed, and every open point is answered. Three findings change the plan:

1. **Cohesity and Rubrik refuse Firecrawl's browser engine.** Akamai answers "Access Denied" to the
   headless Chrome behind Firecrawl, even for `robots.txt`. Firecrawl's plain HTTP engine
   (`"fastMode": true`) is accepted by both. Veeam accepts both engines.
2. **Both Cohesity and Rubrik publish XML sitemaps that list every blog post.** The plan assumed Cohesity
   had none and that Rubrik's did not cover the blog. Sitemaps become the only discovery source for all
   three sites; RSS, listing pages and `/v2/map` are not needed.
3. **With the browser engine, Firecrawl's `statusCode` is always 200** and redirects are invisible, so a
   block page looks like a successful scrape. The plain engine reports real status codes and final URLs.

**Decided after review (2026-12-14):** all three sites are scraped with the plain HTTP engine. Veeam
was re-tested with it and works. Rubrik's webinar and event pages are included. See
"Follow-up after review".

## What was collected

| Site | robots.txt | Sitemaps fetched | Other | Pages (markdown + rawHtml) | Engine |
| --- | --- | --- | --- | --- | --- |
| Veeam | yes | `/sitemap.xml`, `/blog/sitemap_index.xml`, `/blog/post-sitemap{1,2,3}.xml`, `/blog/author-sitemap.xml` | `/blog/` listing | 2 product, 3 blog | pages: plain HTTP (browser copies kept as `page-*.browser.json`); robots, sitemaps, listing: browser |
| Cohesity | yes | `/sitemap.xml` (index), `/sitemap.us.xml` | RSS feed (2 requests), `/blogs/` listing | 2 product, 3 blog | plain HTTP |
| Rubrik | yes | `/sitemap.xml`, `/sitemap-eds.xml` | `/blog` listing | 2 product, 3 blog | plain HTTP |

The 15 pages scraped:

| Site | Product pages | Blog posts |
| --- | --- | --- |
| Veeam | `/products/veeam-data-platform`, `/products/saas/backup-microsoft-office-365.html` | `microsoft-365-data-readiness`, `data-ai-trust-resolutions-2027`, `q4-2026-innovation-pulse-resilience-security-stack` |
| Cohesity | `/platform/dataprotect/`, `/platform/fortknox/` | `introducing-cohesity-photon`, `cohesity-supports-federal-guidance-on-post-quantum-cryptography`, `3-entra-id-recovery-moves-to-rehearse-before-you-need-them` |
| Rubrik | `/products/data-protection`, `/products/identity-recovery` | `technology/26/11/when-microsoft-365-is-disrupted-…`, `company/26/12/rubrik-aligns-with-federal-guidance-…`, `technology/26/11/detect-investigate-and-recover-…` |

Politeness: the script waits 2 seconds between requests to the same domain and checks every URL
against that site's `robots.txt` (wildcards included) before requesting it. Per-language sitemaps were
recorded from `robots.txt` but not fetched. Requests sent per site, including the refused ones:
about 16 to Veeam, 17 to Cohesity, 16 to Rubrik.

Two things happened outside the script and are worth knowing:

- While both sites were refusing Firecrawl, I fetched each `robots.txt` once with plain `curl` and once
  with Claude's web fetcher, to tell an IP block from a client block. Both got HTTP 403. These four
  requests did not go through Firecrawl.
- Seven requests through the browser engine (4 to Rubrik, 3 to Cohesity) returned Akamai's block page.

## Answers to "Still to confirm in Phase 0"

### 1. robots.txt of all three sites

All three were read and none blocks the pages this project wants. Each has a single `User-agent: *`
group and **no `Crawl-delay`**. Full copies are in `tests/fixtures/<site>/robots.txt`.

| Site | What it disallows | Effect on us |
| --- | --- | --- |
| Veeam | 41 rules, most with wildcards: PDFs and `/files/`, `/message.html`, `/*-form*`, `*/download.html`, `/*signin.html`, `/blog/*tag/`, `/blog/*?s=`, `*/resource-registration/`, `/beta/`, `/inc/`, `/source/` | Matches the plan's exclusions (forms, logins, tag listings). One URL in the English sitemap is disallowed (`/*-form-`). |
| Cohesity | `/wp-login.php`, `/wp-admin/`, seven video-ID URLs, seven specific PDFs | Nothing in scope is disallowed. |
| Rubrik | `/wp-admin/`, `/api/`, `/_next/`, `/search-results?searchTerm=`, three `/content/…` paths, one PDF. Explicit `Allow: /cxo/` and `/customers/` | Nothing in scope is disallowed. `/api/` is off limits, so no calling back-end endpoints. |

Python's standard `urllib.robotparser` ignores `*` and `$`, so it would have let Veeam's wildcard rules
through. The probe has its own matcher (`Robots` class, tested against Veeam's file); Phase 1 should
reuse it or adopt a library that implements RFC 9309.

### 2. Does Veeam have an English `/sitemap.xml` at the root, and does it include the blog?

Yes, it exists; no, it has no blog URLs.

- `/sitemap.xml` is a flat list of **4,255 URLs, all with `lastmod`** (2017-04 to 2026-12-11).
- The blog has its own sitemaps, listed in `robots.txt`: `/blog/post-sitemap1.xml`, `2` and `3`
  (**2,608 URLs: 1,332 English posts and 1,275 localized ones**, plus the blog home). Every entry has
  `lastmod` **and hreflang annotations**, so the plan's statement that no sitemap publishes hreflang is
  wrong for Veeam's blog.
- **199 English posts have a `lastmod` inside the window** (since 2026-06-14). `lastmod` is the
  modification date, so this is an upper bound; the publish date still comes from
  `article:published_time`. In the 3 posts scraped, the two dates differed by 1 to 3 seconds.
- The "English" root sitemap is not clean: it holds **1,376 KB articles** (`/kb1234`), 746 press
  releases, 302 customer stories, 198 video pages, 170 change-log pages and **41 localized URLs**
  (`/fr/…`, `/de/…`, `/pt/…`). The filters in the plan are all needed.
- `/blog/post-sitemap.xml` is the same file as `post-sitemap1.xml`, and
  `/blog/html5-blank-sitemap.xml` returns the index again. Dedupe by URL.

### 3. Where does Rubrik list its blog posts?

In `/sitemap.xml` itself: a flat list of **2,753 URLs, of which 1,112 are under `/blog/`**
(1,064 posts, 42 author pages, 6 category indexes). 2,734 entries have `lastmod`.

- Post URLs come in **two shapes**, not one: `/blog/{category}/{YY}/{M}/{slug}` (974 posts) and
  `/blog/{category}/{YY}/{slug}` with **no month** (90 posts). 27 older posts use a four-digit year.
- There are **six categories**, not three: `technology`, `company`, `products-solutions`,
  `architecture`, `customers`, `ai`.
- By URL path, **106 posts fall in June to December 2026**, and 9 more are `/26/` with no month.
- `robots.txt` also lists `/sitemap-eds.xml` (122 URLs: product, company and newsroom pages on a newer
  page template, 84 of them also in the main sitemap), `training.rubrik.com/sitemap.xml` and
  `rubrik.com/cxo/sitemap.xml` (other hosts, out of scope, not fetched).

### 4. Does Cohesity's RSS cover 6 months, or paginate?

Neither. The feed returns **10 items, from 2026-10-28 to 2026-12-08**, and `?paged=2` returns the
same 10. It is not WordPress: `/feed/?rss` redirects to an Adobe AEM servlet
(`/bin/cohesity/blogsrss/`).

It is not needed, because Cohesity **does** have XML sitemaps. `robots.txt` lists `/sitemap.xml`
(an index) and one sitemap per region. `/sitemap.us.xml` has **2,272 English URLs, all with `lastmod`,
943 of them blog posts** at `/blogs/{slug}/`. 75 blog entries have a `lastmod` inside the window.

The RSS feed stays useful for one thing: its `pubDate` is a true publish date for the newest 10 posts.

### 5. Does Rubrik's blog listing need JavaScript to show every post?

Yes. The HTML the server sends for `/blog` contains **3 post links** and a "Load More" button; the rest
is loaded by script. The browser engine could render it, but Akamai refuses that engine.
This no longer matters: the sitemap lists all 1,064 posts. Listing pages should not be used for
discovery on any of the three sites. (Cohesity's `/blogs/` also shows only 3 posts in its HTML.)

### 6. Full list of language prefixes

| Site | Prefixes confirmed | Source | Difference from the plan |
| --- | --- | --- | --- |
| Veeam, site | `/de/ /jp/ /cn/ /es-lat/ /br/ /tr/ /cz/ /pl/ /nl/ /es/ /ru/ /it/ /fr/` and `/pt/` | 13 per-language sitemaps in `robots.txt`; `/pt/` URLs inside the English sitemap | Adds `/es-lat/`, `/cz/`, `/pl/` |
| Veeam, blog | `/blog/{jp,es,fr,pt,de,it,cn,nl}/` | Blog sitemaps and the language links on `/blog/` | Adds `nl`. The plan's `cz`, `pl`, `tr` do not appear in the blog sitemaps; keep them excluded anyway |
| Cohesity | `/de-de/ /fr-fr/ /ja-jp/ /pt-br/ /ko-kr/ /es-es/` | hreflang links on the product pages; regional sitemaps `de fr jp es br kr` | Same six as the plan |
| Rubrik | `/de/ /fr/ /ja/ /it/ /nl/ /id/ /tr_tr/` | Per-language sitemaps in `robots.txt`; hreflang on pages shows `de fr it ja` | Adds `de`, `ja`, `nl`, `id`, `tr_tr`. I saw no `/en/` URL anywhere |

**The plan's generic rule for Rubrik ("other two-letter prefixes") must go.** `/lp/` is a two-letter
path with 172 English landing pages. Use the explicit list.

## Firecrawl: what this installation does

| Item | Finding |
| --- | --- |
| Deployment | Helm chart `firecrawl-0.2.0` on k3s, image `ghcr.io/firecrawl/firecrawl` build `97f726cb`, digest `sha256:16fe513d…` (referenced as `:latest` during the probe, by digest since the fix). Not the `v2.11.162` the plan mentions, and not docker-compose, so the plan's notes about compose volumes do not apply. |
| Authentication | Requests with no API key are accepted, and so are requests with a made-up key. |
| Browser engine | Not Firecrawl's Playwright service: a custom adapter (`fc-bl-adapter`) that calls Browserless `/content`. User agent contains `HeadlessChrome/159`. |
| Plain engine | `"fastMode": true` skips the browser and fetches with Node's HTTP client (user agent `undici`). No JavaScript runs. |
| `/v2/map`, `/v2/batch/scrape` | Both answer on `example.com`. Not used against the vendors. |

Parameters from the plan, tested on `example.com`:

| Parameter | Result |
| --- | --- |
| `formats`, `onlyMainContent`, `includeTags`, `excludeTags`, `waitFor`, `timeout`, `headers`, `blockAds`, `removeBase64Images`, `fastMode`, `proxy: "basic"` | Accepted |
| `maxAge` | **Rejected**: "Unrecognized key". Not needed: this build has no cache (see "Follow-up after review"). |
| `location.languages`, `location.country` | **The scrape fails** with "All scraping engines failed". Replaced by an `Accept-Language` header (see "Follow-up after review"). |
| `storeInCache` | Rejected: "Unrecognized key" |

How the two engines differ, measured on `httpbin.org`:

| Behavior | Browser engine | Plain engine (`fastMode`) |
| --- | --- | --- |
| A page that returns 404 | `statusCode: 200` | `statusCode: 404` |
| A redirect | `metadata.url` stays the requested URL | `metadata.url` is the final URL |
| `contentType` | Always `text/html` | The real one (`application/xml`, `application/rss+xml`) |
| XML and plain text | Wrapped in Chrome's viewer markup; XML arrives twice | Returned as is |
| Akamai on Cohesity and Rubrik | "Access Denied" page, reported as success with status 200 | Accepted |
| JavaScript-rendered content | Rendered | Missing |

The browser engine's status is always 200 because the adapter passes on Browserless's own HTTP status,
not the page's. As it stands, the plan's rules for 404, 410, 429 and the circuit breaker would never
fire with that engine.

### Metadata fields returned

`data` holds exactly `markdown`, `rawHtml` and `metadata`. Firecrawl copies every `<meta>` tag of the
page into `metadata`, so the keys vary by site and template. Across the 15 pages:

| Group | Fields | Present on |
| --- | --- | --- |
| Added by Firecrawl | `scrapeId`, `sourceURL`, `url`, `statusCode`, `contentType`, `proxyUsed`, `concurrencyLimited` | All 15 |
| Page basics | `title`, `description`, `favicon`, `viewport` | All 15 |
| Language | `language` (from `<html lang>`) | 14 of 15; missing on Rubrik's `/products/identity-recovery` |
| Open Graph, plus Firecrawl's camelCase copies | `og:title`, `og:description`, `og:image`, `og:url`, `og:type`, `og:locale`, `og:site_name` and `ogTitle`, `ogDescription`, `ogImage`, `ogUrl`, `ogLocale`, `ogSiteName` | All sites (`og:locale` not on Veeam product pages) |
| Publish and modify dates | `article:published_time`, `article:modified_time`, with copies `publishedTime`, `modifiedTime` | Veeam blog (both); Cohesity product pages (both); **Cohesity blog: modified only**; Rubrik: none |
| Dates, other spelling | `published-time`, `modified-time` | Veeam product pages; Rubrik's newer-template page |
| Template hints | `template`, `pagetype`, `page-category`, `products`, `content-page-ref` | Veeam product (`pagetype: product:individual`, `template: pdp`), Cohesity (`template: blog-detail`, `products-and-solutions`), Rubrik (`template: blog-redesign-page`, `content-page`) |
| Other | `author`, `robots`, `keywords`, `twitter:*`, `article:publisher`, site-specific tags | Varies |

Not returned: canonical URL, hreflang links, or any error field. Canonical, `<html lang>` and
hreflang have to be read from `rawHtml`, as the plan intended.

### Where each site's post date comes from

| Site | Publish date | Checked on |
| --- | --- | --- |
| Veeam | `article:published_time` meta tag (also in JSON-LD `datePublished`) | 3 posts |
| Cohesity | Only as visible text at the top of the post (`December 04 2026`). `article:modified_time`, JSON-LD `dateModified`, the "Last updated" footer and the sitemap `lastmod` are all the modification date. One post was published 4 Dec and modified 10 Dec. | 3 posts |
| Rubrik | Only as visible text, run together with other words: `TechnologyNov 13, 202612 min read`. No meta tag, no JSON-LD. The URL gives year and (usually) month. | 3 posts |

### Quality of the markdown with `onlyMainContent: true`

Word counts are healthy on all 15 pages (700 to 4,000 words), so the plain engine gets the real
content on Cohesity and Rubrik. Boilerplate still leaks through and confirms the need for step 5:

- Veeam blog: breadcrumbs, "REQUEST A DEMO", table of contents, related posts, the newsletter form.
- Veeam product: "Skip to main content" and a stray authoring note ("Paste your embed code here…").
- Cohesity: a literal "Loading" at the start and end, related-post cards, "Last updated" line.
- Rubrik blog: "Skip to Main Content", "Related Articles", "Blogs by This Author".
- **Rubrik pages on the newer template** (the `/sitemap-eds.xml` set): the raw HTML carries layout
  tokens that a browser would hide, so the markdown contains lines such as `split`, `white-70`,
  `button | primary | md | true`. These pages also have no `<html lang>`.

Canonical URLs matter: Veeam's `/products/saas/backup-microsoft-office-365.html` declares
`/environments/productivity/microsoft-office-365-backup` as canonical, and Rubrik's
`/products/identity-recovery` declares `/products/hybrid-identity-recovery`. In Veeam's case both
URLs are in the sitemap, so the same page would be counted twice without canonical dedupe.

## Proposed rule changes

### All sites

| Change | Why |
| --- | --- |
| Discover from sitemaps only; drop RSS, listing pages and `/v2/map` from discovery | Each site's sitemaps list every page and post with `lastmod` |
| Pre-filter blog posts by sitemap `lastmod` at or after the window start, then confirm the publish date after scraping | A post cannot be published after it was last modified, so this never drops a valid post and skips 84% to 92% of each blog |
| Scrape with `"fastMode": true` and `"headers": {"Accept-Language": "en-US,en;q=0.9"}` | Real status codes and redirects; the only engine Cohesity and Rubrik accept; the header asks for English |
| Detect a block by content as well as status (title "Access Denied", `errors.edgesuite.net`, body under 2 KB) and count it toward the circuit breaker | Status alone misses it with the browser engine |
| Dedupe on the page's canonical URL after scraping | Two confirmed cases of two URLs for one page |
| Keep the original URL for fetching; use the lowercased `url_norm` only as the dedupe key | Rubrik has 43 URLs with capitals (`/customers/Kern-Medical-Center`) |
| Remove `maxAge` and `location.languages` from the scrape options | One is rejected and unnecessary (no cache), the other makes the scrape fail and is replaced by the header |
| Use a robots matcher that handles `*` and `$` | Veeam's rules rely on them |

### Veeam (`config/sites/veeam.yaml`)

| Rule | Proposal |
| --- | --- |
| Sitemaps | `/sitemap.xml` and `/blog/post-sitemap1.xml`, `2`, `3` (read the list from `/blog/sitemap_index.xml` so a fourth file is picked up). Skip the 13 per-language sitemaps and `/blog/author-sitemap.xml`. |
| Language prefixes | Site: `de jp cn es-lat br tr cz pl nl es ru it fr pt`. Blog: `/blog/{de,fr,it,es,pt,cn,jp,nl,cz,pl,tr}/`. For blog URLs, also drop any entry whose sitemap hreflang set lacks `en`. |
| Blog post pattern | `^/blog/[^/]+\.html$` (1,332 posts) |
| Post date | `article:published_time`; `date_source = meta` |
| Add to exclusions | `/kb\d+` is confirmed and large (1,376 URLs). Add `/veeam-data-cloud/change-log/` (170 release-note pages), `/sys\d+`, `/support/`, `/products/*/login.html`, and every `robots.txt` pattern (`-form`, `download.html`, `signin`). |
| Page types | `press` = `/company/press-release/` (746); `customer` = `/resources/customer-stories/` (302); `resource` = `/resources/wp-*` (243) and `/resources/videos/` (198); `educational` = `/glossary/` (63), `/veeam-intelligence-prompts/` (7); `competitive` = `/comparison/` (5) **and `/compare/` (6)**, which the plan does not mention; `campaign` = `/engage/`, `/campaigns/` and trial pages. |
| URL forms | Half the site's URLs end in `.html` and half have no extension. Do not assume either. |
| Language check | With the plain engine, Veeam's product pages arrive as `<html>` with no `lang` attribute (a script adds it). Read `<meta name="lang">` (`en-us`) or `og:locale` there; blog posts do have `<html lang="en">`. |
| Event pages | For the same page type as Rubrik's events: Veeam's event and webinar pages are spread over `/resources/videos/` and single pages; Phase 1 classifies what the sitemap shows. |

### Cohesity (`config/sites/cohesity.yaml`)

| Rule | Proposal |
| --- | --- |
| Sitemaps | `/sitemap.us.xml` only. Replace "no XML sitemap, use Firecrawl map + RSS". |
| Engine | `fastMode: true` is required |
| Language prefixes | `/de-de/ /fr-fr/ /ja-jp/ /pt-br/ /ko-kr/ /es-es/`, unchanged. The US sitemap contains none of them. |
| Blog post pattern | `^/blogs/[^/]+/$` (943 posts). All Cohesity URLs end with a slash; `url_norm` strips it, the fetch keeps it. |
| Post date | Parse the visible date at the top of the post (`Month DD YYYY`); `date_source = visible`. For the newest 10 posts the RSS `pubDate` can confirm it. Never use `article:modified_time` as the publish date. |
| Add to exclusions | `/forms/` is confirmed and large (162 gated pages). Add `/errors/`, `/sitemap/`, `/marketplace/`, `/export-compliance/`, `/support/`, `/academy/`, `/community/`. |
| Page types | `press` = `/newsroom/` (419); `customer` = `/customers/` (125); `educational` = `/glossary/` (121) **and `/deep-dives/` (57)**, not in the plan; `resource` = `/resources/` (147: solution briefs, tip sheets, data sheets); `campaign` = `/dm/` (35); `competitive` = `/cohesity-vs-commvault/`, `/cohesity-vs-rubrik/`, `/cohesity-vs-veeam/`; `product` = `/platform/`, `/solutions/`. |
| Event pages | `/events/` (6 pages) moves from the proposed exclusions to an `event` page type, to match the Rubrik decision. The 76 webinar pages under `/forms/webinar/` are gated forms and stay excluded unless you say otherwise. |
| To decide | `/platform/redlab/` (30 pages) and `/podcast/` (3). NetBackup and Alta pages are under `/platform/netbackup/` and `/platform/alta/` (9 pages). |

### Rubrik (`config/sites/rubrik.yaml`)

| Rule | Proposal |
| --- | --- |
| Sitemaps | `/sitemap.xml` plus `/sitemap-eds.xml`, deduped. Skip the 7 per-language sitemaps and the two on other hosts. |
| Engine | `fastMode: true` is required |
| Language prefixes | Explicit list `/de/ /fr/ /ja/ /it/ /nl/ /id/ /tr_tr/`. **Remove the "any two-letter prefix" rule** (it would exclude `/lp/`). Drop the `/en/` normalization unless one turns up. |
| Blog post pattern | `^/blog/(technology\|company\|products-solutions\|architecture\|customers\|ai)/(\d{2}\|\d{4})/(\d{1,2}/)?[^/]+$` (matches all 1,064 posts and none of the index or author pages; the `\|` is table escaping for `|`) |
| Post date | Visible date in the post header (`Mon D, YYYY`); `date_source = visible`. Discovery pre-filter: year and month from the path when both are there, otherwise sitemap `lastmod`. |
| Add to exclusions | `/blog/author/` is confirmed (42 URLs, three levels deep: `/blog/author/a/name`). Add the category indexes (`/blog/{category}` and `/blog/{category}/{YY}`), `/test-tab/`, `/nav`, `/footer`, `/search-results`, `/customer-carousel`, `/assessment/`, `/advisories/`, `/warranty/`, `/suppliers`. |
| Page types | `press` = `/company/newsroom/` (309); `customer` = `/customers/` (85); `educational` = `/insights/` (191); `campaign` = `/lp/` (172), `/collections/` (54), `/explore/` (20); `resource` = `/resources/white-papers/` (138) and the smaller `/resources/` folders; `research` = `/zero-labs/` (29, on the main host, not only `zerolabs.rubrik.com`); `podcast` = `/podcasts/` (61); **`event` = `/resources/webinars/` (271) and `/company/events/` (39), included by decision: how a vendor advertises its events is part of its messaging**; `product` = `/products/`, `/solutions/`, `/industries/`. |
| Cleaning | Pages from `/sitemap-eds.xml` need an extra step that drops single-token layout lines, and they have no `<html lang>`, so their language check relies on text detection alone. |

## Follow-up after review

### Decisions taken

| Question | Decision | Status |
| --- | --- | --- |
| Engine for Phase 1 | Plain HTTP (`fastMode`) for all three sites, if it works for Veeam | **It works.** Details below. |
| Rubrik `/resources/webinars/` and `/company/events/` | Include them | Added as page type `event` in the Rubrik rules; Cohesity's `/events/` treated the same way |
| Pin the Firecrawl image | To discuss | See "Pinning the image" |

### Veeam through the plain engine

The five Veeam pages were scraped again with the plain engine and are now the main fixtures; the
browser versions are kept as `page-*.browser.json`.

| Page | Words, plain | Words, browser | Note |
| --- | --- | --- | --- |
| `/products/veeam-data-platform` | 2,480 | 2,590 | About 4% less text; `<html>` has no `lang` |
| `/products/saas/backup-microsoft-office-365.html` | 3,873 | 3,977 | The plain engine shows this URL **redirects** to `/environments/productivity/microsoft-office-365-backup`; the browser engine hid that |
| Three blog posts | 2,632 / 1,437 / 1,345 | 2,636 / 1,441 / 1,349 | Same text; `publishedTime` present |

`/sitemap.xml` also comes back as clean XML (4,255 URLs) with `contentType: application/xml`.

### `maxAge` and `location.languages` on this deployment

I read the code inside the running API container to see why both fail.

**`maxAge` cannot be switched on, and is not needed.** In this build the request schema only accepts
`maxAge` when a cache component adds it, and the open-source image ships none: the engines it
registers are `wikipedia`, `playwright`, `fetch`, `pdf` and `document`. No setting enables it. The
consequence is the behavior the plan wanted from `maxAge: 0`: **every scrape is fresh**. Two scrapes
of a page that returns a random ID gave two different IDs, with both engines. Plan step "set maxAge
to 0 on refresh" can simply be dropped.

**`location` cannot be switched on, but a header replaces it.** No engine in this build declares
support for `location`, so Firecrawl finds no engine and fails. What the plan wanted from
`location.languages: [en-US]` is an English response, and the `headers` option does that:

| Engine | Default `Accept-Language` | With `"headers": {"Accept-Language": "en-US,en;q=0.9"}` |
| --- | --- | --- |
| Plain HTTP | `*` (any language) | The header reaches the site |
| Browser | `en-US,en;q=0.9` already | Custom headers are ignored (the Browserless adapter does not pass them on) |

Cohesity and Rubrik still accept the plain engine with this header. The probe now sends it on every
request (`PLAIN_ENGINE` in `scripts/phase0_probe.py`). The country part of `location` (which country
the request comes from) has no equivalent here; requests leave from your own connection.

### Pinning the image

Checked after your fix: all five Firecrawl deployments (API, both workers, both NuQ workers) now
reference the image **by digest** (`ghcr.io/firecrawl/firecrawl@sha256:16fe513d…`, build `97f726cb`),
and every running pod is on that digest. So the image is already pinned, to the same build Phase 0
was validated against. What remains to discuss:

- Neither missing feature is something another tag would fix. They are absent from the open-source
  build by design, so there is no reason to move off this digest for them.
- Two deployments keep `imagePullPolicy: Always`; with a digest reference that is harmless.
- `playwright-service`, `nuq-postgres` and the adapter's `node:20-alpine` are still on moving tags.
  Only `nuq-postgres` matters to us (the scrape queue); the Playwright service is scaled to zero.
- Suggested upgrade routine: change the digest on purpose, then run
  `scripts/phase0_probe.py --refresh` and `uv run pytest` before the next collection run.

## Not verified

- Any site at volume (only 15 to 25 requests each so far).
- Veeam's sitemaps other than `/sitemap.xml` through the plain engine.
- The per-language sitemaps (not fetched) and whether Veeam's blog has `/cz/`, `/pl/` or `/tr/` posts.
- `/v2/map`, `/v2/crawl` and `/v2/batch/scrape` against the vendor sites.
- Rubrik's `/en/` prefix: not seen, not tested.

## Reproduce

```bash
FIRECRAWL_URL=http://firecrawl.k3s.home.lan uv run python scripts/phase0_probe.py            # reuses saved responses
FIRECRAWL_URL=http://firecrawl.k3s.home.lan uv run python scripts/phase0_probe.py --refresh  # fetches everything again
uv run pytest                                                                                # 7 offline tests
```

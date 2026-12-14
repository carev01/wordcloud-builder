# Project plan: competitive messaging word clouds (Veeam, Cohesity, Rubrik)

Dec 14, 2026 · @Everton Cardoso

## Goal

The project builds one word cloud per vendor (Veeam, Cohesity, Rubrik) from the English marketing text on their websites and their blog posts from the last 6 months, to show which terms each one uses to sell.

The deliverable is a local application that:

- discovers, filters and scrapes pages with the self-hosted Firecrawl, storing everything in a database;
- survives failures and rate limits and resumes where it stopped;
- refreshes only what changed on a new run;
- offers a simple web UI to control runs, view the word clouds (exportable as PNG, SVG and PDF) and see a summary table per vendor.

Collection and analysis are decoupled: scraped text lives in the database, so term counts can be recomputed with different filters without scraping again.

## Scope and per-site rules

In scope: public English marketing pages (product, solution, platform, company, customers, resources) as they stand today, plus blog posts published in the last 6 months. On the first run the window is 2026-06-14 to 2026-12-14; later runs compute it from the run date.

Three rules apply to every site: nothing on another domain or subdomain (docs, support, community, portals) is scraped; no URL with a language prefix is scraped; a page that redirects to a login or a form is marked excluded with its reason. Listing pages (pagination, tags, authors) are only used to discover URLs and never counted.

| Item | Veeam | Cohesity | Rubrik |
| --- | --- | --- | --- |
| URL sources | Per-language sitemap at /{lang}/sitemap.xml, with lastmod; the English root sitemap is still to confirm | No XML sitemap found, only the HTML page /sitemap/; use Firecrawl map + the blog RSS | /sitemap.xml (urlset with lastmod) and per-language sitemaps such as /fr.sitemap.xml |
| English blog | /blog/{slug}.html; listing /blog/page/N (138 pages) | /blogs/{slug}/; RSS at /feed/?rss | /blog/{company,technology,ai}/{YY}/{M}/{slug} |
| Post date | article:published\_time meta tag | RSS pubDate; the page only has a visible date and article:modified\_time | Year and month in the URL path plus the visible date; no publish meta tag |
| Languages to exclude | Prefixes /de/ /es/ /fr/ /it/ /nl/ /tr/ /ru/ /jp/ /cn/ /pt/ /br/ and blog under /blog/{de,fr,it,es,pt,cn,jp,cz,pl,tr}/ | /xx-yy/ prefixes: /de-de/ /fr-fr/ /ja-jp/ /pt-br/ /ko-kr/ /es-es/ | /fr/ /it/ and other two-letter prefixes; /en/ duplicates the root and is normalized to the root URL |
| Docs, KB and community | helpcenter.veeam.com, /kb\\d+, /knowledge-base.html, forums and community | my.cohesity.com (docs), support., community., usergroup., developers., /support/, /academy/, /community/ | docs.rubrik.com, developer.rubrik.com, support.rubrik.com, /community/ (CXO blogs), cxo.rubrik.com |
| Behind login | my.veeam.com, propartner.veeam.com, cloud.veeam.com, /message.html | my.cohesity.com (MyCohesity, Helios, partners), alta.us.veritas.com | support.rubrik.com, partner.rubrik.com |
| Other exclusions | /legal/, /blog/author/, /blog/page/, ?tags\[\]= filters | /legal/, /agreements/, /careers/, /forms/, /buy/, /search/, /blogs/tags/, /blog-tags/, /trust/ | /legal/, /trust/, /blog/author/, /blog/tag/, /company/careers/, /request-a-demo, /contact-sales |
| To decide (see Decisions) | /glossary/, /comparison/, /veeam-intelligence-prompts/, newsroom | /glossary/, /newsroom/, NetBackup pages (Veritas brand) | /insights/, /podcasts/, /lp/, newsroom, zerolabs.rubrik.com |

Because the language filter can't rely on the path alone, every scraped page also gets three checks: the HTML lang attribute, a canonical pointing to its own English URL, and language detection on the cleaned text (drop it unless it is English with high confidence). None of the three sites publishes hreflang in the sitemaps and posts I read, so it can't be relied on.

**What I checked on 2026-12-14, reading the pages themselves:** Veeam's /br/ sitemap (/pt/ URLs, with lastmod), Veeam's blog index and one post; Cohesity's blog index, one post, the RSS feed and the /sitemap/ page; Rubrik's /sitemap.xml and /fr.sitemap.xml, blog index and one post.

**Still to confirm in Phase 0:**

- The robots.txt of all three sites; I couldn't read it from here, and the project must honor it.
- Whether Veeam has an English /sitemap.xml at the root and whether it includes the blog.
- Where Rubrik lists its blog posts: the part of /sitemap.xml I read had no /blog/ URL.
- Whether Cohesity's RSS covers 6 months or paginates (for example ?paged=2); the items I read ran from 2026-11-18 to 2026-12-08.
- Whether Rubrik's blog listing needs JavaScript to show every post.
- The full list of language prefixes on each site.

## Self-hosted Firecrawl: what to use

The plan uses Firecrawl as a page fetcher and keeps the queue, resume and filtering in our own code, so every URL has its own state in the database and nothing depends on a Firecrawl job that can expire.

| Endpoint (API v2) | Use in this project | Parameters that matter |
| --- | --- | --- |
| POST /v2/map | URL discovery where there is no useful sitemap (Cohesity) and a cross-check on the others | sitemap (skip, include, only), includeSubdomains (default true: turn off), ignoreQueryParameters, limit (up to 100,000), search; the sitemap cache lasts up to 7 days, ignoreCache forces a re-read |
| POST /v2/scrape | Scraping each URL from our queue | formats \[markdown, rawHtml\], onlyMainContent, includeTags, excludeTags, maxAge (2-day cache by default), waitFor, timeout, location.languages \[en-US\] |
| POST /v2/batch/scrape | Optional, to speed up batches; returns invalidURLs | urls, maxConcurrency, ignoreInvalidURLs, same options as scrape |
| POST /v2/crawl | Not the main engine; only to explore a site in Phase 0 | includePaths and excludePaths (regex on the path), sitemap, maxDiscoveryDepth, allowSubdomains, limit, delay, maxConcurrency |

Self-hosted limitations that affect the project:

- No Fire-engine: no advanced anti-bot, no screenshots and no actions (click, scroll). The residential IP helps, but a block becomes a URL failure handled by the queue.
- Playwright ships in the default stack, so pages that render content with JavaScript work; waitFor handles slow listings.
- Authentication is off by default (USE\_DB\_AUTHENTICATION=false): keep the API on the local network only.
- The docker-compose file creates no volumes for PostgreSQL, Redis and RabbitMQ: add volumes, or accept losing Firecrawl's internal queue on restart (our database holds the real state).
- The "enhanced" proxy and browser profiles are cloud features; use basic mode only.

Format decision: request rawHtml as well as markdown. Raw HTML lets us read meta tags (article:published\_time, canonical, lang) and redo the cleaning without scraping again. The exact metadata fields the installed version returns are to be checked in Phase 0. The self-host guide I read pins version v2.11.162.

## Architecture and stack

*Diagram: State lives in our database; Firecrawl only fetches pages (architecture · 7 components)*

The queue writes every step to the database and the analysis only reads the database, so a Firecrawl or process crash never loses finished work, and changing the analysis never requires scraping again.

| Piece | Suggested choice | Why |
| --- | --- | --- |
| Language | Python 3.12 with uv | Mature NLP and word cloud libraries |
| Database | SQLite in WAL mode, SQLAlchemy 2 and Alembic | No server; moves to PostgreSQL by changing the URL |
| Queue | fetch\_jobs table and asyncio workers in the same process | No Redis or Celery; resume comes from the database itself |
| HTTP and retries | httpx with timeouts; custom backoff | Fine control over Retry-After and the circuit breaker |
| Sitemaps and RSS | lxml and feedparser | Read nested sitemaps and Cohesity's RSS |
| Extraction | trafilatura and selectolax | Second opinion on the main text and meta tag parsing |
| Language detection | lingua or fastText lid.176 | Reliable on short texts |
| NLP | spaCy en\_core\_web\_sm and scikit-learn | Lemmatization, parts of speech, person names, n-grams |
| Images and PDF | wordcloud, matplotlib and WeasyPrint | PNG and SVG on the server, a PDF with all three word clouds |
| Web | FastAPI, Jinja2, HTMX and Server-Sent Events | Live progress without a separate front end |
| Tests | pytest with HTML fixtures from each site | Rules and cleaning tested without network access |

## Data model

SQLite in WAL mode is enough for a few thousand pages and runs without a server; with SQLAlchemy and Alembic, moving to PostgreSQL later only means changing the connection URL.

| Table | Purpose | Main fields |
| --- | --- | --- |
| vendors | The three vendors and their rules | id, name, base\_url, rules\_file, enabled |
| runs | Each run, with parameters and date window | id, kind (discover, scrape, analyze, full), status, started\_at, finished\_at, window\_start, window\_end, params\_json |
| urls | Single URL inventory, with the include or exclude decision | id, vendor\_id, url, url\_norm (unique), canonical\_url, source (sitemap, map, rss, listing), page\_type, lang\_guess, decision (include, exclude), exclude\_reason, manual\_override, sitemap\_lastmod, published\_at, date\_source, first\_seen\_run, last\_seen\_run |
| fetch\_jobs | State of each scrape: this is the queue | id, url\_id, run\_id, state, attempts, next\_attempt\_at, lease\_until, last\_error, http\_status, updated\_at |
| documents | Scraped content, one version per change | id, url\_id, fetched\_at, content\_hash, title, raw\_html (compressed), markdown, clean\_text, word\_count, lang\_detected, lang\_confidence, meta\_json, is\_current |
| term\_counts | Analysis output, per slice | analysis\_id, vendor\_id, page\_type, term, n (1 to 3), tf, df, tf\_per\_10k |
| analyses | A saved analysis configuration | id, run\_id, config\_hash, config\_json (stopwords, n-grams, filters), created\_at |
| stopwords and synonyms | Lists editable from the UI | term, scope (global, vendor, category), reason; variant → canonical |

Three details that save headaches: url\_norm is the URL lowercased, with no trailing slash, fragment or tracking parameters (utm\_\*), and it is the dedup key; documents only gets a new row when content\_hash changes; term\_counts can always be rebuilt from documents, so it can be dropped without loss.

## Pipeline

The pipeline has eight steps in sequence; the first four collect and the last four analyze, and each can run on its own from the UI or the CLI.

1. **Discovery.** Read robots.txt, sitemaps (with lastmod), RSS (Cohesity) and blog listing pages; add /v2/map results. Store each URL in urls with its source.
   - For the blog, extract the date at discovery time when possible (RSS pubDate, Rubrik's /YY/M/ path) so posts outside the window are never scraped.
2. **Filtering.** Apply each site's YAML rules in this order: allowed domain, language prefix, excluded paths (docs, KB, login, legal, listings), page\_type by path pattern, 6-month window for blog posts. Every exclusion stores exclude\_reason so it can be audited in the UI.
3. **Scraping.** The queue takes URLs with decision = include and calls /v2/scrape with formats \[markdown, rawHtml\], onlyMainContent true and excludeTags for nav, header, footer, aside, forms and "related posts" blocks.
4. **Post-scrape validation.** Drop the page if it redirected to a login or form, if lang or canonical point to another language, if the cleaned text has fewer than 80 words, or if the post date (now read from meta tags or the text) falls outside the window.
5. **Boilerplate removal.** Start from the markdown and run the rawHtml through trafilatura as a second opinion; remove lines that repeat on more than 30% of a site's pages (menus, CTAs, footers that slipped through), bare links, code and spec tables.
6. **Normalization.** Lowercase while keeping acronyms (AI, SaaS, M365), unify hyphens and quotes, lemmatize with spaCy (en\_core\_web\_sm), and apply a synonym map (artificial intelligence → AI, Microsoft 365 ↔ M365, cyber-resilience → cyber resilience).
7. **Stopwords and filters, in layers the UI can toggle:**
   - standard English (spaCy);
   - web boilerplate: learn more, read more, contact, download, register, webinar, click, cookie;
   - generic marketing: solution, platform, customer, organization, help, new, best;
   - brands and products: the vendor's own name and product names, with an option to show them;
   - person names (spaCy PERSON entities), dates, numbers and URLs.
   - Keep only nouns, proper nouns and adjectives.
8. **N-grams and counting.** Unigrams, bigrams and trigrams, keeping bigrams and trigrams only if they appear on at least 3 pages; when a strong bigram contains a unigram, discount the unigram so it isn't counted twice. Store per vendor and per page\_type: tf, df (number of pages) and tf per 10,000 words.
   - The word cloud's default weight is tf capped per page (at most 5 occurrences count per page), so one long page can't dominate.
   - A second view shows each vendor's distinctive terms against the other two (log-odds or cross-vendor TF-IDF): this is the most useful one for competitive intelligence.

## Resilience and resume

Resume works because every URL's state is written to the database before and after each call; killing the process mid-run only leaves jobs with an expired lease, which go back to the queue.

| State | Meaning | Moves to |
| --- | --- | --- |
| pending | Waiting its turn | in\_progress |
| in\_progress | Claimed by a worker, with a 5-minute lease | done, retry\_wait, failed, excluded |
| retry\_wait | Transient failure, waiting until next\_attempt\_at | in\_progress |
| done | Document stored | (end; back to pending only on a refresh) |
| excluded | Dropped at validation, with a reason | (end) |
| failed | Out of attempts or permanent error (404, 410) | pending, if resubmitted from the UI |

Rules:

- **Retry with exponential backoff and jitter:** 30 s, 2 min, 8 min, 30 min, 2 h; at most 5 attempts. Timeouts, 5xx and network errors are transient; 404 and 410 are permanent.
- **Rate limits:** a 429 honors the Retry-After header when present. Per-domain limit set in the YAML (suggested start: 1 request every 2 s, 2 in parallel), enforced before calling Firecrawl.
- **Per-domain circuit breaker:** 5 consecutive 403 or 429 responses pause that site for 15 minutes and log the event on the run; the other sites keep going.
- **Resume:** starting the same run again only picks up pending jobs, retry\_wait jobs that are due and in\_progress jobs with an expired lease. Nothing is scraped twice, because storing the document and moving to done happen in the same transaction.
- **Pause and cancel:** the run has a flag the workers check between URLs.
- **Firecrawl down:** a health check before each batch; if it fails, the run pauses itself instead of burning attempts.

## Incremental refresh

A new run only scrapes what is new or changed; everything else comes from the database.

1. Discovery always runs: it is cheap, finds new URLs and flags the ones that disappeared (an old last\_seen\_run becomes "removed from site", with history kept).
2. An already scraped URL goes back to the queue only if: its sitemap\_lastmod is newer than fetched\_at; or the document is older than N days (default 30, configurable per page\_type); or the user asks to force it in the UI.
3. When the intent is to refresh, Firecrawl's maxAge is set to 0 so the 2-day cache isn't returned.
4. If the content\_hash of the cleaned text hasn't changed, only fetched\_at is updated; no new version is created.
5. The 6-month window is recomputed on every run: posts that fall out of it stay in the database but are left out of that run's analysis.
6. Analysis runs separately and is fast (it only reads documents), so changing stopwords or n-grams never requires scraping.

This also enables comparisons over time: each analysis is saved with its window, and the UI can show how a vendor's terms changed between two runs.

## Web UI

A FastAPI app with Jinja templates and HTMX covers everything without a separate front end; it has four screens.

| Screen | What it shows | Actions |
| --- | --- | --- |
| Runs | Runs with status, progress per vendor (pending, done, failed, excluded) and events such as an open circuit breaker | Start discovery, scrape, analysis or all, per vendor or for all three; pause, resume, cancel; resubmit failures |
| URLs | Inventory filterable by vendor, page\_type, decision, exclusion reason, date and state | Open a page's cleaned text; force include or exclude (manual\_override); force a new scrape |
| Word clouds | One word cloud per vendor, side by side, with the same color scale | Filter by page\_type (site, blog, both), unigram, bigram or mixed, top N terms; toggle stopword layers; add a stopword or synonym by clicking a term; export PNG, SVG and PDF |
| Summary | Table per vendor: pages per type, posts in the window, total words, top 20 terms with tf per 10,000 words and df, top 10 distinctive terms | Export CSV and XLSX; clicking a term lists the pages where it appears |

For the images, the wordcloud library (Python) renders PNG and SVG on the server from the same frequencies stored in the database; the PDF is built with WeasyPrint or matplotlib and holds the three word clouds, the summary table, the date window and the stopword settings used, so the PDF explains itself when shared.

## Repository layout and phases

```
competitive-wordcloud/
  CLAUDE.md               # project rules for Claude Code
  README.md
  pyproject.toml          # uv or poetry
  .env.example            # FIRECRAWL_URL, DATABASE_URL, limits
  docker-compose.yml      # the app; Firecrawl stays in the homelab
  config/
    sites/veeam.yaml      # domains, sitemaps, include/exclude regex, page_type, limits
    sites/cohesity.yaml
    sites/rubrik.yaml
    stopwords/            # english.txt, web.txt, marketing.txt, brands.txt
    synonyms.yaml
  cwc/
    db.py  models.py  migrations/
    discovery/            # sitemap.py, rss.py, listing.py, firecrawl_map.py
    rules.py              # filters and page_type classification
    firecrawl_client.py   # scrape and map, with timeouts
    queue.py              # states, lease, backoff, circuit breaker
    extract.py            # validation, boilerplate, trafilatura
    nlp.py                # normalization, spaCy, stopwords, n-grams
    analysis.py           # counts and distinctive terms
    render.py             # PNG, SVG, PDF
    cli.py                # typer: discover, scrape, analyze, run, status
  web/
    main.py  routes/  templates/  static/
  tests/
    fixtures/             # sample HTML from each site
  data/                   # SQLite database and exports (gitignored)
```

| Phase | Deliverable | Acceptance criteria |
| --- | --- | --- |
| 0. Probe | Script that reads robots.txt and sitemaps, scrapes 5 pages per site and saves the results as fixtures | A report answering the open points in the scope section and confirming Firecrawl's metadata fields |
| 1. Database and discovery | Data model, YAML for the 3 sites, discovery and filtering | Inventory per site with included and excluded totals by reason; in a sample of 30 URLs per site, none is docs, KB, login or another language |
| 2. Resilient scraping | Queue, retries, circuit breaker, pause and resume | Kill the process mid-run and resume: it finishes with no duplicates and no lost URLs; a simulated 429 waits for Retry-After |
| 3. Cleaning and analysis | Boilerplate, normalization, stopwords, n-grams, counts | No menu or footer term in any site's top 50; fixture tests pass |
| 4. UI | The four screens and the exports | Start and pause a run from the UI; export PNG and PDF of the three word clouds; export the summary table as CSV |
| 5. Refresh | Incremental re-run | A second run on the same day scrapes fewer than 5% of URLs; changing stopwords recomputes without scraping |

## Risks and open decisions

**Decisions for you.** My suggestion for each is in parentheses; each one becomes its own page\_type, so it can be changed later with a filter, without scraping again.

- [ ] Do press releases and newsroom pages count? (store them, but leave them out of the default word cloud: they cover financial results and partnerships, not product messaging)
- [ ] Do glossary and educational content (Veeam /glossary/, Cohesity /glossary/, Rubrik /insights/) count? (store as "educational" and show behind a separate filter: it is SEO, not positioning)
- [ ] Do competitor comparison pages (Veeam /comparison/, Cohesity "vs. Rubrik" and "vs. Commvault") count? (yes, as "competitive", because they show how each vendor positions against the others)
- [ ] Campaign landing pages (Rubrik /lp/) and podcasts? (landing pages yes; podcasts no, unless they have transcripts)
- [ ] Rubrik Zero Labs and the CXO community blogs? (out: they are research and community, not product marketing)
- [ ] NetBackup content on Cohesity's site (a brand inherited from Veritas)? (in, with NetBackup on the brand list)
- [ ] Do brand and product names show in the word cloud? (hidden by default, with a toggle to show them)
- [ ] Is the word cloud weighted by raw count or by per-page capped count? (per-page capped)

**Risks.**

- **Bot blocking:** without Fire-engine, a WAF may answer 403. The circuit breaker and the slow pace reduce the risk; if a site blocks, slow down further or scrape that site at another time.
- **Imprecise dates:** Rubrik only gives the month in the path and Cohesity has no publish meta tag on the page; posts in the window's boundary month need the visible date. Storing date\_source on every post keeps this auditable.
- **Site changes:** a redesign changes paths and breaks rules. The fixtures and the exclusion counts by reason surface the problem on the next run (for example, a jump in excluded pages).
- **Volume bias:** Veeam has 138 blog listing pages and publishes more than the others; compare by tf per 10,000 words and by df, not by absolute counts.
- **Terms of use and robots.txt:** honor robots.txt, keep the pace slow and keep the collection for internal analysis.

## Starter prompt for Claude Code

Paste this prompt in an empty folder, with this doc exported as Markdown and saved as PLAN.md.

```
Read PLAN.md in full. We are going to build the project it describes, phase by phase.

Start with Phase 0 and stop when it is done:
1. Create CLAUDE.md with the project rules (Python 3.12, uv, SQLAlchemy, FastAPI, pytest) and the folder structure from the plan.
2. Write a probe script that uses the self-hosted Firecrawl at FIRECRAWL_URL (no API key) to read the robots.txt and sitemaps of veeam.com, cohesity.com and rubrik.com, and to scrape 5 pages per site (2 product pages, 3 blog posts) with formats markdown and rawHtml, saving the responses to tests/fixtures/.
3. In a report (docs/phase0.md), answer every item under 'Still to confirm in Phase 0' and list the metadata fields Firecrawl returned.
4. Propose changes to each site's rules based on what you found.

Honor robots.txt and send at most 1 request every 2 seconds per domain. Do not start Phase 1 until I have reviewed the report.
```

## Sources

Pages read on 2026-12-14 to build this plan:

- Veeam: [/br/ sitemap](https://www.veeam.com/br/sitemap.xml), [blog](https://www.veeam.com/blog/), [sample post](https://www.veeam.com/blog/microsoft-365-data-readiness.html)
- Cohesity: [blog](https://cohesity.com/blog), [HTML sitemap](https://www.cohesity.com/sitemap/), [RSS](https://www.cohesity.com/feed/?rss), [sample post](https://www.cohesity.com/blogs/introducing-cohesity-photon/)
- Rubrik: [sitemap](https://www.rubrik.com/sitemap.xml), [French sitemap](https://www.rubrik.com/fr.sitemap.xml), [blog](https://www.rubrik.com/blog), [sample post](https://www.rubrik.com/blog/technology/26/11/when-microsoft-365-is-disrupted-what-keeps-your-business-running)
- Firecrawl: [self-host guide](https://docs.firecrawl.dev/contributing/self-host.md), [crawl v2](https://docs.firecrawl.dev/api-reference/v2-endpoint/crawl-post), [map v2](https://docs.firecrawl.dev/api-reference/endpoint/map.md), [batch scrape v2](https://docs.firecrawl.dev/api-reference/endpoint/batch-scrape.md)

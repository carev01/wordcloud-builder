# Competitive word clouds (Veeam, Cohesity, Rubrik, Commvault)

Builds one word cloud per vendor from English marketing pages and blog posts of the last 6 months.
`PLAN.md` is the spec; its five phases are done and reported in `docs/phase0.md` to `docs/phase5.md`.
Commvault was added afterwards (`docs/commvault.md`).
Requested follow-up work, with the owner's answers, is in `docs/BACKLOG.md`.
Current state, open items and lessons learned are in the last three sections of this file.

## Stack

- Python 3.12, managed with **uv** (`uv sync`, `uv add <pkg>`, `uv run <cmd>`). Never call `pip` or a bare `python`.
- Database: SQLite in WAL mode through **SQLAlchemy 2** (typed `Mapped[...]` models) with Alembic migrations.
  Nothing SQLite-specific in queries: the database must move to PostgreSQL by changing `DATABASE_URL`.
- Web: **FastAPI**, Jinja2 templates, HTMX and Server-Sent Events. No separate front end build.
- HTTP: httpx with explicit timeouts. Tests: **pytest**.

## Commands

```bash
uv sync                                   # install
uv run pytest                             # tests (no network: they read tests/fixtures/); about 2 minutes
uv run cwc discover [-v veeam]             # robots.txt + sitemaps into the URL inventory (needs FIRECRAWL_URL)
uv run cwc inventory | uv run cwc sample   # read the inventory, no network
uv run cwc scrape [--limit N]              # scrape included URLs; resumes an unfinished run
uv run cwc status | pause | resume | cancel | retry-failed
uv run cwc web | uv run cwc worker | uv run cwc enqueue full   # UI, run executor, request a run
uv run cwc analyze                         # clean + tokenize changed documents, count terms (about 15 min the first time)
uv run cwc terms [--types blog] [--view phrases] [--show brands] [--distinctive]
TEST_DATABASE_URL=postgresql+psycopg://... uv run pytest   # database tests on PostgreSQL (wipes that database)
uv run alembic revision --autogenerate -m "..."   # after changing cwc/models.py; a test checks they agree
FIRECRAWL_URL=... uv run python scripts/phase0_probe.py [robots|sitemaps|feeds|listings|pages] [--sites veeam]
```

## Layout

```
PLAN.md  CLAUDE.md  README.md  pyproject.toml  .env.example  docker-compose.yml
config/
  sites/{veeam,cohesity,rubrik,commvault}.yaml   # domains, sitemaps, include/exclude regex, page_type, limits
  stopwords/                           # english.txt, web.txt, marketing.txt, brands.txt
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
  worker.py             # request_run, execute_run, run_worker: the single executor of runs
  clean.py  pipeline.py # boilerplate removal; clean + tokenize stored documents
  views.py              # what the screens and exports show, from stored analyses
  cli.py                # typer: discover, scrape, analyze, terms, enqueue, worker, web, status ...
web/
  main.py  templates/  static/   # FastAPI app factory, Jinja2 templates, CSS and htmx
Dockerfile  alembic.ini  .github/workflows/ci.yml
deploy/helm/wordcloud-builder/   # chart: PostgreSQL, web, reader, worker, schedule CronJob
deploy/azure/           # Caddy reverse proxy image for Azure App Service (docs/azure-proxy.md)
scripts/                # one-off probes (phase0_probe.py)
docs/                   # phase reports, deploy.md, azure-proxy.md, commvault.md, BACKLOG.md
tests/
  fixtures/<site>/      # saved Firecrawl responses; sitemap responses are .json.gz
data/                   # SQLite database and exports (gitignored)
```

## Scraping rules (non-negotiable)

- Every page fetch goes through the self-hosted Firecrawl at `FIRECRAWL_URL`. No API key is sent.
- Read `robots.txt` before anything else on a site and never request a URL it disallows.
  If `robots.txt` cannot be read, request nothing else from that site.
- At most **1 request every 2 seconds per domain**, enforced in our code before calling Firecrawl.
  A longer `Crawl-delay` in robots.txt wins (Commvault: 5 seconds, one request at a time); discovery
  refuses to run when a site asks for a slower pace than its YAML sets.
- An "Access Denied" page is a refusal, not content: record it, stop requesting that site, and report it.
  Do not add stealth, user-agent spoofing or proxies to get past a block without the owner's decision.
- Only the four `www` hosts are in scope. No other subdomain, no language-prefixed URL.
- Collected text is for internal analysis only.

## Firecrawl facts for this installation (confirmed in Phase 0, see docs/phase0.md)

- Two engines. The default browser engine is a custom adapter to Browserless; `"fastMode": true` uses
  plain HTTP with no JavaScript.
- Cohesity and Rubrik (Akamai) answer "Access Denied" to the browser engine and accept the plain one.
- With the browser engine, `metadata.statusCode` is **always 200**, `contentType` is always `text/html`,
  `metadata.url` never shows a redirect, and XML or plain text arrives wrapped in Chrome viewer markup.
  The plain engine reports the real status, final URL and content type.
- Whatever the engine, also detect a block from the content (title "Access Denied", tiny body).
- **Use the plain engine for all four sites**, always with
  `"headers": {"Accept-Language": "en-US,en;q=0.9"}` (its default is `*`).
- `/v2/scrape` rejects `maxAge` and `storeInCache` as unknown keys, and fails when `location` is sent.
  There is no cache in this build: every scrape is fresh.
- With the plain engine some pages have no `<html lang>` (Veeam product pages, Rubrik's newer
  template); fall back to `<meta name="lang">`, `og:locale` and text detection.
- Python's `urllib.robotparser` ignores `*` and `$`; use the `Robots` matcher from the probe or an
  RFC 9309 library.

## Deployment target: Kubernetes

The app is meant to run in the k3s homelab like the sibling projects (`../release-watcher/deploy/helm`
is the model): one image (`Dockerfile`, entrypoint `cwc`), PostgreSQL from the chart, CLI commands as
Jobs or CronJobs, a web Deployment later. Keep it that way:

- It is deployed: namespace `wordcloud-builder`, chart `deploy/helm/wordcloud-builder`, image
  `ghcr.io/carev01/wordcloud-builder` built by `.github/workflows/ci.yml` on push to `main`.
  Commands and behavior: `docs/deploy.md`. Deploying is a manual `helm upgrade`.
- The repository is public: never commit credentials, and never print `DATABASE_URL` unmasked
  (use `safe_url`).
- Workloads from one image: `cwc web` (UI, plus a reader-only copy for publishing), `cwc worker` (the only process that executes
  runs; exactly one replica), and a CronJob that calls `cwc enqueue full` (suspended by default in the
  chart, enabled in `values-homelab.yaml`: Mondays 06:00 UTC).
- Anything that starts work inserts a `queued` run (`cwc.worker.request_run`); never scrape from the
  web process or from a second process.
- Configuration comes from environment variables only (`DATABASE_URL`, `FIRECRAWL_URL`).
- Everything must work on PostgreSQL as well as SQLite; run the suite with `TEST_DATABASE_URL` after
  touching queries or models.
- Long work must survive a pod restart: write state to the database, handle `SIGTERM`, resume.
- The scraper is a single replica: per-domain pacing lives in the process.
- No files on local disk except the SQLite database in development.

## Code conventions

- State lives in our database; Firecrawl only fetches. Storing a document and marking its job `done`
  happen in one transaction.
- Site-specific behavior belongs in `config/sites/*.yaml`, not in Python branches on the vendor name.
- Every exclusion stores an `exclude_reason`. Every post date stores its `date_source`.
- A rule gap found in real data gets a case in `tests/test_rules.py` first, then the YAML change.
- Datetimes are timezone-aware UTC everywhere (`UTCDateTime` column type rejects naive values).
- Fetch `urls.url`, never `urls.url_norm` (the dedup key is lowercased; Rubrik paths are case-sensitive).
- Analysis never runs spaCy: `cwc/analysis.py` reads `doc_tokens`. Stopword layers are applied at
  count time; only synonyms and tokenization rules (bump `NLP_VERSION`) force a re-tokenization.
- Stopword, brand, person and synonym lists live in `config/stopwords/` and `config/synonyms.yaml`.
  A word that should not rank gets added there with a test in `tests/test_analysis.py` if it is a rule.
- Product names (`config/products.yaml`) are part of a vendor's tokenization: changing a vendor's list
  re-tokenizes only that vendor's pages on the next analysis. A new vendor's list is seeded, then
  refined from its collected text.
- Never `alembic downgrade` a database whose data matters: the Phase 3 downgrade drops `doc_tokens`.
- What a run fetches is decided in one place, `queue.enqueue` (new, changed, aged, retry, forced).
  Refresh ages per page type are in each site's YAML under `refresh:`.
- URLs are never deleted: a page that leaves the sitemaps gets `removed_at`, and is neither fetched nor counted.
- Column widths matter: SQLite ignores them, PostgreSQL does not. CI runs the database tests on PostgreSQL.
- Queue transitions go through `cwc/queue.py`; nothing else writes `fetch_jobs.state`.
- Time comes from an injected clock in the runner, so tests jump time instead of sleeping.
- Two audiences. Reader screens (Word clouds, Summary, Pages) are for executives: few controls, plain
  words, no operations. Admin mode (`/admin`, a cookie; `require_admin` on routes, `admin` in
  templates) adds Runs and tuning. It is a switch, not access control (see the next point).
- Access control is by network: the published copy (`reader.enabled`, `CWC_READER_ONLY=1`, Service
  `wordcloud-builder-reader`, reached through the Cloudflare tunnel) has no admin mode at all; the
  admin instance is only on the LAN ingress. A new operation must use `require_admin`, which answers
  404 on the published copy. See `docs/deploy.md`.
- Counting rules are synonyms and tokenization, product names, and stopword lists. The Summary's
  "Since the collection of..." note compares two collections only when both were counted under the same
  rules (`rules_fingerprint`, stored in `Analysis.config_json["rules"]`), so that a change of ours never
  reads as a vendor changing its message. After a rule change the note is hidden for one collection.
- Spelling variants go in `config/synonyms.yaml` ("cleanroom" counts as "clean room"). Product names keep
  their own spelling and stay out of the ordinary counts: the owner confirmed this for "Cleanroom Recovery".
- The term pane (`_term_drawer.html`) opens from a word, a table or the header search. Pairings
  (`analysis.pairings`) are phrases one word longer than the term: adjacent words only, and shares overlap.
- A reader never needs to know about layers, page-type lists or runs: use `SCOPES` presets and
  `CloudQuery.plain()` wording on reader screens.
- The UI is server-rendered: Jinja2 templates in `web/templates` (fragments start with `_`), HTMX for
  partial updates, one stylesheet `web/static/app.css` with colour tokens for light and dark. No build step.
- Cloud colours: one-hue ramp in `cwc/render.py`; vendor colours are identity dots only, always with the name.
- SQL that groups or orders by an expression must reuse one expression object (`views.PAGE_TYPE`):
  PostgreSQL rejects what SQLite lets through. Web and worker tests run on PostgreSQL in CI.
- Tests close their sessions: an open session blocks the next test's schema reset on PostgreSQL.
- Tests never touch the network. A new parsing rule gets a fixture-backed test first.
- Write code, comments and docs in English.

## Working with the owner

- Test first: watch the new test fail, then implement, then run the whole suite. For UI work, also look at
  a screenshot with real data, at desktop and phone width.
- Usual path of a change so far: commit to `main`, wait for CI to publish the image, `kubectl rollout
  restart` (the tag is `latest`; `helm upgrade` alone does not pull a new image), then check the live admin
  and reader copies.
- A change to synonyms, product names or tokenization shows only after `cwc enqueue analyze` in the worker.
  Re-tokenizing everything took 19 minutes on 2026-12-15; one vendor, 7 to 8 minutes.
- Ask before anything that starts recurring or outward-facing activity (the weekly schedule was enabled on
  the owner's explicit yes).
- The owner has no `az` CLI: give Azure steps for the web portal. The portal cannot turn off "Secure unique
  default hostname", so the long hostname stays (`docs/azure-proxy.md` still says otherwise).
- Cloudflare is on the free plan: rules live under Security, Security rules (`docs/deploy.md` says WAF).
- Keep account, tenant and resource identifiers, keys and tokens out of this public repository. Avoid
  printing full Deployment specs in the `cloudflare` namespace: the tunnel token is a plain argument there.

## Operating lessons

- `cwc status` reports the latest run that **scraped**, so it never shows an `analyze` run. To wait for one,
  read its row in the `runs` table (`select id, kind, status, finished_at from runs order by id desc`).
- To try local code on real data, port-forward `wordcloud-builder-postgres-0` to a free local port (55432 is
  taken on the workstation) and start `cwc web` with that `DATABASE_URL`. It is the live database: the web
  app migrates it at start and stores analyses in it. Stop the port-forward afterwards.
- `pkill -f <pattern>` also matches the shell running it and kills the command (exit 144), skipping whatever
  follows. Find the PID and `kill` it.
- Vendors are identified by `vendors.slug` in SQL.

## State on 2026-12-27 and open items

- Four vendors collected. The first scheduled run (13, 2026-12-21) finished in 50 minutes: 148 URLs queued.
- The "Since the collection of..." note was still absent after run 13, because the snapshot before it (run
  12) predates `rules_fingerprint`. Expected back after the next weekly run if no rule changes; check it.
- **Published copy:** `wordcloud-builder.area51.pp.ua` answers 403 to a direct request (Cloudflare rule).
  Embedding in SharePoint is abandoned: it blocks both this domain and `azurewebsites.net`.
- **Azure proxy (owner's side, unfinished):** the App Service was being set up in the portal. Entra ID sign-in
  needs an administrator the owner does not have. Until sign-in works, anyone with the Azure URL gets in once
  the proxy sends the key. Not confirmed: the app settings, and the switch of the Cloudflare rule from
  referrer to secret header. A shared password in Caddy was offered and declined for now ("No need right now").
- **Not done:** backup of the PostgreSQL volume; a usability check with the actual readers.
- Five pages still count "cleanroom" as one word; the cause was not investigated.

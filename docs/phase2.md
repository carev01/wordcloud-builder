# Phase 2 report: resilient scraping

Run on 2026-12-14.

## Outcome

Phase 2 is complete and both acceptance criteria are met, in tests and against the real sites.

| Criterion | Result |
| --- | --- |
| Kill the process mid-run and resume: no duplicates, no lost URLs | **Met.** Real run of 120 URLs killed with `SIGKILL` after 30 seconds, then resumed: 120 jobs for 120 distinct URLs, 114 documents for 114 distinct URLs, and only the 6 jobs caught mid-request needed a second attempt. Also covered by a test. |
| A simulated 429 waits for Retry-After | **Met in a test:** a 429 with `Retry-After: 120` is retried after 120 seconds, not after the 30-second backoff. One limit applies, see "Retry-After" below. |

Only 144 pages have been scraped so far (two trial runs). **The full collection of about 4,880 pages
has not been run**; see "Next step".

## What was built

| Piece | Where | What it does |
| --- | --- | --- |
| Queue | `cwc/queue.py` | `fetch_jobs` is the queue. States: `pending`, `in_progress` (5-minute lease), `retry_wait`, `done`, `excluded`, `failed`. |
| Runner | `cwc/scraper.py` | asyncio workers per site (2 per site), one request start every 2 seconds per domain. |
| Post-scrape validation | `cwc/extract.py` | Drops login redirects, other languages, duplicates of a canonical URL, pages under 80 words and posts outside the window. Reads each post's publish date. |
| Async Firecrawl client | `cwc/firecrawl_client.py` | One request per call; tells apart a site refusal, a rate limit and a Firecrawl outage. |
| Run events | `run_events` table | Breaker opened, Firecrawl down, paused, interrupted, resumed. The UI will show these. |
| CLI | `cwc/cli.py` | `scrape`, `status`, `pause`, `resume`, `cancel`, `retry-failed`. |
| Container image | `Dockerfile` | Same pattern as release-watcher; runs as `nobody`; entrypoint `cwc`. |

How the plan's resilience rules behave:

| Rule | Behavior | Verified by |
| --- | --- | --- |
| Retries | 30 s, 2 min, 8 min, 30 min with ±20% jitter; the fifth failed attempt is final | Tests |
| Permanent errors | 404 and 410 fail at once; other 4xx too | Test; real: Rubrik `/predibase` returns 404 |
| Transient errors | Timeouts, 5xx and Firecrawl scrape errors are retried | Tests |
| Circuit breaker | 5 consecutive refusals (403, 429, block page) pause that site for 15 minutes; other sites continue; the pause survives a restart | Test |
| Firecrawl down | Health check at the start; an outage mid-run pauses the run and gives the job back without spending an attempt | Tests |
| Pause and cancel | Workers check the run's status between URLs | Test |
| Resume | Picks up `pending`, due `retry_wait` and `in_progress` with an expired lease | Test and real run |
| Atomic store | Document row and `done` state are written in one transaction | Kill test: no job is `done` without its document, no document twice |
| Graceful stop | `SIGTERM` or Ctrl-C: requests in flight finish, the run is marked `interrupted`, the next `cwc scrape` resumes it | Real run: stopped after 9 s, resumed, every job needed one attempt only |

The tests found one real bug before any real run: with two workers per site, the second worker sent
one more request after the breaker had opened. A worker now re-checks the breaker after waiting its
turn.

## Trial runs against the real sites

| | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| URLs attempted | 48 | 48 | 48 |
| Documents stored | 44 | 48 | 45 |
| Dropped at validation | 4 | 0 | 1 |
| Failed (404) | 0 | 0 | 1 (same URL in both runs) |
| Average words per page (first run) | 985 | 928 | 215 |

Pace held at 5 pages per 10 seconds per site, which is the 1 request per 2 seconds limit. No block,
no 429 and no retry occurred other than the six caused by the kill.

What validation dropped, all correctly:

- **Duplicates by canonical URL (3, Veeam):** `/comparison/cohesity.html` and `/comparison/rubrik.html`
  declare `/compare/veeam-vs-cohesity` and `/compare/veeam-vs-rubrik` as canonical, and an old
  pricing URL points to `/pricing/how-to-buy.html`. The old `/comparison/` pages are aliases.
- **Too short (2):** Veeam's vulnerability-disclosure page and one Rubrik collection page.

Rubrik's low average is real, not a scraping fault: the first 40 Rubrik URLs are `/collections/`
pages, which are short lists of links to demos and papers.

## Decisions and limits to know

1. **Retry-After only works for Firecrawl's own 429.** Firecrawl does not pass on the target site's
   response headers, so when a *site* answers 429 the delay it asked for is unknown. Those are retried
   with the normal backoff and count toward the circuit breaker.
2. **A dropped page is remembered.** When validation drops a page, its URL becomes `exclude` with the
   reason (new column `urls.validation_reason`), so later runs do not fetch it again. A manual
   override still wins.
3. **Language detection on the text is deferred to Phase 3**, where the cleaned text exists. Phase 2
   checks the language the page declares (`<html lang>`, meta tags, canonical URL).
4. **The content hash is of the markdown for now.** The plan hashes the cleaned text, which Phase 3
   produces.
5. **A killed process delays its in-flight jobs by up to 5 minutes** (the lease). A graceful stop
   does not.
6. **Press releases stay their own page type**, per your decision; nothing in Phase 2 treats them
   differently. Word-cloud toggles per page type are a Phase 4 feature the data model already
   supports (`term_counts` is stored per page type).

## Kubernetes readiness

Checked now so later phases do not have to retrofit it:

| Concern | State |
| --- | --- |
| PostgreSQL | The database tests (45) pass on PostgreSQL 16, and the migrations produce exactly the model schema there. Driver `psycopg` is a dependency. Set `DATABASE_URL=postgresql+psycopg://…`. |
| Configuration | Environment only: `DATABASE_URL`, `FIRECRAWL_URL`. In the cluster, Firecrawl is reachable by service name without the ingress. |
| Pod restarts | `SIGTERM` is handled; a restarted pod running `cwc scrape` resumes the unfinished run. A run paused because Firecrawl was down resumes on the next `cwc scrape`; a run paused by hand does not. |
| Image | `Dockerfile` builds (458 MB) and runs as `nobody`. Not pushed anywhere. |
| Single writer | Per-domain pacing lives in the process, so the scraper must run as **one replica** (a Job, or a Deployment with `replicas: 1` and `Recreate`). Two scrapers would not corrupt data (claims are atomic) but would double the request rate. |
| Not done yet | Helm chart, in the style of `release-watcher/deploy/helm`. I suggest building it in Phase 4 with the web app, unless you want the collection running in the cluster sooner. |

## Next step: the full collection

About 4,740 pages remain. At the agreed pace that is roughly 70 minutes for Veeam, 40 for Cohesity
and 55 for Rubrik, in parallel. Phase 3 needs this data. Two ways to run it:

- **Here, now:** `uv run cwc scrape` into the local SQLite file. Simplest; the data can be copied to
  PostgreSQL later.
- **In the cluster:** needs the Helm chart and a PostgreSQL first.

## Reproduce

```bash
export FIRECRAWL_URL=http://firecrawl.k3s.home.lan
uv run cwc scrape --limit 40     # trial run; drop --limit for everything
uv run cwc status                # progress and events
uv run cwc pause | resume | cancel | retry-failed
uv run pytest                    # 188 offline tests
TEST_DATABASE_URL=postgresql+psycopg://user:pass@host/db uv run pytest   # same tests on PostgreSQL (the database is wiped)
docker build -t cwc . && docker run --rm cwc --help
```

# Phase 4 report: web UI

Run on 2026-12-14. Deployed in the cluster at `http://wordcloud-builder.k3s.home.lan`
(the name needs a DNS record first; see "To do on your side").

## Outcome

Phase 4 is complete and the three acceptance criteria are met, in tests and in the cluster.

| Criterion | Result in the cluster |
| --- | --- |
| Start and pause a run from the UI | Run 8 (everything, Cohesity, 3 pages) was requested through the UI, paused through the UI 8 seconds later, resumed, and finished: discover, scrape, analyze. |
| Export PNG and PDF of the three word clouds | `veeam-cloud.png` (1600 × 1000) and `messaging-clouds.pdf` (two pages: the three clouds with window and settings, then the summary) downloaded through the ingress. |
| Export the summary table as CSV | `messaging-summary.csv` downloaded; an Excel version is also offered. |

297 tests pass offline; 115 of them also run on PostgreSQL in CI, now including the web UI.

![Word clouds screen](img/word-clouds.png)

## The four screens

| Screen | What it shows | What you can do |
| --- | --- | --- |
| Word clouds | One cloud per vendor, side by side, on one colour scale | Choose words, phrases or both; terms per cloud; page types; press history; which stopword layers hide. Select a word to compare it across vendors, list the pages that use it, hide it, or merge it into another term. Download each cloud as PNG or SVG, or all three as a PDF. |
| Summary | Per vendor: pages by type, blog posts in the window, counted words, top 20 terms, 10 most distinctive | Same filters as the clouds. Download CSV or Excel. Select a term to see its pages. |
| Pages | The URL inventory, 50 per page | Filter by address, vendor, page type, decision, exclusion reason, stored or not. Open a page to read the text that is counted and its scrape history; include or exclude it by hand; scrape it again. |
| Runs | Runs with status, stage, per-vendor progress and events; whether the worker is alive | Request a run (everything, or discover, scrape or analyze alone; vendors; optional page limit). Pause, resume, cancel, retry failed pages. Refreshes every 3 seconds. |

How to read a cloud: size is how often a term occurs within that vendor (at most 5 occurrences
counted per page); colour, on the same scale in all three, is occurrences per 10,000 counted words.

## How runs work now

Before this phase a run was a Kubernetes Job. Now there is **one worker process** that executes
runs, and everything else only requests them:

- The UI, `cwc enqueue` and the optional schedule insert a run with status `queued`.
- The worker (`cwc worker`, a Deployment with one replica) takes the oldest unfinished run and
  executes its stages. A restarted worker resumes the run it was on, at the stage it had reached.
- Pause, resume and cancel are status changes in the database that the worker notices.

This keeps the guarantee that matters: never two scrapers, so the pace of one request per
2 seconds per site holds whoever starts the run.

## Decisions I took

1. **Refresh by polling, not Server-Sent Events.** The plan named SSE; the Runs screen instead
   re-reads its list every 3 seconds with HTMX. It is simpler behind the ingress and the difference
   is not visible at this refresh rate.
2. **PDF with matplotlib, not WeasyPrint.** WeasyPrint needs system libraries in the image;
   matplotlib was already a dependency of the cloud renderer.
3. **No login.** Like the sibling projects, the UI is open to anyone who can reach the ingress on the
   LAN. Anyone who can open it can start runs and hide terms.
4. **Runs are executed by a worker, not by the web process** (the plan suggested workers inside the
   same process). A web restart then never interrupts a collection.
5. **A new combination of settings is counted in the background.** The screen says so and polls;
   about 30 to 50 seconds the first time, instant afterwards. Page types, view and "terms per cloud"
   never need a recount.
6. **Merging terms (synonyms) requests an analysis run**, because pages have to be tokenized again
   (about 15 minutes). Hiding a term only needs a recount.
7. **Clouds are always drawn on a light background**, also when the browser is in dark mode, so the
   on-screen cloud, the PNG and the PDF are the same picture.

## Problems found while building

- **PostgreSQL rejected three queries that SQLite accepted** (grouping by an expression). Found only
  when the UI ran against a copy of the real database; fixed, and the web tests now also run on
  PostgreSQL in CI.
- **Words overlapped in the on-screen clouds** when the browser's font differed from the one used
  for layout. The SVG now carries a small subset of the font and the exact width of every word.
- **The worker crashed once at first start**: it and the web pod ran the same database migration at
  the same moment. It recovered on restart; migrations now take a lock.

## Limits to know

- **Pause takes effect between steps.** During scraping that is within seconds. During discovery it
  waits for the site being read; during an analysis it waits for the analysis to end (up to 15
  minutes for a full pass).
- **First use of a settings combination is slow** (see decision 5). The default combination is
  counted by every analysis run.
- **One web replica.** The background counting state lives in the web process.
- **Two identical analyses can be stored** if the worker and the UI count the same settings at the
  same moment. Harmless (the newest is used), but it wastes about 135,000 rows each time.
- **The Runs screen lists the last 25 runs.**

## To do on your side

- **DNS:** `wordcloud-builder.k3s.home.lan` does not resolve yet. The sibling hosts are aliases of
  `srv-k3s.home.lan` (172.16.255.150); this one needs the same record. Until then the UI answers on
  that address with the host header set.

## Reproduce

```bash
uv run cwc web --port 8000      # the UI, on DATABASE_URL
uv run cwc worker               # executes requested runs (needs FIRECRAWL_URL); run exactly one
uv run cwc enqueue full         # request a run from the command line
uv run pytest                   # 297 offline tests
```

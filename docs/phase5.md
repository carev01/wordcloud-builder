# Phase 5 report: incremental refresh

Run on 2026-12-14. This was the last phase of PLAN.md.

## Outcome

Phase 5 is complete and both acceptance criteria are met, in tests and in the cluster.

| Criterion | Result in the cluster |
| --- | --- |
| A second run on the same day scrapes fewer than 5% of URLs | Run 9, a full run for all three vendors requested from the UI five and a half hours after the first collection: discovery re-read every sitemap, **0 of 4,180 included pages were queued**, and the run finished in 4 minutes. |
| Changing stopwords recomputes without scraping | A stopword added through the UI: the clouds were counted again in about 48 seconds; no run was created, no page was fetched, no page was tokenized again. |

318 tests pass offline; the database tests also run on PostgreSQL in CI.

Zero is the honest number for today, not a shortcut: no sitemap entry carries a modification time
later than our fetch (the newest are from the morning; we fetched from 17:04 UTC), no new URL
appeared, and the 21 included pages without a stored copy all failed today, so they wait a week
before being retried. The rules themselves are exercised by the tests below.

## What a run fetches now

A run queues an included page that is still on the site when it is:

| Reason | Meaning |
| --- | --- |
| `new` | Never scraped. |
| `changed` | The sitemap says it was modified after we last fetched it. |
| `aged` | Fetched longer ago than the refresh age for its type: 30 days, or 180 for press releases and 90 for blog posts and customer stories (`refresh:` in each site's YAML). |
| `retry` | Never stored, and its last failure is more than 7 days old. |
| `forced` | Asked for: "Scrape every page again" on the Runs screen, or "Scrape again" on a page. |

Everything else is left alone. The reason is stored on each job and shown in the run's events
("12 URLs queued (9 changed, 3 new)").

Other behavior added in this phase:

- **A re-fetched page that did not change keeps its version.** Only its fetch time moves. "Did not
  change" now ignores markup, image addresses and link targets, so a new tracking parameter is not a
  new version.
- **Pages that leave a site are flagged, not deleted.** When a URL is no longer in a site's
  sitemaps, discovery marks it "no longer on the site". Its text is kept, it is not counted, and it
  is not fetched again; if it comes back, the flag is cleared. The Pages screen can filter on this.
- **Discovery does not trust a broken read.** If a sitemap fails to load, or suddenly lists fewer
  than half the URLs we know, nothing is marked as removed and the run records why.
- **The 6-month window moves with each run.** Blog posts and press releases that fall out of it stay
  stored and drop out of the counts.
- **Analyses are pruned.** The 12 most recent counts made by trying settings are kept, plus one
  snapshot per collection (the last 6). Counts can always be rebuilt from the stored tokens.
- **Collections can be compared.** Once two collections with different content exist, the Summary
  screen shows, per vendor, the terms said more and less than in the previous collection. There is
  only one collection so far, so this section is not visible yet and has only been tested on
  synthetic data.

## Decisions I took

1. **Refresh ages by page type.** The plan said 30 days, configurable. I set 180 days for press
   releases and 90 for blog posts and customer stories, since dated pieces rarely change; a sitemap
   change still triggers a fetch at once.
2. **Failed pages wait 7 days.** Without this, every run would spend its retries on the same 404s
   and refused pages.
3. **The content hash is of the page's readable lines, not of the fully cleaned text** the plan
   names. Site-wide boilerplate is judged across pages after scraping, so it cannot be known when a
   single page arrives.
4. **Removed pages are left out of the counts.** The plan only says to flag them; since the clouds
   are about the sites "as they stand today", I also stop counting them.

## Problems found while building

- **The new content hash was 3 characters too long for its column.** SQLite does not enforce column
  widths, so all local tests passed; CI on PostgreSQL failed and stopped it before deployment. A test
  now checks the width.

## Limits to know

- **Change detection depends on honest sitemaps.** A site that stamps every entry with today's date
  would have every page re-fetched on every run. None of the three does this today.
- **A page changed without a sitemap update is only noticed at its refresh age.**
- **"Fewer than 5%" is a property of the day, not a guarantee.** After 30 days without runs, most
  product pages are due at once; that is a few hundred requests per site.
- **The comparison between collections is untested on real data** (see above).
- **The weekly schedule is still suspended.** Enabling it (see `docs/deploy.md`) is now cheap: a
  scheduled run fetches only what the table above lists.

## Reproduce

```bash
uv run pytest tests/test_refresh.py     # 15 tests on what gets queued and why
uv run cwc enqueue full                 # request a refresh run; the worker executes it
```

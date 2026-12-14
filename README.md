# Competitive word clouds

One word cloud per vendor (Veeam, Cohesity, Rubrik) from their English marketing pages and the last
six months of blog posts. The plan is in `PLAN.md`; progress reports are in `docs/`.

Status: Phase 1 of 5 done (database, site rules, discovery). Scraping starts in Phase 2.

## Setup

```bash
uv sync
cp .env.example .env    # then export FIRECRAWL_URL, or set it in your shell
```

## Commands

```bash
uv run cwc init-db             # create or migrate data/cwc.sqlite3
uv run cwc discover            # read robots.txt and sitemaps; store a decision per URL
uv run cwc discover -v veeam   # one vendor
uv run cwc inventory           # included by page type, excluded by reason
uv run cwc sample --n 30       # random included URLs, to check the rules by eye
uv run pytest                  # offline tests
```

Site rules live in `config/sites/*.yaml`. After editing one, run `uv run cwc discover` again.

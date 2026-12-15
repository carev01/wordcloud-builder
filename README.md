# Competitive word clouds

One word cloud per vendor (Veeam, Cohesity, Rubrik, Commvault) from their English marketing pages and the last
six months of blog posts. The plan is in `PLAN.md`; progress reports are in `docs/`.

Status: all five phases of PLAN.md are done. Follow-up work is listed in `docs/BACKLOG.md`.

![Word clouds screen](docs/img/word-clouds.png)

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
uv run cwc scrape              # scrape the included URLs; resumes an unfinished run
uv run cwc scrape --limit 40   # trial run
uv run cwc status              # progress per vendor and recent events
uv run cwc pause | resume | cancel | retry-failed
uv run cwc analyze             # clean and tokenize what changed, then count terms
uv run cwc terms --top 50      # top terms; see --types, --view, --show, --distinctive
uv run cwc web                 # the web UI (http://localhost:8000); /admin switches admin mode on
uv run cwc worker              # executes runs requested from the UI; run exactly one
uv run pytest                  # offline tests
```

The collection runs in Kubernetes (namespace `wordcloud-builder`); see `docs/deploy.md`.

Site rules live in `config/sites/*.yaml`. After editing one, run `uv run cwc discover` again.

# Phase 3 report: cleaning and analysis

Run on 2026-12-14, on the 4,159 documents of the first full collection.

## Outcome

Phase 3 is complete and both acceptance criteria are met.

| Criterion | Result |
| --- | --- |
| No menu or footer term in any site's top 50 | **Met.** The three top-50 lists are below; every entry is a content word or phrase. No navigation, call-to-action, legal or press-contact term appears. |
| Fixture tests pass | **Met.** 254 tests pass offline, 55 of them new for this phase. CI also passes on PostgreSQL. |

Numbers in this report come from running the pipeline on a local copy of the cluster database. The
same pipeline was then run in the cluster as job `analyze-initial`; see "In the cluster".

## What the pipeline does

| Step | What happens | Where |
| --- | --- | --- |
| Boilerplate removal | Markdown syntax, images, code, link-only lines, spec-table rows and template tokens are dropped. Then lines that repeat on more than 30% of a site's pages, or more than 20% of one page type's pages, are dropped. On article pages (blog, press, educational, customer) trafilatura's reading of the raw HTML is a second opinion: short lines it did not keep are dropped. | `cwc/clean.py` |
| Language | The cleaned text is checked with lingua; non-English pages are stored but not counted. | `cwc/nlp.py` |
| Normalization | Synonyms are unified ("M365", "Office 365" → "Microsoft 365"), words are lemmatized ("backups" → "backup"), acronyms keep their case ("AI", "SaaS", "VMs" → "VM"). Only nouns, proper nouns and adjectives are kept. Person names are kept but marked. | `cwc/nlp.py`, `config/synonyms.yaml` |
| Stopword layers | Applied when counting, not when tokenizing, so they can be switched without redoing anything: web boilerplate, generic marketing words, the vendor's own brand and product names, person names. Calendar words and press datelines are always hidden. | `cwc/analysis.py`, `config/stopwords/` |
| Counting | Words, two-word and three-word phrases. Phrases never span a stopword, a verb, punctuation or a line break, and need 3 pages within the vendor. Stored per vendor and page type: raw count, count capped at 5 per page, number of pages, rate per 10,000 words. | `cwc/analysis.py` |
| Mixed view | For a cloud that shows words and phrases together, each word occurrence is given to one term only: the longest strong phrase that covers it, or else the word. | `cwc/analysis.py` |
| Distinctive terms | Log-odds ratio with an informative Dirichlet prior, each vendor against the other two. | `cwc/analysis.py` |

Commands: `cwc analyze` (clean and tokenize what changed, then count with default settings) and
`cwc terms` (top terms with options for page types, view, layers and distinctive terms).

## The corpus after cleaning

| | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| Documents | 1,752 | 1,126 | 1,281 |
| Words in Firecrawl's markdown | 1.63 M | 1.26 M | 0.97 M |
| Words after boilerplate removal | 1.41 M | 1.02 M | 0.87 M |
| Removed as boilerplate | 13% | 19% | 10% |
| Content words kept for counting | 658 K | 488 K | 415 K |

Two documents were detected as not English and are left out: a German Rubrik webinar page, and one
Rubrik demo page with almost no text that lingua guessed as Indonesian with low confidence (0.23).
4,157 documents are counted.

## Top 50 per vendor

Default settings: all page types, all layers on, mixed view, weight = occurrences capped at 5 per page.

**Veeam:** backup, data, recovery, cloud, environment, software, data protection, security,
infrastructure, system, management, storage, replication, application, risk, strategy, protection,
critical, VMware, availability, ransomware, access, cost, VM, workload, Microsoft, compliance, AI,
control, resilience, virtual, data resilience, operation, Microsoft 365, growth, server,
virtualization, file, monitoring, process, secure, physical, challenge, program, SaaS, Kubernetes,
production, disaster recovery, performance, threat

**Cohesity:** data, backup, recovery, cloud, security, environment, system, infrastructure,
management, storage, protection, file, data protection, cyber, application, AI, critical, threat,
ransomware, cyber resilience, risk, operation, data management, attack, access, process,
data security, cost, software, workload, strategy, scale, resilience, compliance, secure, copy,
control, requirement, insight, SaaS, server, response, performance, production, model, incident,
integration, challenge, network, event

**Rubrik:** data, cloud, recovery, security, backup, environment, system, risk, threat,
infrastructure, critical, cyber, data protection, application, access, protection, management,
ransomware, attack, AI, identity, resilience, compliance, cyber resilience, strategy,
data management, operation, storage, process, file, data security, scale, control, secure, software,
cost, cyberattack, cyber security, sensitive data, incident, workload, agent, AWS, model,
operational, database, clean, event, network, provider

The three lists share most of their top 20, which is expected: all three sell data protection. The
differences are in the distinctive view.

## Most distinctive terms

What each vendor says that the other two say much less (top 15 of each):

| Veeam | Cohesity | Rubrik |
| --- | --- | --- |
| replication | secondary | zero |
| VMware | secondary storage | zero trust |
| virtualization | dev | trust data |
| virtual | silos | identity |
| data resilience | web scale | trust data security |
| software | mass | zero trust data |
| availability | response | cyber |
| Kubernetes | ML | sensitive |
| manager | fragmentation | sensitive data |
| Microsoft | web | security |
| vSphere | analytic | cyber recovery |
| VM | data management | agentic |
| office | enterprise data | cloud data |
| service provider | data source | cyber resilience |
| data platform | file | data security |

This view is across all page types and all years of press releases, so it is weighted toward each
company's history: Cohesity's "secondary storage" and "mass data fragmentation" are its 2017 to 2020
positioning, and Veeam's "availability" and "virtualization" are older too. Restricting to blog posts
(last six months only) or to product and solution pages gives the current picture; the UI in Phase 4
makes that a toggle. For example, blog posts only, top 12:

- **Veeam:** data, backup, recovery, environment, cloud, security, AI, system, strategy, infrastructure, storage, resilience
- **Cohesity:** data, recovery, environment, backup, security, system, AI, attack, infrastructure, identity, cloud, access
- **Rubrik:** data, recovery, backup, security, AI, system, cloud, environment, identity, access, attacker, attack

## What the real data forced me to change

The first run on real pages exposed problems the fixtures had not:

1. **"data" and "AI" vanished from the mixed view.** My first version reduced a word by the count of
   every phrase containing it, and "data" sits in dozens of phrases. Replaced by exact counting: one
   term per word occurrence. Covered by tests.
2. **"best practices" became "good practice".** The lemmatizer reduces superlatives. Comparatives and
   superlatives now keep their form.
3. **"data" became "datum".** Fixed with a small exception list.
4. **Press-release furniture ranked high:** datelines ("PALO ALTO", "san jose"), job titles
   ("vice president", "co founder"), stock tickers, and executive names the tagger missed
   ("bipul sinha"). Added to the lists (`english.txt`, `web.txt`, new `persons.txt`).
5. **Phrase fragments:** "trust data" appeared next to "zero trust data security". The phrase view now
   drops a phrase that nearly always sits inside a longer one.
6. **Generic words** such as level, point, real, fast, change, support: added to the marketing list.

## Decisions I took, for you to confirm or change

1. **Press-release "About the company" paragraphs are removed** as boilerplate (they repeat on most
   press pages). They are the company's own one-paragraph positioning, so you may want them counted
   once rather than not at all.
2. **Competitor names are not hidden.** The brands layer hides only a vendor's own names and
   products; "Rubrik" in Veeam's text stays visible, since naming a rival is messaging.
3. **Generic words are hidden alone but kept inside phrases:** "platform" is hidden, "data platform"
   is not.
4. **Stopword lists are my first pass** (`config/stopwords/*.txt`, `brands.yaml`). The product-name
   lists in particular are from what I saw in the data, not from a product catalog, and will have
   gaps: "replication" (from "Backup & Replication") and "software" (from "Veeam Software") still
   rank high for Veeam.
5. **Second-opinion filter only on article pages.** On product pages trafilatura kept under 40% of the
   text, so there it would have removed real copy.

## Limits to know

- **Speed:** the first full pass takes about 14 minutes (tokenizing every page). After that only new or
  changed pages are tokenized. A count with settings already used returns in about 4 seconds; a new
  combination of layers takes about 50 seconds once, then is cached. That is slow for a UI toggle
  the first time; Phase 4 can pre-compute the 16 layer combinations.
- **A changed stopword list or synonym means a recount** (stopwords) or a re-tokenization (synonyms).
- **The content hash is still of the markdown**, not the cleaned text as the plan says. Boilerplate is
  judged across the whole site, so the cleaned text is not known at scrape time. Phase 5 (refresh)
  has to settle this.
- **Person names rely on the small spaCy model**, which misses some; `persons.txt` covers the
  executives I saw.
- **Phrases need adjacent content words:** "backup and recovery" is counted as "backup" and
  "recovery", not as a phrase.

## In the cluster

The chart has a second CronJob, `wordcloud-builder-analyze` (suspended, like the collection). It reads
only the database and sends no request outside the cluster.

Job `analyze-initial` ran it on the cluster database: 15 minutes, 4,159 documents processed, 2 not
English, 173,238 term rows stored. Its top-20 lists and counts are identical to the local run
reported above (for example Veeam: backup 5,711, data 5,672, recovery 3,785). The database is now
187 MB.

## Reproduce

```bash
uv run cwc analyze                         # clean, tokenize what changed, count, print top 20
uv run cwc terms --top 50                  # top 50, mixed view
uv run cwc terms --view phrases            # phrases only
uv run cwc terms --types blog              # one or more page types
uv run cwc terms --types product,solution
uv run cwc terms --show brands,marketing   # switch layers off
uv run cwc terms --distinctive --top 25
uv run pytest                              # 254 offline tests
```

## Addendum (2026-12-14): press window and product names

Two changes after review, both run in the cluster as job `analyze-press-products`.

### Press releases limited to the last 6 months

Press releases are now dated from the date printed in the text and counted only when published in
the window. The history stays stored; `cwc terms --press-history` (and a UI toggle in Phase 4)
brings it back.

| | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| Press releases stored | 746 | 419 | 327 |
| With a readable date | 689 | 419 | 327 |
| Published in the window, so counted | 22 | 17 | 31 |
| Date range | 2006 to 2026 | 2015 to 2026 | 2015 to 2026 |

- Documents counted by default went from 4,157 to 2,735.
- The meta tag could not be used: on press pages it holds a site-migration date (2026-10-30 on every
  Veeam release, 2025-07-27 on every Cohesity one). Sitemap `lastmod` has the same problem.
- 57 old Veeam releases have no date I can read (no date line at the top). They are left out of the
  windowed count and included when the history is switched on.
- Press releases are still all collected; only the counting is limited. Skipping them before
  scraping would have lost the history.

### Product and company names as single terms

`config/products.yaml` lists each vendor's product and company names (70 Veeam, 46 Cohesity,
40 Rubrik), drafted from the collected text. Each occurrence becomes one brand term before counting.

Effect on Veeam, all occurrences in the counted documents, before and after both changes:

| Word | Before | After |
| --- | ---: | ---: |
| replication | 2,393 | 275 |
| software | 3,443 | 720 |
| availability | 2,410 | 569 |

What remains are the generic uses ("data replication", "backup software"). With the brands layer
switched off, product names now appear whole. Most mentioned in the counted documents:

- **Veeam:** Veeam Data Platform (664), Veeam Backup & Replication (489), Veeam Data Cloud (414), Veeam Kasten (324), Veeam Software (317)
- **Cohesity:** Cohesity Data Cloud (382), Cohesity DataProtect (239), Cohesity FortKnox (155), Cohesity Gaia (123), Cohesity Identity Resilience (106)
- **Rubrik:** Rubrik Security Cloud (400), Rubrik Agent Cloud (193), Rubrik Zero Labs (65), Rubrik Identity Resilience (62), Rubrik Cloud Vault (61)

### Top 50 after both changes (default settings)

**Veeam:** data, backup, recovery, environment, cloud, security, system, data protection,
infrastructure, storage, risk, protection, strategy, resilience, access, application, management,
critical, AI, compliance, workload, control, ransomware, cost, operation, data resilience, file, VM,
production, process, Microsoft 365, secure, threat, server, requirement, software, restore,
confidence, SaaS, gap, model, people, copy, scale, work, technical, Microsoft, governance,
Kubernetes, operational

**Cohesity:** data, backup, recovery, security, system, environment, cloud, infrastructure,
protection, management, ransomware, application, threat, file, cyber, storage, access, AI, risk,
critical, attack, operation, cyber resilience, data protection, process, resilience, cost, workload,
strategy, software, compliance, scale, data security, copy, control, requirement, data management,
secure, incident, production, restore, response, server, network, database, operational, attacker,
snapshot, SaaS, clean

**Rubrik:** data, security, recovery, backup, cloud, system, environment, risk, access, critical,
protection, threat, identity, attack, cyber, application, infrastructure, data protection, AI,
compliance, ransomware, management, strategy, resilience, file, storage, process, operation,
cyber resilience, control, secure, cost, incident, attacker, agent, clean, sensitive data,
operational, workload, database, model, immutable, production, action, scale, cyber security,
software, network, visibility, AWS

### Most distinctive terms after both changes

| Veeam | Cohesity | Rubrik |
| --- | --- | --- |
| data resilience | data management | identity |
| Kubernetes | ML | zero trust |
| AI trust | response | sensitive data |
| Microsoft 365 | detection, anomaly detection | cyber recovery |
| virtualization, VM | vaulting, cyber vaulting | IAM |
| confidence | clean room | autonomous |
| licensing | threat protection, threat intelligence | breach, data breach |
| DR | deduplication | agent, agentic |

The historical terms are gone (Cohesity's "secondary storage" and "mass data fragmentation",
Veeam's "replication" and "availability"). Veeam's list also showed author-bio and label words
(manager, marketing, story, duration, edition, people); those are now on the web stopword list and
drop out on the next count.

# Phase 1 report: database, site rules, discovery and filtering

Run on 2026-12-14. Blog window: 2026-06-14 to 2026-12-14.

## Outcome

Phase 1 is complete and both acceptance criteria are met.

- **Inventory per site with totals by reason:** below, from the real database (`data/cwc.sqlite3`).
- **Sample of 30 URLs per site with no docs, KB, login or other-language page:** three random samples
  per vendor (seeds 14, 1 and 2, 270 URLs in all) contain none. The seed-14 samples are listed at the
  end so you can read them yourself.

Nothing has been scraped yet: discovery only reads `robots.txt` and sitemaps (11 requests per run, see "Requests"). The inventory is what Phase 2 will fetch:
**4,880 pages** across the three sites.

| | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| URLs in the inventory | 6,863 | 2,272 | 2,791 |
| **Included** | **2,113** | **1,176** | **1,591** |
| **Excluded** | **4,750** | **1,096** | **1,200** |

## Included, by page type

| Page type | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| `press` | 747 | 419 | 330 |
| `resource` | 449 | 154 | 168 |
| `customer` | 303 | 125 | 85 |
| `educational` | 73 | 179 | 191 |
| `blog` | 199 | 74 | 105 |
| `event` | – | 9 | 308 |
| `campaign` | 19 | 35 | 251 |
| `product` | 161 | 64 | 37 |
| `solution` | 56 | 67 | 75 |
| `partner` | 30 | 33 | 21 |
| `other` | 47 | 4 | 2 |
| `company` | 18 | 10 | 18 |
| `competitive` | 11 | 3 | – |

`other` is everything the rules did not recognize; it is included and stays visible so it can be
reviewed:

- **Veeam (47):** `/`, `/2021-ransomware-retrospective.html`, `/accelerate-your-business-now.html`, `/ai-information`, `/assessment-nis2.html`, `/aws-backup-dummies-bundle.html`, `/aws-summit-london-2024.html`, `/backup-microsoft-office-365/vdc-demo.html`, `/become-a-partner/service-providers.html`, `/best-azure-backup-recovery-solution.html`, `/customer-success.html`, `/data-ai-trust-gap-report.html` …
- **Cohesity (4):** `/`, `/ResilienceEverywhere/`, `/incident-response-simulator/`, `/next-big-leap/`
- **Rubrik (2):** `/`, `/predibase`

## Excluded, by reason

| Reason | Veeam | Cohesity | Rubrik |
| --- | ---: | ---: | ---: |
| `blog_outside_window` | 1,133 | 869 | 959 |
| `kb` | 1,377 | – | – |
| `language` | 1,318 | – | – |
| `partner_catalog` | 679 | – | – |
| `release_notes` | 198 | – | – |
| `login_or_form` | 14 | 166 | 3 |
| `podcast` | – | 3 | 61 |
| `listing` | 1 | 4 | 58 |
| `legal` | 20 | 9 | 25 |
| `careers` | – | 22 | 20 |
| `support_or_docs` | 9 | 18 | 2 |
| `research` | – | – | 29 |
| `interactive_tool` | – | – | 19 |
| `community` | – | – | 16 |
| `utility` | – | 5 | 8 |
| `robots` | 1 | – | – |

What the less obvious reasons mean:

| Reason | Meaning |
| --- | --- |
| `blog_outside_window` | A blog post that cannot have been published in the window: its sitemap `lastmod` is before 2026-06-14, or (Rubrik) the year and month in its URL are outside the window |
| `partner_catalog` | Veeam `/sys123` pages. These are "Veeam Ready" certification records for partner hardware (I opened one to check). **New finding, see decisions** |
| `release_notes` | Veeam change-log pages under `/veeam-data-cloud/change-log/` and `/veeam-data-platform/change-log/` |
| `research`, `community`, `podcast` | Rubrik Zero Labs, Rubrik CXO, and podcasts on Rubrik and Cohesity: left out per the suggested defaults in PLAN.md |
| `interactive_tool` | Rubrik assessment quizzes |
| `utility` | Error pages, navigation fragments, test pages |
| `robots` | Disallowed by `robots.txt`: one Veeam press release whose slug contains `-form-` |

## What was built

| Piece | Where | Notes |
| --- | --- | --- |
| Data model | `cwc/models.py`, migration in `cwc/migrations/` | All nine tables from the plan. `vendors` got a `slug` column. A test checks the migration and the models agree. |
| Database setup | `cwc/db.py` | SQLite in WAL mode; datetimes stored in UTC. Nothing SQLite-specific in queries. |
| Site rules | `config/sites/*.yaml` | Sitemaps, language prefixes, exclusions with reasons, page types, blog date hints, scrape options. All site-specific behavior lives here. |
| Rule engine | `cwc/rules.py` | Order: domain, language, excluded paths, robots.txt, page type, blog window. |
| Sitemap parser | `cwc/discovery/sitemap.py` | Indexes, `lastmod`, hreflang alternates. |
| robots.txt matcher | `cwc/robots.py` | Handles `*` and `$`. |
| Firecrawl client | `cwc/firecrawl_client.py` | Plain engine by default, 2 s per domain, detects block pages, retries when Firecrawl itself is down. |
| Discovery | `cwc/discovery/run.py` | robots.txt first; stops the site if it cannot be read. Re-runs update the same rows. |
| CLI | `cwc/cli.py` | `cwc init-db`, `discover`, `inventory`, `sample`. |
| Tests | `tests/` | 135 tests, all offline, replaying the Phase 0 fixtures. |

Behaviors worth knowing:

- **Re-running discovery is safe.** Three runs today produced the same 11,926 rows; `last_seen_run`
  moves forward and nothing is duplicated.
- **A manual decision survives re-discovery.** A row with `manual_override` keeps its decision.
- **Veeam's localized blog posts are caught twice:** by the `/blog/{lang}/` path and by the sitemap's
  hreflang set (an entry with no English variant is excluded).
- **Rubrik posts get a month-precision publish date from the URL** (`date_source = url_path`); the exact
  date is read from the page in Phase 2.

## Decisions I took, for you to confirm or change

Each is one line in a YAML file, and changing it needs no code change, only a new `cwc discover`.

1. **PLAN.md's eight open decisions: I applied the suggested defaults.** Press, educational,
   competitive and landing pages are included under their own page types; podcasts, Rubrik Zero Labs
   and Rubrik CXO are excluded; NetBackup pages are included. The two display decisions (brand names,
   weighting) belong to Phase 3 and 4.
2. **Veeam `/sys…` partner catalog (679 pages): excluded.** They are compatibility records
   ("FAST LTA Silent Brick, Veeam Ready Repository"), not messaging, and would add partner product
   names to Veeam's cloud. Say if you want them in.
3. **Veeam change logs (198 pages): excluded** as release notes.
4. **Unrecognized pages are included as `other`** (53 in total). The alternative is to exclude what the
   rules do not know.
5. **Cohesity `/academy/` (14) and `/support/` (3): excluded** as training and support, per the plan.
6. **Rubrik webinars and events (308) and Cohesity events (9): included** as `event`, per your decision.
   Veeam has no event folder; its event pages are among the `other` and `resource` pages.

## Things to know before Phase 2

- **Blog counts are upper bounds.** 199 Veeam, 74 Cohesity and 105 Rubrik posts pass the pre-filter.
  Some were only edited in the window (one in the Cohesity sample looks like an older post). The
  publish-date check after scraping will drop those with reason `blog_outside_window`.
- **Press releases are the largest group on every site** (1,496 of 4,880 pages). They are scraped and
  kept out of the default cloud by a filter, as the plan suggests. Excluding them from scraping would
  cut Phase 2 by about 30%.
- **Phase 2 size:** 4,880 pages at 1 request every 2 seconds per domain is roughly 70 minutes for Veeam,
  40 for Cohesity and 55 for Rubrik, running in parallel.
- **Canonical duplicates are not resolved yet.** Phase 0 showed two Veeam URLs for one page; that is
  only visible after scraping.
- **Changing a rule needs a new `cwc discover`** (11 requests, under a minute), because robots rules and
  hreflang sets are not stored. That seemed cheaper than storing them.

## Requests

Each discovery run sends 11 requests through Firecrawl: Veeam 6 (robots, root sitemap, blog index,
three post sitemaps), Cohesity 2, Rubrik 3. I ran it three times today while fixing rules found in
the real data, plus one request to look at a Veeam `/sys…` page.

## Acceptance samples

<details>
<summary>Veeam: 30 included URLs (seed 14)</summary>

| Page type | URL |
| --- | --- |
| `press` | /company/press-release/veeam-and-hpe-expand-private-cloud-innovation-for-ai-and-modern-virtualized-workloads.html |
| `product` | /environments/containers |
| `educational` | /glossary/what-is-vishing.html |
| `educational` | /glossary.html |
| `product` | /products/intelligent-res-ops/microsoft-office-365 |
| `press` | /company/press-release/heidtman-steel-avoids-supply-chain-disruption-with-modern-data-protection-from-veeam.html |
| `resource` | /resources/wp-data-resilience-trends-partner-revenue.html |
| `product` | /products/veeam-data-platform/essentials/feature-comparison.html |
| `resource` | /resources/wp-modern-virtualization-hybrid-cloud.html |
| `resource` | /resources/videos/product-demo-targeted-identity-recovery-faster-recovery.html |
| `resource` | /resources/videos/product-demo-moving-workloads-to-microsoft-hyper-v.html |
| `press` | /company/press-release/veeam-announces-propartner-award-winners-for-romania.html |
| `educational` | /glossary/virtualized-security.html |
| `press` | /company/press-release/veeam-transforms-vmware-image-level-backups-with-breakthrough-technology.html |
| `customer` | /resources/customer-stories/asda.html |
| `customer` | /resources/customer-stories/nola.html |
| `educational` | /glossary/hypervisor.html |
| `customer` | /resources/customer-stories/opti9.html |
| `press` | /company/press-release/veeam-enables-hireright-to-reduce-risk-and-increase-agility-while-saving-1m-annually-over-its-legacy-backup-system.html |
| `press` | /company/press-release/veeam-helps-fuel-evergys-power-production.html |
| `partner` | /partners/alliances/google |
| `press` | /company/press-release/veeam-invalidates-symantecs-patents-at-the-us-patent-and-trademark-office.html |
| `blog` | /blog/compliant-cloud-backup-data-residency-privacy.html |
| `press` | /company/press-release/experienced-financial-executive.html |
| `press` | /company/press-release/veeam-announces-winners-of-2017-propartner-awards-for-asia-and-japan.html |
| `customer` | /resources/customer-stories/firstlight.html |
| `blog` | /blog/nas-small-business.html |
| `press` | /company/press-release/netex-and-veeam-software-partner-to-provide-free-wan-optimization-software-for-new-veeam-backup-replication-customers.html |
| `partner` | /partners/alliances/aws |
| `press` | /company/press-release/veeam-software-announces-the-release-of-veeam-monitor-for-vmware-1.5-x64-edition.html |

</details>

<details>
<summary>Cohesity: 30 included URLs (seed 14)</summary>

| Page type | URL |
| --- | --- |
| `educational` | /deep-dives/backup-verification/ |
| `resource` | /resources/solution-brief/three-paths-to-stronger-cyber-resilience-for-netbackup-customers/ |
| `press` | /newsroom/press/cohesity-appoints-carol-carpenter-as-chief-marketing-officer/ |
| `press` | /newsroom/press/cohesity-clears-roadblocks-that-dev-test-teams-regularly-face-when-creating-high-quality-applications-at-lightning-fast-speeds/ |
| `press` | /newsroom/press/cohesity-appoints-olivier-savornin-to-lead-emea-business/ |
| `press` | /newsroom/press/cohesity-expands-cyber-event-response-service-with-incident-response-provider-partnerships-fortifying-cyber-resilience/ |
| `customer` | /customers/infraserv-wiesbaden/ |
| `product` | /platform/netbackup/netbackup-flex-scale/ |
| `press` | /newsroom/press/cohesity-garners-editors-choice-award-virtualization-cloud-review/ |
| `product` | /platform/smartfiles/ |
| `press` | /newsroom/press/partnership-cohesity-impex-technologies-brings-hyperconverged-secondary-storage-la-metro-area/ |
| `press` | /newsroom/press/media-alert-cohesity-to-unveil-innovative-data-management-offerings-at-aws-reinvent/ |
| `educational` | /deep-dives/how-to-build-cyber-resilience/ |
| `press` | /newsroom/press/cohesity-brings-backup-as-a-service-to-australia-and-new-zealand-to-simplify-data-protection/ |
| `press` | /newsroom/press/cohesity-accelerates-ai-powered-data-security-through-microsoft-partnership/ |
| `press` | /newsroom/press/cohesity-is-named-to-the-forbes-2019-cloud-100/ |
| `press` | /newsroom/press/cohesity-research-underscores-critical-challenge-facing-enterprises-data-driven-economy-mass-data-fragmentation/ |
| `press` | /newsroom/press/cohesity-awarded-2024-aws-global-storage-partner-of-the-year/ |
| `press` | /newsroom/press/cohesity-selected-as-one-of-the-coolest-cloud-companies-by-crn/ |
| `resource` | /resources/solution-brief/modern-data-security-and-management-for-the-financial-services-industry/ |
| `campaign` | /dm/ransomware-resilience-workshop/ |
| `educational` | /glossary/autonomous-data-management/ |
| `solution` | /solutions/ehr/ |
| `press` | /newsroom/press/cohesity-data-cloud-becomes-the-first-cloud-recovery-method-validated-for-interoperability-with-ibm-terraform-self-managed/ |
| `educational` | /glossary/cloud-backup-solutions/ |
| `blog` | /blogs/cohesity-garners-second-coveted-msp-innovation-award-again/ |
| `customer` | /customers/helvetia-italia-assicurazioni/ |
| `educational` | /deep-dives/how-to-secure-backups-from-ransomware/ |
| `press` | /newsroom/press/cohesity-offers-amd-epyc-cpu-powered-solutions/ |
| `blog` | /blogs/new-york-department-of-financial-services-nydfs-cybersecurity-regulation-update/ |

</details>

<details>
<summary>Rubrik: 30 included URLs (seed 14)</summary>

| Page type | URL |
| --- | --- |
| `press` | /company/newsroom/press-releases/16/rubrik-helps-expand-karl-driesen |
| `event` | /resources/webinars/virtual/accelerate-your-ai-transformation-with-confidence-introducing-rubrik-agent-cloud |
| `resource` | /resources/white-papers/21/ransomware-recovery-for-dummies |
| `solution` | /solutions/databases |
| `event` | /resources/webinars/virtual/meet-your-ransomware-response-team-jun-25 |
| `product` | /products/mass-recovery |
| `press` | /company/newsroom/press-releases/26/rubrik-introduces-devops-protection-with-cyber-recovery-for-microsoft-azure-devops-and-github |
| `customer` | /customers/berkeley-college-decreases-cost-and-migrates-to-microsoft-azure-with-rubrik |
| `resource` | /resources/white-papers/26/cyber-survivability-for-national-defense |
| `press` | /company/newsroom/press-releases/26/rubrik-selected-as-an-aha-preferred-provider-for-cybersecurity-resiliency |
| `customer` | /customers/novato-unified-school-district |
| `resource` | /resources/white-papers/26/cloud-application-resilience-with-rubrik-security-cloud |
| `campaign` | /collections/oracle-database |
| `event` | /resources/webinars/virtual/safeguarding-the-minimum-viable-business/thank-you |
| `campaign` | /lp/demo/sensitive-data-discovery-the-complete-demo |
| `customer` | /customers/toyota-material-handling-manufacturing-italy |
| `campaign` | /lp/protect-your-cloud-data-at-scale-meeting-request |
| `resource` | /resources/white-papers/19/modernized-data-protection-for-microsoft-365 |
| `educational` | /insights/what-is-an-enterprise-hybrid-cloud |
| `educational` | /insights/what-is-a-snapshot-backup |
| `press` | /company/newsroom/press-releases/17/rubrik-appoints-kara-wilson-chief-marketing-officer |
| `company` | /company/sp/orchestrating-the-symphony-of-cloud-data-security |
| `press` | /company/newsroom/press-releases/25/rubrik-expands-use-of-amd-epyc-cpus-to-enhance-and-accelerateai-ready-cloud-deployment |
| `campaign` | /explore/sp/platform-and-security-apps/sensitive-data-monitoring |
| `educational` | /insights/how-to-maintain-hipaa-compliance |
| `press` | /company/newsroom/press-releases/26/trace3-introduces-rubrik-powered-managed-resilience-to-help-organizations-build-confidence-in-recovery |
| `educational` | /insights/how-to-protect-personally-identifiable-information |
| `event` | /resources/webinars/virtual/cloud-ransomware-tabletop-unpacking-an-attack-from-detection-to-recovery-march-24 |
| `event` | /resources/webinars/virtual/closing-the-resilience-gap-in-your-aws-data-lakehouse-july-15 |
| `product` | /products |

</details>

## Reproduce

```bash
export FIRECRAWL_URL=http://firecrawl.k3s.home.lan
uv run cwc discover            # robots.txt + sitemaps, stores decisions, prints the inventory
uv run cwc inventory           # totals again, no network
uv run cwc sample --seed 14    # the samples above
uv run pytest                  # 135 offline tests
```

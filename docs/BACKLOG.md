# Backlog

Follow-up work requested on 2026-12-14, after Phase 5, with the answers given the same day.
Nothing here is started.

## 1. Usability and design pass on the web UI

Request: "Run an overall usability/UX check on the web UI. It is surely powerful, but I feel it is
complex and too rough."

Who it is for (answered):

- **Word clouds, Summary and Pages are read by executives** (PMM VP, CMO). They must be simpler and
  smoother than today.
- **Runs is an admin view used only by Everton.**
- **A simple role split is needed later** so that executives do not see Runs. Not designed yet; the
  app has no login today.

Implications to work from: a clean reading view by default; tuning controls (stopword layers, hide
and merge terms, manual include/exclude, scrape again) are admin tools and should not be in an
executive's way; the Pages screen as built is an operator's inventory and probably needs an
executive-facing form or should move to the admin side.

## 2. Word details in a side drawer

Request: "Clicking a word in the cloud opens the list of url that include it in a tiny box in the
menu to the left. This is definitely not optimal."

Decision (answered): **a wide drawer on the right**, sliding over the right side of the screen with
room for the page list; the clouds stay visible; it closes with Escape or a click outside.

## 3. One vendor's cloud on its own

Request: "It should be possible to click a vendor name or some 'expand' button to see its word
cloud by itself, so that it can consume more space in the screen and be easier to read."

No open question. Vendor name and an expand control both open the single-cloud view; the same
filters apply; easy way back to the side-by-side view.

## 4. Add Commvault

Request: "We need to add Commvault as well."

Answers:

- **Scope: `www.commvault.com` only.** Same rules as the other vendors: English marketing pages,
  plus blog posts and press releases of the last 6 months. Acquired brands on other domains stay out.
- **Autonomy: go all the way.** Probe robots.txt and sitemaps, write the rules, discover, scrape and
  analyze without stopping for review, then report.

Known work: a Phase 0 style probe first (robots.txt, sitemaps, which Firecrawl engine the site
accepts, where post and press dates are); `config/sites/commvault.yaml`; product names in
`config/products.yaml` and brand words in `config/stopwords/brands.yaml`; a fourth identity colour,
validated with the other three; layouts that assume three vendors (three-column grids, the PDF
page) must take four; "distinctive" becomes one vendor against three.

Standing rules still apply: honor robots.txt, at most one request every 2 seconds per domain, and
stop and report if the site refuses us rather than working around a block.

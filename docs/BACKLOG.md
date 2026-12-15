# Backlog

Follow-up work requested on 2026-12-14, after Phase 5, with the answers given the same day.

Status on 2026-12-15: items 1 to 4 are built and deployed (see "What was done" under each).
Still open: the role split (real access control) and a usability check with the actual readers.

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

What was done:

- **Reader view and admin mode.** By default the app shows three screens (Word clouds, Summary,
  Pages) with no operations. `/admin` switches admin mode on (a cookie): the Runs screen, the
  stopword layers, hide and merge on a term, and manual include, exclude and "scrape again" on a
  page appear. Readers get a 403 on those actions. **This is a switch, not security**: anyone who
  knows the address can enter admin mode. Real roles are still to be designed.
- **Fewer controls.** One row of presets replaces the thirteen page-type checkboxes (Everything,
  Products and solutions, Blog, Press releases, Customer stories, Guides and resources, Events and
  campaigns). One checkbox shows product and company names. Everything else is under "More options".
- **Plain wording.** The heading says what the screen is and how fresh the data is; settings are
  described in a sentence; machinery words (layers, mixed view, weights) are gone from reader screens.
- **Pages for readers** lists only the pages that are counted, by title, with search.
- **Summary** leads with what sets each vendor apart, then the most used terms; pages by type is folded away.

Still open: real access control (roles); a usability check with the actual readers.

## 2. Word details in a side drawer

Request: "Clicking a word in the cloud opens the list of url that include it in a tiny box in the
menu to the left. This is definitely not optimal."

Decision (answered): **a wide drawer on the right**, sliding over the right side of the screen with
room for the page list; the clouds stay visible; it closes with Escape or a click outside.

What was done: selecting a word in a cloud or a term in any table opens a drawer on the right,
about a third of the screen. It compares the term across all vendors (pages using it, rate, a bar),
then lists for each vendor the pages that use it most, by title, linking to the live page. Admin
mode adds hide and merge. Escape, the Close button or a click outside closes it. A link can open it
directly: `/clouds?vendor=rubrik&term=zero%20trust`.

## 3. One vendor's cloud on its own

Request: "It should be possible to click a vendor name or some 'expand' button to see its word
cloud by itself, so that it can consume more space in the screen and be easier to read."

No open question. Vendor name and an expand control both open the single-cloud view; the same
filters apply; easy way back to the side-by-side view.

What was done: the vendor's name and an "Enlarge" control open that vendor alone
(`/clouds?focus=veeam`): one large cloud, with the terms it says most and the terms that set it
apart beside it, PNG and SVG downloads, and tabs to switch vendor or go back to all. The filters
keep applying.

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

What was done (details in `docs/commvault.md`): probed on 2026-12-14; robots.txt asks for one
request every 5 seconds, which we follow. Run 10 read 2,732 URLs in 4 h 34 min and kept 1,195
pages; 919 are counted by default (English, press releases of the last 6 months only). The site did
not refuse us. Product names were refined from the collected text and the analysis re-run (run 11).
Commvault's identity colour is magenta, checked against the other three for colour-blind readers;
clouds show two by two, and the PDF and summary take four vendors.

## 5. Access control by network

Decided on 2026-12-15: no login. Executives reach a reader-only copy through a Cloudflare tunnel,
embedded in a SharePoint Online page; admin stays on the LAN. Cloudflare admits only requests
referred by the SharePoint tenant (accepted as good enough; it is not real security).

What was done: `CWC_READER_ONLY` mode and the `wordcloud-builder-reader` Deployment and Service
(`docs/deploy.md`). To do by the owner: tunnel hostname, the referrer rule, the SharePoint allowed
domain, then `reader.frameAncestors`.

Update, same day: SharePoint refuses to embed the domain (and `azurewebsites.net`), so the embed
and the referrer rule are replaced by an Azure App Service proxy with Entra ID sign-in and a secret
header that Cloudflare requires (`docs/azure-proxy.md`). The Azure and Cloudflare steps are the owner's.

## 6. Pairings and term search (asked by the executives, done 2026-12-15)

- The term pane lists, per vendor, the phrases a word is most often part of ("resilience": data
  resilience, cyber resilience ...) with the share of the word's uses. They come from the stored
  counts (`analysis.pairings`): phrases one word longer than the term, so only adjacent words.
- A search box in the header opens the same pane for any typed word or phrase, whatever its case,
  and whatever view is on screen (`views.find_term`, `views.term_across`).

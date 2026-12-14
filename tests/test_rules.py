"""The YAML rules, checked against hand-picked URLs and against every URL in the saved sitemaps."""

import re
from collections import Counter
from datetime import date, datetime, timezone

import pytest
from conftest import load_urls

from cwc.config import load_site
from cwc.rules import normalize_url

WINDOW = (date(2026, 6, 14), date(2026, 12, 14))


def dt(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def decide(site, url, lastmod=None, hreflang=()):
    return load_site(site).rules.classify(url, lastmod=dt(lastmod) if lastmod else None, hreflang=hreflang, window=WINDOW)


@pytest.mark.parametrize(
    ("url", "norm"),
    [
        ("https://www.Cohesity.com/Blogs/Post/", "https://www.cohesity.com/blogs/post"),
        ("https://www.veeam.com/a.html#top", "https://www.veeam.com/a.html"),
        ("https://www.veeam.com/a?utm_source=x&b=1&utm_medium=y", "https://www.veeam.com/a?b=1"),
        ("https://www.rubrik.com/customers/Kern-Medical-Center", "https://www.rubrik.com/customers/kern-medical-center"),
        ("https://www.rubrik.com/", "https://www.rubrik.com"),
    ],
)
def test_normalize_url(url, norm):
    assert normalize_url(url) == norm


CASES = [
    # site, url path, lastmod, expected decision, reason, page_type
    ("veeam", "/products/veeam-data-platform", "2026-11-01", "include", None, "product"),
    ("veeam", "/kb4567", "2026-11-01", "exclude", "kb", None),
    ("veeam", "/de/products/veeam-data-platform.html", None, "exclude", "language", None),
    ("veeam", "/es-lat/sitemap-page.html", None, "exclude", "language", None),
    ("veeam", "/blog/jp/some-post.html", "2026-11-01", "exclude", "language", None),
    ("veeam", "/blog/microsoft-365-data-readiness.html", "2026-12-09", "include", None, "blog"),
    ("veeam", "/blog/old-post.html", "2024-01-16", "exclude", "blog_outside_window", "blog"),
    ("veeam", "/blog/author/rick-vanover", None, "exclude", "listing", None),
    ("veeam", "/blog/page/2", None, "exclude", "listing", None),
    ("veeam", "/products/veeam-data-cloud/login.html", None, "exclude", "login_or_form", None),
    ("veeam", "/request-a-demo-form.html", None, "exclude", "login_or_form", None),
    ("veeam", "/legal/privacy-notice.html", None, "exclude", "legal", None),
    ("veeam", "/veeam-data-cloud/change-log/2026-11.html", None, "exclude", "release_notes", None),
    ("veeam", "/company/press-release/veeam-data-platform.html", "2020-01-01", "include", None, "press"),
    ("veeam", "/compare/veeam-vs-rubrik", None, "include", None, "competitive"),
    ("veeam", "/comparison/cohesity.html", None, "include", None, "competitive"),
    ("veeam", "/glossary/ransomware-types.html", None, "include", None, "educational"),
    ("veeam", "/resources/customer-stories/acme.html", None, "include", None, "customer"),
    ("veeam", "/some-landing-page.html", None, "include", None, "other"),
    # found in the first real inventory (2026-12-14)
    ("veeam", "/company/press-release/hitachi-vantara-and-veeam-form-global-strategic-alliance.html", None, "include", None, "press"),
    ("veeam", "/sys327", None, "exclude", "partner_catalog", None),
    ("veeam", "/contact-us", None, "exclude", "login_or_form", None),
    ("veeam", "/contact-us/ty", None, "exclude", "login_or_form", None),
    ("veeam", "/contact-sales.html", None, "exclude", "login_or_form", None),
    ("veeam", "/sales-inquiry-kubernetes.html", None, "exclude", "login_or_form", None),
    ("veeam", "/vdc-salesinc.html", None, "exclude", "login_or_form", None),
    ("veeam", "/request-live-demo", None, "exclude", "login_or_form", None),
    ("veeam", "/azuremarketplace/signup", None, "exclude", "login_or_form", None),
    ("veeam", "/free-hybrid-cloud-trial-ty-html-40996.html", None, "exclude", "login_or_form", None),
    ("veeam", "/trial", None, "exclude", "login_or_form", None),
    ("veeam", "/license-simplejson.html", None, "exclude", "legal", None),
    ("veeam", "/renew-online/terms-and-conditions.html", None, "exclude", "legal", None),
    ("veeam", "/po_terms_conditions_kasten.html", None, "exclude", "legal", None),
    ("veeam", "/veeam-patents-and-registered-trademarks.html", None, "exclude", "legal", None),
    ("veeam", "/veeam-intelligence-prompt/veeam-backup-server-security-and-version-audit.html", None, "include", None, "educational"),
    ("veeam", "/free-ransomware-recovery-trial.html", None, "include", None, "campaign"),
    ("veeam", "/data-resilience.html", None, "include", None, "other"),
    # found in the 30-URL acceptance samples
    ("veeam", "/veeam-data-platform/change-log/item/veeam-backup---replication-13-1-1-18.html", None, "exclude", "release_notes", None),
    ("rubrik", "/resources/white-papers/26", None, "exclude", "listing", None),
    ("rubrik", "/resources/white-papers", None, "exclude", "listing", None),
    ("rubrik", "/resources/white-papers/26/some-paper", None, "include", None, "resource"),
    # Commvault (added 2026-12-14)
    ("commvault", "/capabilities/on-prem", None, "include", None, "product"),
    ("commvault", "/workloads/amazon-dynamodb", None, "include", None, "product"),
    ("commvault", "/blogs/commvault-to-support-full-post-quantum-encryption-2027", "2026-12-10", "include", None, "blog"),
    ("commvault", "/blogs/old-post", "2024-03-21", "exclude", "blog_outside_window", "blog"),
    ("commvault", "/blogs", None, "exclude", "listing", None),
    ("commvault", "/news/commvault-and-cloudsek-join-forces", "2026-12-02", "include", None, "press"),
    ("commvault", "/resources/case-studies/case-study-university-of-canberra-hyperscale", None, "include", None, "customer"),
    ("commvault", "/resources/events/itsa-nurnberg", None, "include", None, "event"),
    ("commvault", "/resources/datasheet/vmware-cloud-on-amazon-web-services", None, "include", None, "resource"),
    ("commvault", "/resources/datasheet", None, "exclude", "listing", None),
    ("commvault", "/explore/air-gap-backup", None, "include", None, "educational"),
    ("commvault", "/cohesity-vs-commvault", None, "include", None, "competitive"),
    ("commvault", "/gc/get-real-challenge-demo", None, "include", None, "campaign"),
    ("commvault", "/supported-technologies/dasera", None, "include", None, "partner"),
    ("commvault", "/solutions/operational-recovery", None, "include", None, "solution"),
    ("commvault", "/bios/leadership/alan-atkinson", None, "exclude", "people", None),
    ("commvault", "/en-gb/capabilities/on-prem", None, "exclude", "language", None),
    ("commvault", "/de-de/blogs/some-post", "2026-12-01", "exclude", "language", None),
    ("commvault", "/de-cloud-rewind-and-recovery", None, "exclude", "language", None),
    ("commvault", "/plataforma/algo", None, "exclude", "language", None),
    ("commvault", "/legal/privacy", None, "exclude", "legal", None),
    ("commvault", "/trials/commvault-cloud", None, "exclude", "login_or_form", None),
    ("commvault", "/contact-us", None, "exclude", "login_or_form", None),
    ("commvault", "/careers", None, "exclude", "careers", None),
    ("commvault", "/cleanroom-recovery", None, "include", None, "product"),  # root pages default to product here
    ("commvault", "/shift-london", None, "include", None, "event"),
    ("commvault", "/request-a-demo-2", None, "exclude", "login_or_form", None),
    ("commvault", "/something-went-wrong", None, "exclude", "utility", None),
    ("commvault", "/saas-solution-terms-conditions", None, "exclude", "legal", None),
    ("commvault", "/support", None, "exclude", "support_or_docs", None),
    ("commvault", "/fed-partners", None, "include", None, "partner"),
    # found in the first full collection: index pages that answered 404
    ("rubrik", "/blog/company/26/11", "2026-11-20", "exclude", "listing", None),
    ("rubrik", "/blog/company/26/9", "2026-09-20", "exclude", "listing", None),
    ("rubrik", "/resources/webinars/virtual", None, "exclude", "listing", None),
    ("rubrik", "/resources/webinars/workshop", None, "exclude", "listing", None),
    ("rubrik", "/resources/webinars/virtual/some-webinar-jan-29", None, "include", None, "event"),
    ("cohesity", "/sureroute-test-object/", None, "exclude", "utility", None),
    ("cohesity", "/platform/dataprotect/", None, "include", None, "product"),
    ("cohesity", "/de-de/platform/dataprotect/", None, "exclude", "language", None),
    ("cohesity", "/forms/webinar/some-webinar/", None, "exclude", "login_or_form", None),
    ("cohesity", "/blogs/introducing-cohesity-photon/", "2026-12-08", "include", None, "blog"),
    ("cohesity", "/blogs/old-post/", "2025-07-27", "exclude", "blog_outside_window", "blog"),
    ("cohesity", "/blogs/", "2026-12-08", "exclude", "listing", None),
    ("cohesity", "/support/searchkb/", None, "exclude", "support_or_docs", None),
    ("cohesity", "/careers/engineering/", None, "exclude", "careers", None),
    ("cohesity", "/events/rsac/", None, "include", None, "event"),
    ("cohesity", "/deep-dives/data-migration/", None, "include", None, "educational"),
    ("cohesity", "/cohesity-vs-rubrik/", None, "include", None, "competitive"),
    ("cohesity", "/platform/netbackup/", None, "include", None, "product"),
    ("cohesity", "/podcast/zero-downtime/", None, "exclude", "podcast", "podcast"),
    ("cohesity", "/newsroom/press/some-release/", "2025-08-01", "include", None, "press"),
    ("rubrik", "/products/data-protection", None, "include", None, "product"),
    ("rubrik", "/lp/demo/intro-to-rubrik-security-cloud", None, "include", None, "campaign"),
    ("rubrik", "/fr/products/data-protection", None, "exclude", "language", None),
    ("rubrik", "/tr_tr/products", None, "exclude", "language", None),
    ("rubrik", "/blog/technology/26/11/some-post", "2026-11-17", "include", None, "blog"),
    # the path says May 2026 even though the post was edited in the window
    ("rubrik", "/blog/technology/26/5/some-post", "2026-09-01", "exclude", "blog_outside_window", "blog"),
    ("rubrik", "/blog/company/25/some-post", "2025-02-14", "exclude", "blog_outside_window", "blog"),
    ("rubrik", "/blog/ai/26/year-only-post", "2026-08-01", "include", None, "blog"),
    ("rubrik", "/blog/ai/26/year-only-post-not-touched", "2026-01-12", "exclude", "blog_outside_window", "blog"),
    ("rubrik", "/blog/company/2021/four-digit-year", "2026-08-01", "exclude", "blog_outside_window", "blog"),
    ("rubrik", "/blog/author/a/amanda-o-callaghan", None, "exclude", "listing", None),
    ("rubrik", "/blog/architecture/26", None, "exclude", "listing", None),
    ("rubrik", "/blog/company", None, "exclude", "listing", None),
    ("rubrik", "/resources/webinars/virtual/some-webinar", None, "include", None, "event"),
    ("rubrik", "/company/events/forward", None, "include", None, "event"),
    ("rubrik", "/company/careers/engineering", None, "exclude", "careers", None),
    ("rubrik", "/zero-labs/2023-spring", None, "exclude", "research", "research"),
    ("rubrik", "/cxo/experiences/dinner", None, "exclude", "community", "community"),
    ("rubrik", "/podcasts/some-episode", None, "exclude", "podcast", "podcast"),
    ("rubrik", "/insights/what-is-object-storage", None, "include", None, "educational"),
    ("rubrik", "/request-a-demo", None, "exclude", "login_or_form", None),
]


@pytest.mark.parametrize(("site", "path", "lastmod", "decision", "reason", "page_type"), CASES)
def test_classify(site, path, lastmod, decision, reason, page_type):
    cfg = load_site(site)
    d = decide(site, cfg.base_url + path, lastmod)
    assert (d.decision, d.exclude_reason) == (decision, reason)
    if page_type:
        assert d.page_type == page_type


def test_other_hosts_are_excluded():
    assert decide("veeam", "https://helpcenter.veeam.com/docs/backup/").exclude_reason == "other_domain"
    assert decide("rubrik", "https://docs.rubrik.com/en-us/").exclude_reason == "other_domain"
    assert decide("cohesity", "https://my.cohesity.com/login").exclude_reason == "other_domain"


def test_blog_entry_without_english_hreflang_is_another_language():
    d = decide("veeam", "https://www.veeam.com/blog/untranslated-slug.html", "2026-11-01", hreflang=("ja",))
    assert (d.decision, d.exclude_reason) == ("exclude", "language")
    d = decide("veeam", "https://www.veeam.com/blog/english-post.html", "2026-11-01", hreflang=("en", "x-default"))
    assert d.decision == "include"


def test_rubrik_path_date_becomes_month_precision_publish_date():
    d = decide("rubrik", "https://www.rubrik.com/blog/technology/26/11/some-post", "2026-11-17")
    assert (d.published_at, d.date_source) == (date(2026, 11, 1), "url_path")


def test_language_guess_always_fits_its_column():
    from cwc.models import Url

    width = Url.__table__.c.lang_guess.type.length
    for path in ("/plataforma/analisis-de-riesgos", "/hyperscale-x-validierte-referenzdesigns", "/de-cloud-rewind-and-recovery", "/en-gb/x"):
        d = decide("commvault", "https://www.commvault.com" + path)
        assert d.exclude_reason == "language" and len(d.lang_guess) <= width, path
    assert decide("commvault", "https://www.commvault.com/de-cloud-rewind-and-recovery").lang_guess == "de"


def test_language_prefix_is_recorded():
    assert decide("cohesity", "https://www.cohesity.com/ja-jp/platform/").lang_guess == "ja-jp"
    assert decide("rubrik", "https://www.rubrik.com/products").lang_guess == "en"


# Independent of the YAML: what must never be included, per the Phase 1 acceptance criteria.
FORBIDDEN = re.compile(
    r"^/(kb\d+|knowledge-base|[a-z]{2}-[a-z]{2,3}/|(de|fr|es|it|pt|jp|ja|cn|nl|tr|ru|cz|pl|br|id|kr|tr_tr)/"
    r"|blog/(de|fr|es|it|pt|jp|cn|nl)/|forms/|support/|academy/|community/|legal/)"
    r"|/login|signin\.html|helpcenter|/docs/",
    re.I,
)

SITEMAPS = {
    "veeam": ["sitemap-xml", "blog-post-sitemap1-xml", "blog-post-sitemap2-xml", "blog-post-sitemap3-xml"],
    "cohesity": ["sitemap-us-xml"],
    "rubrik": ["sitemap-xml", "sitemap-eds-xml"],
}


def classify_all(site):
    cfg = load_site(site)
    out = []
    for name in SITEMAPS[site]:
        for e in load_urls(site, name):
            d = cfg.rules.classify(
                e["loc"], lastmod=dt(e["lastmod"].replace("Z", "+00:00")) if e["lastmod"] else None,
                hreflang=tuple(e["hreflang"]), window=WINDOW,
            )
            out.append((e["loc"], d))
    return out


@pytest.mark.parametrize("site", list(SITEMAPS))
def test_no_included_url_is_docs_kb_login_or_another_language(site):
    from urllib.parse import urlsplit

    bad = [u for u, d in classify_all(site) if d.decision == "include" and FORBIDDEN.search(urlsplit(u).path)]
    assert bad == []


@pytest.mark.parametrize(
    ("site", "blog_low", "blog_high"),
    [("veeam", 150, 199), ("cohesity", 60, 75), ("rubrik", 90, 100)]  # Rubrik: 96 real posts,
)
def test_blog_posts_kept_match_the_six_month_window(site, blog_low, blog_high):
    kept = {u for u, d in classify_all(site) if d.decision == "include" and d.page_type == "blog"}
    assert blog_low <= len(kept) <= blog_high


@pytest.mark.parametrize("site", list(SITEMAPS))
def test_most_included_pages_get_a_real_page_type(site):
    types = Counter(d.page_type for _, d in classify_all(site) if d.decision == "include")
    assert types["other"] / sum(types.values()) < 0.25, types

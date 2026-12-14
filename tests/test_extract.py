"""Post-scrape validation against the saved pages."""

from datetime import date
from types import SimpleNamespace

import pytest
from conftest import load_response

from cwc.config import load_site
from cwc.extract import publish_date, validate
from cwc.firecrawl_client import ScrapeResult

WINDOW = (date(2026, 6, 14), date(2026, 12, 14))


def page(site, name, url=None):
    payload = load_response(site, name)
    return ScrapeResult.from_response(url or payload["_probe"]["requested_url"], payload)


def row(result, page_type):
    return SimpleNamespace(url=result.url, page_type=page_type)


def check(site, name, page_type, **kwargs):
    result = page(site, name)
    return validate(result, row(result, page_type), load_site(site), WINDOW, kwargs.get("is_known_url", lambda norm: False))


@pytest.mark.parametrize(
    ("site", "name", "expected", "source"),
    [
        ("veeam", "page-blog-1", date(2026, 12, 9), "meta"),
        ("veeam", "page-blog-2", date(2026, 12, 11), "meta"),
        ("cohesity", "page-blog-1", date(2026, 12, 8), "visible"),
        # published 4 Dec, modified 10 Dec: the modification date must not be used
        ("cohesity", "page-blog-2", date(2026, 12, 4), "visible"),
        ("rubrik", "page-blog-1", date(2026, 11, 13), "visible"),
        ("rubrik", "page-blog-2", date(2026, 12, 8), "visible"),
    ],
)
def test_publish_date_per_site(site, name, expected, source):
    assert publish_date(page(site, name)) == (expected, source)


def test_good_blog_post_is_kept_with_its_facts():
    outcome = check("veeam", "page-blog-1", "blog")
    assert outcome.keep
    assert outcome.title.startswith("Microsoft 365 Data Readiness")
    assert (outcome.published_at, outcome.date_source) == (date(2026, 12, 9), "meta")
    assert outcome.word_count > 2000 and outcome.lang == "en"


def test_blog_post_published_before_the_window_is_dropped():
    result = page("cohesity", "page-blog-1")
    outcome = validate(result, row(result, "blog"), load_site("cohesity"), (date(2026, 12, 9), date(2026, 12, 14)), lambda n: False)
    assert (outcome.keep, outcome.reason) == (False, "blog_outside_window")
    assert outcome.published_at == date(2026, 12, 8)


def test_product_page_date_is_not_checked_against_the_window():
    assert check("cohesity", "page-product-1", "product").keep


def test_redirect_inside_the_site_is_kept_and_its_target_recorded():
    outcome = check("veeam", "page-product-2", "product")
    assert outcome.keep
    assert outcome.canonical == "https://www.veeam.com/environments/productivity/microsoft-office-365-backup"


def test_page_whose_canonical_is_another_inventory_url_is_a_duplicate():
    target = "https://www.veeam.com/environments/productivity/microsoft-office-365-backup"
    outcome = check("veeam", "page-product-2", "product", is_known_url=lambda norm: norm == target)
    assert (outcome.keep, outcome.reason) == (False, "duplicate_of_canonical")


def test_redirect_to_a_login_page_is_excluded():
    result = page("veeam", "page-product-1")
    result.final_url = "https://www.veeam.com/signin.html?returnUrl=x"
    outcome = validate(result, row(result, "product"), load_site("veeam"), WINDOW, lambda n: False)
    assert (outcome.keep, outcome.reason) == (False, "redirected_to_login_or_form")


def test_redirect_to_another_domain_is_excluded():
    result = page("cohesity", "page-product-1")
    result.final_url = "https://my.cohesity.com/login"
    outcome = validate(result, row(result, "product"), load_site("cohesity"), WINDOW, lambda n: False)
    assert (outcome.keep, outcome.reason) == (False, "redirected_to_other_domain")


def test_page_declaring_another_language_is_excluded():
    result = page("rubrik", "page-product-1")
    result.raw_html = result.raw_html.replace('<html lang="en-US"', '<html lang="fr"', 1)
    result.metadata = {**result.metadata, "language": "fr"}
    outcome = validate(result, row(result, "product"), load_site("rubrik"), WINDOW, lambda n: False)
    assert (outcome.keep, outcome.reason) == (False, "language")


def test_page_without_lang_attribute_falls_back_to_meta_and_is_kept():
    outcome = check("veeam", "page-product-1", "product")  # <html> has no lang; <meta name="lang" content="en-us">
    assert outcome.keep and outcome.lang == "en-us"


def test_page_with_fewer_than_80_words_is_excluded():
    result = page("rubrik", "page-product-1")
    result.markdown = "Just a few words here."
    outcome = validate(result, row(result, "product"), load_site("rubrik"), WINDOW, lambda n: False)
    assert (outcome.keep, outcome.reason) == (False, "too_short")

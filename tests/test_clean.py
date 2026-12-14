"""Boilerplate removal, against the saved pages."""

from conftest import load_response

from cwc.clean import boilerplate_keys, clean_document, line_key, markdown_lines


def doc(site, name):
    data = load_response(site, name)["data"]
    return data["markdown"], data["rawHtml"], data["metadata"].get("title")


def cleaned(site, name, page_type, boilerplate=frozenset()):
    markdown, raw_html, title = doc(site, name)
    return clean_document(markdown, raw_html, page_type, boilerplate, title)


def test_markdown_syntax_is_removed_and_link_text_kept():
    lines = markdown_lines("## Cyber vaulting *made easy*\n\nRead [the solution brief](https://x.test/a) today.\n")
    assert lines == ["Cyber vaulting made easy", "Read the solution brief today."]


def test_lines_that_are_only_a_link_an_image_or_a_url_are_dropped():
    text = "[Read now](https://x.test/a)\n![logo](https://x.test/l.png)\nhttps://x.test/bare\n* [Contact sales](https://x.test/c)\nReal sentence about recovery."
    assert markdown_lines(text) == ["Real sentence about recovery."]


def test_code_blocks_and_table_rules_are_dropped_but_table_prose_is_kept():
    text = "```\nkubectl get pods\n```\n| --- | --- |\n| RTO | 15 |\n| Recover an entire site in minutes with orchestrated failover | yes |\n"
    assert markdown_lines(text) == ["Recover an entire site in minutes with orchestrated failover yes"]


def test_layout_tokens_left_by_page_templates_are_dropped():
    text = "split\nwhite-70\ntrue\nbutton\nprimary\nmd\n_self\navn62to4g1\nHYBRID IDENTITY RECOVERY\nSecurity\n"
    assert markdown_lines(text) == ["HYBRID IDENTITY RECOVERY", "Security"]


def test_line_key_ignores_case_spacing_and_punctuation():
    assert line_key("  About  Veeam Software: ") == line_key("about veeam software")


def test_line_on_a_third_of_the_site_is_boilerplate():
    docs = [("product", ["Request a demo", f"Unique copy {i}"]) for i in range(10)]
    keys = boilerplate_keys(docs)
    assert line_key("Request a demo") in keys
    assert line_key("Unique copy 3") not in keys


def test_line_common_within_one_page_type_is_boilerplate_even_if_rare_on_the_site():
    docs = [("product", [f"Product copy {i}"]) for i in range(90)]
    docs += [("blog", ["Similar blog posts", f"Post body {i}"]) for i in range(10)]
    keys = boilerplate_keys(docs)
    assert line_key("Similar blog posts") in keys  # 10% of the site, 100% of the blog


def test_small_groups_do_not_decide_boilerplate():
    docs = [("product", [f"Product copy {i}"]) for i in range(95)]
    docs += [("competitive", ["Why customers switch"]) for _ in range(3)]
    assert line_key("Why customers switch") not in boilerplate_keys(docs)


def test_veeam_blog_keeps_the_article_and_drops_the_page_furniture():
    text = cleaned("veeam", "page-blog-1", "blog")
    assert text.startswith("Microsoft 365 Data Readiness")  # the title leads
    assert "Key takeaways" in text or "key takeaways" in text.lower()
    for furniture in ("Table of Contents", "Watch your inbox", "Stay up to date on the latest tips", "REQUEST A DEMO"):
        assert furniture not in text
    # titles of other posts, from the "similar posts" cards
    assert "Building Microsoft 365 resilience for the AI Era" not in text


def test_cohesity_blog_drops_related_post_cards():
    text = cleaned("cohesity", "page-blog-1", "blog")
    assert "Photon" in text
    for furniture in ("Minimum Viable Company is about trust", "Read now", "Loading", "Last updated"):
        assert furniture not in text


def test_product_page_keeps_short_headlines():
    text = cleaned("rubrik", "page-product-1", "product")
    assert "Data Security & Protection" in text
    assert "Skip to Main Content" not in text


def test_newer_rubrik_template_loses_its_layout_tokens():
    text = cleaned("rubrik", "page-product-2", "product")
    assert "Recover your Multi-IdP Estate" in text
    lines = text.split("\n")
    for token in ("white-70", "button", "primary", "split", "true", "full"):
        assert token not in lines


def test_site_boilerplate_is_removed_from_any_page_type():
    markdown, raw_html, title = doc("cohesity", "page-product-1")
    keys = frozenset({line_key("Meet with us")})
    assert "Meet with us" in clean_document(markdown, raw_html, "product", frozenset(), title)
    assert "Meet with us" not in clean_document(markdown, raw_html, "product", keys, title)

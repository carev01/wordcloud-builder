"""The web UI, driven through its HTTP routes on a small seeded database."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from cwc.db import create_all, make_engine, session_factory
from cwc.discovery.run import start_run
from cwc.models import DocTokens, Document, FetchJob, Run, Stopword, Synonym, Url, Vendor
from web.main import create_app

VENDORS = {"veeam": "data resilience backup", "cohesity": "data security backup", "rubrik": "cyber recovery backup"}


@pytest.fixture
def app(tmp_path):
    import os

    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'web.sqlite3'}"
    engine = make_engine(url)
    if os.environ.get("TEST_DATABASE_URL"):
        from cwc.models import Base

        Base.metadata.drop_all(engine)
    create_all(engine)
    with session_factory(engine)() as s:
        run = start_run(s, "scrape", today=date(2026, 12, 14))
        run.status = "done"
        for slug, text in VENDORS.items():
            vendor = Vendor(slug=slug, name=slug.capitalize(), base_url=f"https://www.{slug}.com", rules_file="x")
            s.add(vendor)
            s.flush()
            for i in range(6):
                page_type = "blog" if i < 2 else "product"
                row = Url(vendor_id=vendor.id, url=f"https://www.{slug}.com/page-{i}", url_norm=f"https://www.{slug}.com/page-{i}",
                          source="sitemap", decision="include", page_type=page_type, first_seen_run=run.id, last_seen_run=run.id,
                          published_at=date(2026, 11, 1) if page_type == "blog" else None)
                s.add(row)
                s.flush()
                doc = Document(url_id=row.id, content_hash=f"{slug}{i}", markdown="# Page\n\nSome copy.", clean_text=f"Clean text {i} about {text}",
                               title=f"{slug} page {i}", word_count=120, lang_detected="en", is_current=True)
                s.add(doc)
                s.flush()
                s.add(DocTokens(document_id=doc.id, segments=f"{text}\nransomware", n_tokens=4, clean_hash=f"{slug}{i}", nlp_version="t"))
                s.add(FetchJob(url_id=row.id, run_id=run.id, state="done", attempts=1))
            excluded = Url(vendor_id=vendor.id, url=f"https://www.{slug}.com/kb1", url_norm=f"https://www.{slug}.com/kb1", source="sitemap",
                           decision="exclude", exclude_reason="kb", first_seen_run=run.id, last_seen_run=run.id)
            s.add(excluded)
        s.commit()
    # Term rows are cached per (database, analysis id). A shared test database is reset between
    # tests and reuses ids, so the cache must not survive a test.
    from cwc import views

    views._rows_cached.cache_clear()
    return create_app(url, count_in_background=False)


@pytest.fixture
def reader(app):
    """What an executive sees: no admin mode."""
    with TestClient(app) as c:
        yield c


@pytest.fixture
def client(app):
    """The operator: admin mode switched on."""
    with TestClient(app) as c:
        assert c.get("/admin", follow_redirects=False).status_code in (302, 303, 307)
        yield c


def db(app):
    return app.state.sessions()


def test_health_and_home(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/", follow_redirects=False).status_code in (302, 307)


# ---- runs: acceptance "start and pause a run from the UI" ------------------------------------


def test_runs_page_lists_runs_and_worker_state(client):
    page = client.get("/runs")
    assert page.status_code == 200
    assert "Start a run" in page.text and "done" in page.text
    assert "worker has not been seen" in page.text.lower()
    assert 'href="/runs"' in page.text and "Admin" in page.text


def test_start_a_run_from_the_ui(client, app):
    response = client.post("/runs", data={"kind": "full", "vendor": ["veeam", "rubrik"], "limit": "5"})
    assert response.status_code == 200
    with db(app) as s:
        run = s.scalar(select(Run).order_by(Run.id.desc()))
        assert (run.kind, run.status) == ("full", "queued")
        assert run.params_json["vendors"] == ["veeam", "rubrik"] and run.params_json["limit"] == 5
    assert "queued" in response.text


def test_pause_resume_and_cancel_from_the_ui(client, app):
    client.post("/runs", data={"kind": "scrape", "vendor": ["veeam"]})
    with db(app) as s:
        run_id = s.scalar(select(func.max(Run.id)))
    assert "paused" in client.post(f"/runs/{run_id}/pause").text
    with db(app) as s:
        assert s.get(Run, run_id).status == "paused"
    client.post(f"/runs/{run_id}/resume")
    with db(app) as s:
        assert s.get(Run, run_id).status == "queued"
    client.post(f"/runs/{run_id}/cancel")
    with db(app) as s:
        assert s.get(Run, run_id).status == "cancelled"


def test_retry_failed_puts_jobs_back_and_requeues_the_run(client, app):
    with db(app) as s:
        run = s.scalar(select(Run).where(Run.kind == "scrape"))
        job = s.scalar(select(FetchJob).where(FetchJob.run_id == run.id))
        job.state, job.last_error = "failed", "HTTP 404"
        s.commit()
        run_id = run.id
    client.post(f"/runs/{run_id}/retry-failed")
    with db(app) as s:
        assert s.get(Run, run_id).status == "queued"
        assert s.scalar(select(func.count()).select_from(FetchJob).where(FetchJob.state == "pending")) == 1


def test_unknown_run_kind_is_rejected_with_a_message(client):
    response = client.post("/runs", data={"kind": "everything"})
    assert response.status_code == 400 and "unknown run kind" in response.text


# ---- urls --------------------------------------------------------------------------------


def test_url_inventory_filters(client):
    page = client.get("/urls", params={"vendor": "veeam", "decision": "exclude"})
    # the table shows the path; the vendor has its own column
    assert ">kb1<" in page.text and ">page-0<" not in page.text and "excluded: kb" in page.text
    page = client.get("/urls", params={"q": "page-3", "vendor": "rubrik"})
    assert ">page-3<" in page.text and ">page-2<" not in page.text and "1 pages" in page.text


def test_url_detail_shows_the_cleaned_text(client, app):
    with db(app) as s:
        url_id = s.scalar(select(Url.id).where(Url.url == "https://www.veeam.com/page-0"))
    page = client.get(f"/urls/{url_id}")
    assert "Clean text 0 about data resilience backup" in page.text


def test_manual_override_and_clearing_it(client, app):
    with db(app) as s:
        url_id = s.scalar(select(Url.id).where(Url.url == "https://www.veeam.com/kb1"))
    client.post(f"/urls/{url_id}/decision", data={"decision": "include"})
    with db(app) as s:
        row = s.get(Url, url_id)
        assert (row.decision, row.manual_override, row.exclude_reason) == ("include", True, None)
    client.post(f"/urls/{url_id}/decision", data={"decision": "exclude"})
    with db(app) as s:
        row = s.get(Url, url_id)
        assert (row.decision, row.manual_override, row.exclude_reason) == ("exclude", True, "manual")


def test_scrape_again_requests_a_run_for_that_url_only(client, app):
    with db(app) as s:
        url_id = s.scalar(select(Url.id).where(Url.url == "https://www.cohesity.com/page-1"))
    client.post(f"/urls/{url_id}/rescrape")
    with db(app) as s:
        run = s.scalar(select(Run).order_by(Run.id.desc()))
        assert (run.kind, run.status, run.params_json["url_ids"], run.params_json["force"]) == ("scrape", "queued", [url_id], True)
        assert run.params_json["vendors"] == ["cohesity"]


# ---- word clouds: acceptance "export PNG and PDF of the three word clouds" ---------------------


def test_cloud_screen_shows_three_clouds_with_their_terms(reader):
    client = reader
    assert client.get("/clouds").status_code == 200
    panel = client.get("/clouds/panel")
    assert panel.status_code == 200
    for name in ("Veeam", "Cohesity", "Rubrik"):
        assert name in panel.text
    assert panel.text.count("<svg") == 3
    assert "resilience" in panel.text and "ransomware" in panel.text


def test_cloud_png_svg_and_pdf_exports(client):
    png = client.get("/clouds/veeam.png")
    assert png.headers["content-type"] == "image/png" and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert "attachment" in client.get("/clouds/veeam.png", params={"download": 1}).headers["content-disposition"]
    svg = client.get("/clouds/rubrik.svg")
    assert svg.headers["content-type"].startswith("image/svg+xml") and "cyber" in svg.text
    pdf = client.get("/clouds/export.pdf")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content[:5] == b"%PDF-" and len(pdf.content) > 20_000


def test_page_type_and_view_filters_change_the_cloud(client):
    words = client.get("/clouds/panel", params={"view": "words", "top": 50})
    assert "data resilience" not in words.text
    phrases = client.get("/clouds/panel", params={"view": "phrases", "top": 50})
    assert "data resilience" in phrases.text
    blog_only = client.get("/clouds/panel", params={"scope": "blog"})
    assert "2 pages" in blog_only.text
    custom = client.get("/clouds/panel", params={"scope": "custom", "type": ["product"]})
    assert "4 pages" in custom.text


def test_hiding_a_term_from_the_cloud(client, app):
    assert "ransomware" in client.get("/clouds/panel").text
    response = client.post("/stopwords", data={"term": "ransomware", "scope": "global"})
    assert response.status_code == 200
    with db(app) as s:
        assert s.scalar(select(Stopword.term)) == "ransomware"
    assert ">ransomware<" not in client.get("/clouds/panel").text


def test_hiding_a_term_recounts_without_requesting_or_scraping_anything(client, app):
    """Phase 5 acceptance: changing stopwords recomputes without scraping."""
    with db(app) as s:
        runs_before = s.scalar(select(func.count()).select_from(Run))
        jobs_before = s.scalar(select(func.count()).select_from(FetchJob))
        tokens_before = s.scalar(select(func.max(DocTokens.clean_hash)))
    client.post("/stopwords", data={"term": "backup", "scope": "global"})
    assert ">backup<" not in client.get("/clouds/panel").text
    with db(app) as s:
        assert s.scalar(select(func.count()).select_from(Run)) == runs_before
        assert s.scalar(select(func.count()).select_from(FetchJob)) == jobs_before
        assert s.scalar(select(func.max(DocTokens.clean_hash))) == tokens_before


def test_run_can_be_asked_to_scrape_everything_again(client, app):
    client.post("/runs", data={"kind": "scrape", "vendor": ["veeam"], "force": "1"})
    with db(app) as s:
        assert s.scalar(select(Run).order_by(Run.id.desc())).params_json["force"] is True


def test_pages_removed_from_the_site_can_be_listed_and_are_not_counted(client, app):
    from cwc.models import utcnow

    with db(app) as s:
        row = s.scalar(select(Url).where(Url.url == "https://www.veeam.com/page-5"))
        row.removed_at = utcnow()
        s.commit()
    page = client.get("/urls", params={"on_site": "removed", "decision": "", "has_document": ""})
    assert ">page-5<" in page.text and "1 pages" in page.text and "no longer on the site" in page.text
    assert "5 pages" in client.get("/clouds/panel").text  # Veeam had 6


def test_term_drawer_compares_vendors_and_lists_pages_by_title(client, reader):
    panel = reader.get("/terms/panel", params={"vendor": "veeam", "term": "data resilience"})
    assert "data resilience" in panel.text
    assert "veeam page 0" in panel.text and "https://www.veeam.com/page-0" in panel.text  # title shown, link to the page
    for name in ("Veeam", "Cohesity", "Rubrik"):
        assert name in panel.text
    assert "Hide term" not in panel.text  # tuning is not for readers
    assert "Hide term" in client.get("/terms/panel", params={"vendor": "veeam", "term": "data resilience"}).text


def test_term_drawer_lists_the_phrases_a_word_is_paired_in_for_each_vendor(reader):
    panel = reader.get("/terms/panel", params={"vendor": "veeam", "term": "resilience"}).text
    assert "Usually paired as" in panel
    assert 'data-term="data resilience"' in panel  # a pairing opens its own details
    assert 'data-vendor="veeam"' in panel


def test_every_reader_screen_has_a_term_search(reader):
    for path in ("/clouds", "/summary", "/urls"):
        assert 'id="term-search"' in reader.get(path).text, path


def test_a_searched_term_is_found_whatever_its_case_and_without_naming_a_vendor(reader):
    panel = reader.get("/terms/panel", params={"term": "  Data   Resilience "})
    assert panel.status_code == 200
    assert '<h2 class="term">data resilience</h2>' in panel.text
    assert "veeam page 0" in panel.text


def test_a_searched_phrase_shows_its_numbers_even_when_the_screen_shows_single_words(reader):
    panel = reader.get("/terms/panel", params={"term": "data resilience", "view": "words"}).text
    assert "veeam page 0" in panel
    assert panel.count("not used") == 2  # Cohesity and Rubrik; Veeam has numbers


def test_a_searched_term_nobody_uses_says_so(reader):
    panel = reader.get("/terms/panel", params={"term": "quantum blockchain"}).text
    assert "No vendor uses" in panel and "not used" not in panel


# ---- reader and admin ------------------------------------------------------------------------


def test_reader_sees_three_screens_and_no_operations(reader):
    page = reader.get("/clouds")
    assert page.status_code == 200
    assert 'href="/runs"' not in page.text and "Hide" not in page.text
    for label in ("Word clouds", "Summary", "Pages"):
        assert label in page.text


def test_reader_cannot_operate(reader, app):
    assert reader.get("/runs").status_code == 403
    assert reader.post("/runs", data={"kind": "full"}).status_code == 403
    assert reader.post("/stopwords", data={"term": "backup", "scope": "global"}).status_code == 403
    with db(app) as s:
        url_id = s.scalar(select(Url.id).limit(1))
        runs = s.scalar(select(func.count()).select_from(Run))
    assert reader.post(f"/urls/{url_id}/decision", data={"decision": "exclude"}).status_code == 403
    assert reader.post(f"/urls/{url_id}/rescrape").status_code == 403
    with db(app) as s:
        assert s.scalar(select(func.count()).select_from(Run)) == runs


def test_admin_mode_can_be_left(client):
    assert 'href="/runs"' in client.get("/clouds").text
    client.get("/admin/leave")
    assert 'href="/runs"' not in client.get("/clouds").text


def test_reader_pages_screen_lists_only_pages_that_are_counted(reader):
    page = reader.get("/urls")
    assert "veeam page 0" in page.text  # by title
    assert ">kb1<" not in page.text and "excluded" not in page.text
    assert "18 pages" in page.text


def test_one_vendor_can_be_shown_on_its_own(reader):
    panel = reader.get("/clouds/panel", params={"focus": "rubrik"})
    assert panel.text.count("<svg") == 1 and "cyber recovery" in panel.text
    assert "All vendors" in panel.text
    for other in ("veeam", "cohesity"):
        assert f"focus={other}" in panel.text  # switch to another vendor
    overview = reader.get("/clouds/panel")
    assert "focus=rubrik" in overview.text  # the vendor name and the expand control lead there


def test_vendor_still_being_collected_is_not_shown_as_an_empty_cloud(reader, app):
    with db(app) as s:
        vendor = Vendor(slug="commvault", name="Commvault", base_url="https://www.commvault.com", rules_file="x")
        s.add(vendor)
        s.flush()
        s.add(Url(vendor_id=vendor.id, url="https://www.commvault.com/a", url_norm="https://www.commvault.com/a", source="sitemap",
                  decision="include", page_type="product", first_seen_run=1, last_seen_run=1))
        s.commit()
    panel = reader.get("/clouds/panel")
    assert "Commvault" not in panel.text and panel.text.count("<svg") == 3
    assert "Commvault" not in reader.get("/summary/panel").text
    assert "3 vendors" in reader.get("/clouds").text


def test_scope_presets_choose_page_types(reader):
    assert "4 pages" in reader.get("/clouds/panel", params={"scope": "products"}).text
    assert "6 pages" in reader.get("/clouds/panel", params={"scope": "all"}).text


def test_product_names_can_be_shown_by_readers(reader, app):
    with db(app) as s:
        doc_id = s.scalar(select(DocTokens.document_id).limit(1))
        for tokens in s.scalars(select(DocTokens)):
            tokens.segments += "\n^Veeam_Data_Platform"
            tokens.clean_hash += "x"
        s.commit()
    assert "Veeam Data Platform" not in reader.get("/clouds/panel").text
    assert "Veeam Data Platform" in reader.get("/clouds/panel", params={"names": 1}).text


def test_adding_a_synonym_requests_a_new_analysis(client, app):
    client.post("/synonyms", data={"variant": "cyber recovery", "canonical": "cyber resilience"})
    with db(app) as s:
        assert s.scalar(select(Synonym.canonical)) == "cyber resilience"
        run = s.scalar(select(Run).order_by(Run.id.desc()))
        assert (run.kind, run.status) == ("analyze", "queued")


def test_counting_in_the_background_shows_a_waiting_state_then_the_clouds(tmp_path, app):
    background = create_app(str(app.state.database_url), count_in_background=True)
    with TestClient(background) as c:
        first = c.get("/clouds/panel")
        assert first.status_code == 200
        for _ in range(100):
            panel = c.get("/clouds/panel")
            if "<svg" in panel.text:
                break
            assert "Counting" in panel.text and "every" in panel.text  # keeps polling
            import time

            time.sleep(0.1)
        assert panel.text.count("<svg") == 3


# ---- summary: acceptance "export the summary table as CSV" -----------------------------------


def test_summary_page_has_a_table_per_vendor(client):
    page = client.get("/summary")
    assert page.status_code == 200
    panel = client.get("/summary/panel")
    for name in ("Veeam", "Cohesity", "Rubrik"):
        assert name in panel.text
    assert "blog posts" in panel.text.lower() and "Sets Veeam apart" in panel.text and "Most used terms" in panel.text


def test_summary_csv_and_xlsx_exports(client):
    csv_file = client.get("/summary/export.csv")
    assert csv_file.headers["content-type"].startswith("text/csv")
    assert "attachment" in csv_file.headers["content-disposition"]
    lines = csv_file.text.splitlines()
    assert lines[0] == "vendor,section,item,value,pages"
    assert any(line.startswith("Veeam,totals,pages,6") for line in lines)
    assert any("top terms" in line and "backup" in line for line in lines)
    xlsx = client.get("/summary/export.xlsx")
    assert xlsx.content[:2] == b"PK"


@pytest.fixture
def published(app):
    """The instance published outside the LAN: reader screens only, admin mode cannot be entered."""
    public = create_app(app.state.database_url, count_in_background=False, reader_only=True,
                        frame_ancestors="https://contoso.sharepoint.com")
    with TestClient(public) as c:
        yield c


def test_published_instance_has_no_admin_mode(published):
    assert published.get("/admin", follow_redirects=False).status_code == 404
    published.cookies.set("cwc_admin", "1")  # a cookie brought from the LAN instance changes nothing
    assert published.get("/runs").status_code == 404
    assert published.post("/runs", data={"kind": "full"}).status_code == 404
    assert published.post("/stopwords", data={"term": "backup", "scope": "global"}).status_code == 404
    page = published.get("/clouds")
    assert page.status_code == 200
    assert 'href="/runs"' not in page.text and 'href="/admin"' not in page.text


def test_published_instance_serves_the_reader_screens(published):
    for path in ("/clouds", "/clouds/panel", "/summary", "/urls", "/terms/panel?vendor=veeam&term=backup", "/healthz"):
        assert published.get(path).status_code == 200, path


def test_published_instance_may_only_be_framed_by_the_named_site(published, reader):
    assert published.get("/clouds").headers["content-security-policy"] == "frame-ancestors 'self' https://contoso.sharepoint.com"
    assert "content-security-policy" not in reader.get("/clouds").headers

"""Counting, layers, mixed view and distinctive terms, on small hand-made corpora."""

import pytest
from conftest import make_test_engine

from cwc.analysis import (
    AnalysisConfig, Doc, Stoplists, count_terms, distinctive, drop_subsumed, mixed_view, pairings, prune_analyses, rate_changes,
    run_analysis, slice_terms,
)
from cwc.db import session_factory

STOP = Stoplists(
    english={"december", "monday"},
    web={"learn", "webinar", "demo"},
    marketing={"platform", "solution", "customer"},
    brands={"veeam": {"veeam", "kasten"}, "rubrik": {"rubrik"}, "cohesity": {"cohesity"}},
    persons={"bipul", "sinha"},
)
ALL_LAYERS = AnalysisConfig()


def d(vendor, page_type, *segments, doc_id=None):
    return Doc(doc_id or id(segments), vendor, page_type, [s.split() for s in segments])


def table(docs, config=ALL_LAYERS):
    return {(r.vendor, r.page_type, r.term): r for r in count_terms(docs, STOP, config)}


def test_unigram_tf_df_and_per_10k():
    docs = [d("veeam", "product", "ransomware recovery", "ransomware"), d("veeam", "product", "backup")]
    rows = table(docs)
    r = rows[("veeam", "product", "ransomware")]
    assert (r.n, r.tf, r.df) == (1, 2, 1)
    assert r.tf_per_10k == pytest.approx(2 / 4 * 10_000)


def test_tf_capped_counts_at_most_five_per_page():
    docs = [d("veeam", "blog", *["ransomware"] * 9), d("veeam", "blog", "ransomware")]
    r = table(docs)[("veeam", "blog", "ransomware")]
    assert (r.tf, r.tf_capped, r.df) == (10, 6, 2)


def test_ngrams_need_three_pages_within_the_vendor():
    docs = [d("veeam", "product", "data resilience") for _ in range(2)] + [d("veeam", "blog", "cyber recovery") for _ in range(3)]
    rows = table(docs)
    assert ("veeam", "product", "data resilience") not in rows
    assert rows[("veeam", "blog", "cyber recovery")].n == 2


def test_trigrams_are_counted():
    docs = [d("rubrik", "product", "zero trust data security") for _ in range(3)]
    rows = table(docs)
    assert rows[("rubrik", "product", "zero trust data")].n == 3
    assert rows[("rubrik", "product", "trust data security")].tf == 3


def test_ngrams_do_not_cross_segments():
    docs = [d("veeam", "product", "data", "resilience") for _ in range(3)]
    assert ("veeam", "product", "data resilience") not in table(docs)


def test_always_on_english_list_drops_months():
    assert ("veeam", "blog", "december") not in table([d("veeam", "blog", "december ransomware")])


def test_marketing_word_is_dropped_alone_but_kept_inside_a_phrase():
    docs = [d("veeam", "product", "data platform") for _ in range(3)]
    rows = table(docs)
    assert ("veeam", "product", "platform") not in rows
    assert ("veeam", "product", "data platform") in rows
    shown = table(docs, AnalysisConfig(layers=frozenset({"web", "brands", "persons"})))
    assert ("veeam", "product", "platform") in shown


def test_web_word_at_the_edge_drops_the_phrase():
    docs = [d("veeam", "product", "demo ransomware recovery") for _ in range(3)]
    rows = table(docs)
    assert ("veeam", "product", "demo ransomware") not in rows
    assert ("veeam", "product", "ransomware recovery") in rows


def test_own_brand_is_hidden_and_competitor_names_are_not():
    docs = [d("veeam", "product", "veeam backup", "rubrik alternative") for _ in range(3)]
    rows = table(docs)
    assert ("veeam", "product", "veeam") not in rows and ("veeam", "product", "veeam backup") not in rows
    assert ("veeam", "product", "rubrik") in rows
    shown = table(docs, AnalysisConfig(layers=frozenset({"web", "marketing", "persons"})))
    assert ("veeam", "product", "veeam") in shown and ("veeam", "product", "veeam backup") in shown


def test_person_names_are_hidden_by_their_layer():
    docs = [d("veeam", "press", "~anand ~eswaran CEO") for _ in range(3)]
    rows = table(docs)
    assert ("veeam", "press", "anand") not in rows and ("veeam", "press", "CEO") in rows
    shown = table(docs, AnalysisConfig(layers=frozenset({"web", "marketing", "brands"})))
    assert ("veeam", "press", "anand eswaran") in shown


def test_product_name_is_hidden_as_a_unit_and_shown_as_a_unit():
    docs = [d("veeam", "product", "^Veeam_Backup_&_Replication job", "data replication") for _ in range(3)]
    rows = table(docs)
    assert not any("Backup & Replication" in term for (_, _, term) in rows)
    assert ("veeam", "product", "replication") in rows and rows[("veeam", "product", "replication")].tf == 3
    shown = table(docs, AnalysisConfig(layers=frozenset({"web", "marketing", "persons"})))
    name = shown[("veeam", "product", "Veeam Backup & Replication")]
    assert (name.n, name.tf) == (1, 3)


def test_listed_names_are_hidden_even_when_the_tagger_missed_them():
    docs = [d("rubrik", "press", "bipul sinha co-founder", "identity") for _ in range(3)]
    rows = table(docs)
    assert ("rubrik", "press", "bipul") not in rows and ("rubrik", "press", "bipul sinha") not in rows
    assert ("rubrik", "press", "identity") in rows


def test_phrase_fragments_of_a_longer_phrase_are_dropped_from_the_phrase_view():
    docs = [d("rubrik", "product", "zero trust data security") for _ in range(10)] + [d("rubrik", "product", "data security") for _ in range(10)]
    terms = {k: v for k, v in slice_terms(count_terms(docs, STOP, ALL_LAYERS), "rubrik").items() if v.n > 1}
    assert "trust data" in terms  # counted, because it does occur
    shown = drop_subsumed(terms)
    assert "trust data" not in shown and "zero trust" not in shown  # always inside a longer phrase
    assert "zero trust data" in shown or "trust data security" in shown
    assert "data security" in shown  # half its occurrences stand alone


def test_joined_synonym_terms_are_shown_with_spaces():
    assert ("veeam", "product", "Microsoft 365") in table([d("veeam", "product", "Microsoft_365 backup")])


def test_page_type_filter_limits_the_documents():
    docs = [d("veeam", "press", "funding"), d("veeam", "blog", "ransomware")]
    rows = table(docs, AnalysisConfig(page_types=frozenset({"blog"})))
    assert ("veeam", "blog", "ransomware") in rows and ("veeam", "press", "funding") not in rows


def test_slice_adds_page_types_together():
    docs = [d("veeam", "press", "ransomware"), d("veeam", "blog", "ransomware ransomware")]
    terms = slice_terms(count_terms(docs, STOP, ALL_LAYERS), "veeam")
    assert (terms["ransomware"].tf, terms["ransomware"].df) == (3, 2)
    only_blog = slice_terms(count_terms(docs, STOP, ALL_LAYERS), "veeam", page_types={"blog"})
    assert only_blog["ransomware"].tf == 2


def test_pairings_list_the_phrases_a_word_is_part_of_with_their_share_of_its_uses():
    docs = [d("veeam", "product", "cyber resilience", "data resilience", "cyber resilience plan", "resilience") for _ in range(3)]
    docs += [d("rubrik", "product", "resilience") for _ in range(3)]
    rows = count_terms(docs, STOP, ALL_LAYERS)
    found = pairings(slice_terms(rows, "veeam"), "resilience")
    assert [(p.phrase, p.pages, round(p.share, 2)) for p in found] == [
        ("cyber resilience", 3, 0.5), ("data resilience", 3, 0.25), ("resilience plan", 3, 0.25)]
    assert pairings(slice_terms(rows, "rubrik"), "resilience") == []  # only ever on its own
    assert pairings(slice_terms(rows, "rubrik"), "zero trust") == []  # not used at all


def test_pairings_of_a_phrase_are_the_longer_phrases_around_it():
    docs = [d("veeam", "product", "cyber resilience plan", "presilience cyber resilience") for _ in range(3)]
    found = pairings(slice_terms(count_terms(docs, STOP, ALL_LAYERS), "veeam"), "cyber resilience")
    assert [p.phrase for p in found] == ["cyber resilience plan", "presilience cyber resilience"]
    words = pairings(slice_terms(count_terms(docs, STOP, ALL_LAYERS), "veeam"), "resilience")
    assert "presilience cyber" not in [p.phrase for p in words]  # whole words only


def test_mixed_view_gives_each_occurrence_to_one_term_only():
    docs = [d("cohesity", "product", "cyber resilience", "cyber resilience", "cyber", "resilience plan") for _ in range(5)]
    terms = slice_terms(count_terms(docs, STOP, ALL_LAYERS), "cohesity")
    assert terms["cyber"].tf == 15 and terms["cyber resilience"].tf == 10
    mixed = mixed_view(terms)
    assert mixed["cyber resilience"].tf == 10
    assert mixed["cyber"].tf == 5  # only the occurrences outside the phrase remain
    assert "resilience" not in mixed  # every occurrence belongs to a phrase
    assert sum(t.tf for t in mixed.values()) == 5 * 4  # 4 terms per page, nothing counted twice


def test_mixed_view_keeps_a_common_word_that_also_appears_in_many_phrases():
    """"data" must not vanish because it sits in dozens of phrases (the first real run lost it)."""
    docs = [d("veeam", "product", "data protection", "data security", "data resilience", "data", "data", "data") for _ in range(5)]
    mixed = mixed_view(slice_terms(count_terms(docs, STOP, ALL_LAYERS), "veeam"))
    assert mixed["data"].tf == 15 and mixed["data protection"].tf == 5


def test_mixed_view_prefers_the_longest_strong_phrase():
    docs = [d("rubrik", "product", "zero trust data security") for _ in range(4)]
    mixed = mixed_view(slice_terms(count_terms(docs, STOP, ALL_LAYERS), "rubrik"))
    assert mixed["zero trust data"].tf == 4 and mixed["security"].tf == 4
    assert "zero trust" not in mixed and "zero" not in mixed


def test_rare_phrase_does_not_take_occurrences_from_a_common_word():
    docs = [d("veeam", "product", "backup window") for _ in range(3)] + [d("veeam", "product", *["backup"] * 5, "window", "window", "window", "window") for _ in range(20)]
    mixed = mixed_view(slice_terms(count_terms(docs, STOP, ALL_LAYERS), "veeam"))
    assert "backup window" not in mixed  # 3 of 83 "window": not a strong phrase
    assert mixed["backup"].tf == 103


def test_distinctive_terms_rank_what_one_vendor_says_and_the_others_do_not():
    docs = []
    for i in range(20):
        docs.append(d("veeam", "product", "data resilience backup", doc_id=f"v{i}"))
        docs.append(d("rubrik", "product", "cyber recovery backup", doc_id=f"r{i}"))
        docs.append(d("cohesity", "product", "data security backup", doc_id=f"c{i}"))
    rows = count_terms(docs, STOP, ALL_LAYERS)
    top = [term for term, _ in distinctive(rows, "veeam", top=3)]
    assert top[0] in ("resilience", "data resilience")
    assert "backup" not in top


def test_run_analysis_stores_counts_and_reuses_them_for_the_same_settings(tmp_path):
    from cwc.models import Analysis, DocTokens, Document, TermCount, Url, Vendor
    from cwc.discovery.run import start_run
    from sqlalchemy import func, select

    with session_factory(make_test_engine(tmp_path))() as s:
        run = start_run(s, "analyze")
        vendor = Vendor(slug="veeam", name="Veeam", base_url="https://www.veeam.com", rules_file="x")
        s.add(vendor)
        s.flush()
        for i in range(3):
            url = Url(vendor_id=vendor.id, url=f"https://www.veeam.com/p{i}", url_norm=f"https://www.veeam.com/p{i}",
                      source="sitemap", decision="include", page_type="product", first_seen_run=run.id, last_seen_run=run.id)
            s.add(url)
            s.flush()
            doc = Document(url_id=url.id, content_hash=str(i), markdown="x", lang_detected="en", is_current=True)
            s.add(doc)
            s.flush()
            s.add(DocTokens(document_id=doc.id, segments="data resilience\nransomware", n_tokens=3, clean_hash="h", nlp_version="t"))
        s.commit()
        first = run_analysis(s, run, STOP, ALL_LAYERS)
        again = run_analysis(s, run, STOP, ALL_LAYERS)
        assert first.id == again.id
        assert s.scalar(select(func.count()).select_from(Analysis)) == 1
        row = s.scalar(select(TermCount).where(TermCount.analysis_id == first.id, TermCount.term == "data resilience"))
        assert (row.n, row.tf, row.df, row.tf_capped, row.tf_mixed) == (2, 3, 3, 3, 3)
        other = run_analysis(s, run, STOP, AnalysisConfig(layers=frozenset({"web"})))
        assert other.id != first.id


# ---- press window ---------------------------------------------------------------------------


_open_sessions = []


@pytest.fixture(autouse=True)
def _close_sessions():
    """An open session holds locks on PostgreSQL and blocks the next test's schema reset."""
    yield
    while _open_sessions:
        _open_sessions.pop().close()


def corpus(tmp_path, entries):
    """entries: (page_type, published_at or None). Returns (session, run)."""
    from datetime import date

    from cwc.discovery.run import start_run
    from cwc.models import DocTokens, Document, Url, Vendor

    s = session_factory(make_test_engine(tmp_path))()
    _open_sessions.append(s)
    run = start_run(s, "analyze", today=date(2026, 12, 14))
    vendor = Vendor(slug="veeam", name="Veeam", base_url="https://www.veeam.com", rules_file="x")
    s.add(vendor)
    s.flush()
    for i, (page_type, published) in enumerate(entries):
        url = Url(vendor_id=vendor.id, url=f"https://www.veeam.com/{i}", url_norm=f"https://www.veeam.com/{i}", source="sitemap",
                  decision="include", page_type=page_type, published_at=published, first_seen_run=run.id, last_seen_run=run.id)
        s.add(url)
        s.flush()
        doc = Document(url_id=url.id, content_hash=str(i), markdown="x", lang_detected="en", is_current=True)
        s.add(doc)
        s.flush()
        s.add(DocTokens(document_id=doc.id, segments=f"term{i}", n_tokens=1, clean_hash=str(i), nlp_version="t"))
    s.commit()
    return s, run


def counted_terms(session, run, config):
    from cwc.analysis import load_docs

    return sorted(seg[0] for doc in load_docs(session, run, config)[0] for seg in doc.segments)


def test_press_releases_older_than_the_window_are_left_out_by_default(tmp_path):
    from datetime import date

    session, run = corpus(tmp_path, [("press", date(2026, 11, 1)), ("press", date(2021, 8, 10)), ("press", None), ("product", None)])
    assert counted_terms(session, run, AnalysisConfig()) == ["term0", "term3"]  # recent press + product


def test_press_history_can_be_switched_back_on(tmp_path):
    from datetime import date

    session, run = corpus(tmp_path, [("press", date(2026, 11, 1)), ("press", date(2021, 8, 10)), ("press", None)])
    everything = AnalysisConfig(recent_only=frozenset())
    assert counted_terms(session, run, everything) == ["term0", "term1", "term2"]
    assert AnalysisConfig().as_json() != everything.as_json()  # a different analysis, cached separately


# ---- keeping the table of analyses small, and comparing collections ----------------------------


def test_old_analyses_are_pruned_but_run_snapshots_are_kept(tmp_path):
    from sqlalchemy import func, select

    from cwc.models import Analysis, TermCount

    session, run = corpus(tmp_path, [("product", None)] * 3)
    snapshot = run_analysis(session, run, STOP, AnalysisConfig(), snapshot_run_id=run.id)
    others = []
    for i in range(5):
        extra = Stoplists(english={f"word{i}"}, web=STOP.web, marketing=STOP.marketing, brands=STOP.brands)
        others.append(run_analysis(session, run, extra, AnalysisConfig()).id)
    removed = prune_analyses(session, keep_recent=2, keep_snapshots=6)
    session.commit()
    remaining = set(session.scalars(select(Analysis.id)))
    assert removed == 3 and remaining == {snapshot.id, *others[-2:]}
    assert session.scalar(select(func.count()).select_from(TermCount).where(TermCount.analysis_id.not_in(remaining))) == 0


def test_counting_the_same_settings_again_marks_the_existing_analysis_as_the_snapshot(tmp_path):
    session, run = corpus(tmp_path, [("product", None)] * 3)
    first = run_analysis(session, run, STOP, AnalysisConfig())
    again = run_analysis(session, run, STOP, AnalysisConfig(), snapshot_run_id=run.id)
    assert again.id == first.id and again.config_json["snapshot_of_run"] == run.id


def test_rate_changes_between_two_collections():
    before = [d("veeam", "product", "backup availability") for _ in range(10)]
    after = [d("veeam", "product", "backup resilience AI") for _ in range(10)]
    changes = rate_changes(count_terms(before, STOP, ALL_LAYERS), count_terms(after, STOP, ALL_LAYERS), "veeam", top=5)
    rising = [term for term, _old, _new in changes.rising]
    falling = [term for term, _old, _new in changes.falling]
    assert "resilience" in rising and "AI" in rising and "availability" in falling
    assert "backup" not in rising  # said as often as before, relative to the rest
    term, old, new = next(c for c in changes.falling if c[0] == "availability")
    assert old > 0 and new == 0


def test_rate_changes_ignore_small_movements():
    before = [d("veeam", "product", "backup recovery cloud") for _ in range(10)]
    after = before + [d("veeam", "product", "backup recovery")]
    changes = rate_changes(count_terms(before, STOP, ALL_LAYERS), count_terms(after, STOP, ALL_LAYERS), "veeam")
    assert changes.rising == [] and changes.falling == []


def test_rate_changes_are_empty_for_a_vendor_that_was_not_collected_before():
    before = [d("cohesity", "product", "backup recovery") for _ in range(5)]
    after = before + [d("veeam", "product", "backup resilience") for _ in range(5)]
    changes = rate_changes(count_terms(before, STOP, ALL_LAYERS), count_terms(after, STOP, ALL_LAYERS), "veeam")
    assert changes.rising == [] and changes.falling == []


def test_a_recount_of_the_same_collection_is_not_compared_with_itself(tmp_path):
    from sqlalchemy import select

    from cwc.models import DocTokens
    from cwc.views import CloudQuery, collection_changes

    session, run = corpus(tmp_path, [("product", None)] * 3)
    run_analysis(session, run, STOP, AnalysisConfig(), snapshot_run_id=run.id)
    tokens = session.scalars(select(DocTokens)).first()  # the same pages, tokenized again after a list change
    tokens.segments, tokens.clean_hash = "renamed", "re-tokenized"
    session.commit()
    run_analysis(session, run, STOP, AnalysisConfig(), snapshot_run_id=run.id + 1)
    assert collection_changes(session, CloudQuery()) is None


def test_a_vendor_whose_terms_did_not_move_has_no_change_note(tmp_path):
    from datetime import date

    from sqlalchemy import select

    from cwc.discovery.run import start_run
    from cwc.models import DocTokens
    from cwc.views import CloudQuery, collection_changes

    session, run = corpus(tmp_path, [("product", None)] * 3)
    run_analysis(session, run, STOP, AnalysisConfig(), snapshot_run_id=run.id)
    later = start_run(session, "analyze", today=date(2026, 12, 15))
    session.scalars(select(DocTokens)).first().clean_hash = "fetched again, same words"
    session.commit()
    run_analysis(session, later, STOP, AnalysisConfig(), snapshot_run_id=later.id)
    _since, moved = collection_changes(session, CloudQuery())
    assert "veeam" not in moved


def test_collections_counted_under_different_rules_are_not_compared(tmp_path):
    """A new synonym ("cleanroom" counted as "clean room") is a change of ours, not of the vendor's messaging."""
    from datetime import date

    from sqlalchemy import select

    from cwc.discovery.run import start_run
    from cwc.models import DocTokens
    from cwc.views import CloudQuery, collection_changes

    session, run = corpus(tmp_path, [("product", None)] * 3)
    run_analysis(session, run, STOP, AnalysisConfig(), snapshot_run_id=run.id)
    later = start_run(session, "analyze", today=date(2026, 12, 15))
    for tokens in session.scalars(select(DocTokens)):
        tokens.segments, tokens.clean_hash, tokens.nlp_version = "clean room", tokens.clean_hash + "v2", "new-synonyms"
    session.commit()
    run_analysis(session, later, STOP, AnalysisConfig(), snapshot_run_id=later.id)
    assert collection_changes(session, CloudQuery()) is None

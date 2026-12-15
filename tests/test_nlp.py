"""Normalization and tokenization. Loads the small spaCy model once."""

import pytest

from cwc.nlp import ProductNames, Synonyms, detect_language, load_nlp, tokenize

SYN = Synonyms(
    {
        "AI": ["artificial intelligence"],
        "Microsoft 365": ["m365", "office 365", "o365", "microsoft365"],
        "cyber resilience": ["cyber-resilience", "cyberresilience"],
        "SaaS": ["saas", "software as a service"],
    }
)


@pytest.fixture(scope="module")
def nlp():
    return load_nlp()


def flat(segments):
    return [t for seg in segments for t in seg]


def test_synonyms_map_variants_to_one_term():
    assert SYN.apply("Artificial Intelligence and artificial intelligence") == "AI and AI"
    assert SYN.apply("Protect M365, Office 365 and Microsoft 365.") == "Protect Microsoft_365, Microsoft_365 and Microsoft_365."
    assert SYN.apply("cyber-resilience") == "cyber resilience"
    assert SYN.apply("Unlike saasification") == "Unlike saasification"  # whole words only


def test_nouns_and_adjectives_are_kept_and_lemmatized(nlp):
    tokens = flat(tokenize(nlp, "Immutable backups protect your critical workloads quickly.", SYN))
    assert tokens == ["immutable", "backup", "critical", "workload"]


def test_acronyms_keep_their_case_and_lose_a_plural_s(nlp):
    tokens = flat(tokenize(nlp, "AI agents call APIs for VMs in SaaS and M365 environments.", SYN))
    assert "AI" in tokens and "API" in tokens and "VM" in tokens and "SaaS" in tokens
    assert "Microsoft_365" in tokens
    assert "ai" not in tokens and "apis" not in tokens


def test_numbers_urls_and_emails_are_dropped(nlp):
    tokens = flat(tokenize(nlp, "Over 550,000 customers in 2026 visit https://www.veeam.com or mail press@veeam.com for 99.9% uptime.", SYN))
    assert "customer" in tokens and "uptime" in tokens
    assert not any(any(ch.isdigit() for ch in t) or "veeam.com" in t for t in tokens)


def test_a_stopword_breaks_the_segment_so_ngrams_do_not_span_it(nlp):
    segments = tokenize(nlp, "Backup and recovery for hybrid cloud environments", SYN)
    assert ["backup"] in segments
    assert ["hybrid", "cloud", "environment"] in segments


def test_hyphenated_compounds_stay_in_one_segment(nlp):
    segments = tokenize(nlp, "Zero-trust architecture stops ransomware.", SYN)
    assert any(seg[:2] == ["zero", "trust"] or seg[:1] == ["zero-trust"] for seg in segments)


def test_person_names_are_marked(nlp):
    tokens = flat(tokenize(nlp, "“Resilience matters,” said Anand Eswaran, CEO of Veeam, in Seattle.", SYN))
    assert "~anand" in tokens and "~eswaran" in tokens
    assert "CEO" in tokens


def test_each_line_is_its_own_segment(nlp):
    segments = tokenize(nlp, "Data security\nPlatform overview", SYN)
    assert ["data", "security"] in segments and ["platform", "overview"] in segments


def test_language_detection():
    english = "Protect and recover your data across hybrid cloud environments with immutable backups and fast recovery."
    german = "Schützen Sie Ihre Daten in hybriden Cloud-Umgebungen mit unveränderlichen Backups und schneller Wiederherstellung."
    assert detect_language(english)[0] == "en" and detect_language(english)[1] > 0.9
    assert detect_language(german)[0] == "de"
    assert detect_language("")[0] is None


def test_superlatives_and_comparatives_keep_their_form(nlp):
    """The lemmatizer turns "best practices" into "good practice" and "latest" into "late"."""
    tokens = flat(tokenize(nlp, "Follow best practices with the latest immutable backups for faster recovery.", SYN))
    assert "best" in tokens and "practice" in tokens and "latest" in tokens
    assert "good" not in tokens and "late" not in tokens


PRODUCTS = ProductNames(["Veeam Backup & Replication", "Veeam Data Platform", "Veeam Data Platform Premium", "Veeam Software"])


def test_a_product_name_is_one_brand_term_and_its_words_are_not_counted(nlp):
    text = "Veeam Backup & Replication v13 and Veeam® Backup and Replication™ speed up data replication jobs."
    tokens = flat(tokenize(nlp, text, SYN, PRODUCTS))
    assert tokens.count("^Veeam_Backup_&_Replication") == 2
    assert tokens.count("replication") == 1  # only the generic "data replication"
    assert "backup" not in tokens and "veeam" not in tokens


def test_the_longest_product_name_wins(nlp):
    tokens = flat(tokenize(nlp, "Veeam Data Platform Premium adds security to Veeam Data Platform.", SYN, PRODUCTS))
    assert tokens.count("^Veeam_Data_Platform_Premium") == 1 and tokens.count("^Veeam_Data_Platform") == 1
    assert "platform" not in tokens and "premium" not in tokens


def test_company_name_does_not_leave_its_second_word_behind(nlp):
    tokens = flat(tokenize(nlp, "VEEAM SOFTWARE, the leader in backup software, announced growth.", SYN, PRODUCTS))
    assert "^Veeam_Software" in tokens and tokens.count("software") == 1


def test_product_names_match_whole_words_only(nlp):
    tokens = flat(tokenize(nlp, "Veeam Software-defined storage", SYN, PRODUCTS))
    assert "^Veeam_Software" not in tokens


def test_cleanroom_in_one_word_counts_as_clean_room(nlp):
    import yaml

    from cwc.analysis import ROOT

    synonyms = Synonyms(yaml.safe_load((ROOT / "config" / "synonyms.yaml").read_text()))
    for text in ("Recover in a cleanroom.", "Recover in a clean room.", "Recover in a clean-room.", "Recover in cleanrooms.",
                 "Recover in clean rooms."):
        assert flat(tokenize(nlp, text, synonyms)) == ["clean", "room"], text
    names = ProductNames(["Cleanroom Recovery"])  # a product name stays a name
    assert "^Cleanroom_Recovery" in flat(tokenize(nlp, "Test with Cleanroom Recovery today.", synonyms, names))

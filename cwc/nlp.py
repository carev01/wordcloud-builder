"""Normalization (PLAN.md pipeline step 6): synonyms, lemmas, acronyms, and the tokens kept for counting.

A page becomes a list of segments; a segment is a run of consecutive content words (nouns, proper
nouns, adjectives). N-grams are later formed inside segments only, so a phrase never spans a
stopword, a verb, punctuation or a line break. Person names are kept but marked with "~".
"""

from __future__ import annotations

import re
from functools import lru_cache

NLP_VERSION = "sm-3.8/3"  # bump when tokenization rules change: every page is then re-tokenized
CONTENT_POS = frozenset({"NOUN", "PROPN", "ADJ"})
WORD_SHAPE = re.compile(r"[A-Za-z][A-Za-z'’&]*")
ACRONYM = re.compile(r"[A-Z][A-Z&]{1,5}")
PLURAL_ACRONYM = re.compile(r"([A-Z]{2,6})s")
# The lemmatizer's textbook answers that nobody in this industry uses.
LEMMA_FIXES = {"datum": "data", "medium": "media"}


class Synonyms:
    """Maps variants to one canonical term before tokenization.

    A canonical name with a capital or a digit ("Microsoft 365", "AI") becomes one token, joined
    with "_" when it has spaces; a lowercase phrase ("cyber resilience") stays separate words.
    """

    def __init__(self, mapping: dict[str, list[str]]) -> None:
        pairs: list[tuple[str, str]] = []
        self.keep_case: set[str] = set()
        for canonical, variants in mapping.items():
            is_name = any(ch.isupper() or ch.isdigit() for ch in canonical)
            target = canonical.replace(" ", "_") if is_name else canonical
            if is_name:
                self.keep_case.add(target)
            for variant in {*variants, canonical}:
                if variant != target:
                    pairs.append((variant, target))
        pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
        self._targets = {variant.lower(): target for variant, target in pairs}
        self._pattern = (
            re.compile(r"(?<![\w-])(" + "|".join(re.escape(v) for v, _ in pairs) + r")(?![\w-])", re.I) if pairs else None
        )

    def apply(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda m: self._targets[m.group(1).lower()], text)


class ProductNames:
    """A vendor's product and company names, each turned into one brand term before tokenization.

    "Veeam Backup & Replication" becomes the single token "^Veeam_Backup_&_Replication", so its
    words are not counted as ordinary words, and the brands layer hides or shows it as a unit.
    Matching ignores case, accepts "and" for "&", and needs whole words.
    """

    def __init__(self, names: list[str]) -> None:
        self.names = sorted({" ".join(n.split()) for n in names if n and n.strip()}, key=lambda n: (-len(n), n))
        self._rules: list[tuple[re.Pattern, str]] = []
        self.tokens: dict[str, str] = {}
        for index, name in enumerate(self.names):
            placeholder = "Qzq" + self._letters(index) + "qzq"
            words = [r"(?:&|and)" if w == "&" else re.escape(w) for w in name.split(" ")]
            self._rules.append((re.compile(r"(?<![\w-])" + r"\s+".join(words) + r"(?![\w-])", re.I), placeholder))
            self.tokens[placeholder] = "^" + name.replace(" ", "_")

    @staticmethod
    def _letters(index: int) -> str:
        out = ""
        while True:
            out = chr(ord("a") + index % 26) + out
            index = index // 26 - 1
            if index < 0:
                return out

    def apply(self, text: str) -> str:
        for pattern, placeholder in self._rules:  # longest names first
            text = pattern.sub(placeholder, text)
        return text


def load_nlp():
    import spacy

    nlp = spacy.load("en_core_web_sm", disable=["parser"])
    nlp.max_length = 5_000_000
    return nlp


def _joined(token, doc) -> bool:
    """True when the token is glued to a neighbor by a hyphen ("zero-trust")."""
    i = token.i
    before = i >= 2 and doc[i - 1].text == "-" and not doc[i - 2].whitespace_ and not doc[i - 1].whitespace_
    after = i + 2 < len(doc) and doc[i + 1].text == "-" and not token.whitespace_ and not doc[i + 1].whitespace_
    return before or after


def _term(token, doc, synonyms: Synonyms, products: ProductNames | None = None) -> str | None:
    text = token.text
    if products is not None and text in products.tokens:
        return products.tokens[text]
    if "_" in text and text in synonyms.keep_case:
        return text
    if not WORD_SHAPE.fullmatch(text) or len(text) < 2 or token.like_url or token.like_email:
        return None
    if text in synonyms.keep_case:
        return text
    if plural := PLURAL_ACRONYM.fullmatch(text):
        return plural.group(1)
    if ACRONYM.fullmatch(text) and not token.is_stop:
        return text
    if token.is_stop:
        return None
    if token.pos_ in CONTENT_POS:
        # comparatives and superlatives keep their form: "best practices" is not "good practice"
        lemma = text.lower() if token.tag_ in ("JJR", "JJS") else token.lemma_.lower()
        if token.ent_type_ == "PERSON" and token.pos_ == "PROPN":
            return "~" + text.lower()
        lemma = LEMMA_FIXES.get(lemma, lemma)
        return lemma if WORD_SHAPE.fullmatch(lemma) else text.lower()
    # a number word glued into a compound is part of the term: "zero-trust", "three-tier"
    if token.pos_ == "NUM" and _joined(token, doc):
        return text.lower()
    return None


def tokenize(nlp, text: str, synonyms: Synonyms, products: ProductNames | None = None) -> list[list[str]]:
    """Segments of content words for one page. Each line of the text is processed on its own."""
    lines = []
    for line in text.replace("®", "").replace("™", "").split("\n"):
        line = line.strip()
        if not line:
            continue
        if products is not None:
            line = products.apply(line)
        if line.isupper():  # ALL-CAPS headings would otherwise read as acronyms
            line = line.capitalize()
        lines.append(synonyms.apply(line))
    segments: list[list[str]] = []
    for doc in nlp.pipe(lines, batch_size=64):
        current: list[str] = []
        for token in doc:
            if token.text == "-" and token.i > 0 and not doc[token.i - 1].whitespace_ and not token.whitespace_:
                continue  # hyphen inside a compound: not a break
            term = _term(token, doc, synonyms, products)
            if term is None:
                if current:
                    segments.append(current)
                    current = []
            else:
                current.append(term)
        if current:
            segments.append(current)
    return segments


@lru_cache
def _detector():
    from lingua import Language, LanguageDetectorBuilder

    languages = [
        Language.ENGLISH, Language.GERMAN, Language.FRENCH, Language.SPANISH, Language.ITALIAN, Language.PORTUGUESE,
        Language.DUTCH, Language.JAPANESE, Language.CHINESE, Language.KOREAN, Language.TURKISH, Language.RUSSIAN,
        Language.POLISH, Language.CZECH, Language.INDONESIAN,
    ]
    return LanguageDetectorBuilder.from_languages(*languages).build()


def detect_language(text: str) -> tuple[str | None, float]:
    """(ISO 639-1 code, confidence) of the cleaned text; (None, 0.0) when there is nothing to judge."""
    sample = text[:4000].strip()
    if len(sample) < 20:
        return None, 0.0
    values = _detector().compute_language_confidence_values(sample)
    if not values:
        return None, 0.0
    best = values[0]
    return best.language.iso_code_639_1.name.lower(), float(best.value)

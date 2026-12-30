"""Redact personal data from free text with Presidio (French and English).

Names come from spaCy's named-entity models; emails, IBANs and cards from Presidio's own recognizers; French
and Belgian phone numbers and order numbers from patterns below. A comment does not say which language it is
in, and a name model run on the other language flags ordinary sentence openers ("Très", "Harsh") as people. So
the language is guessed from common function words and only that model runs; when the guess is a tie, both run.
What comes out is the text with each finding replaced by its type in angle brackets, and a count per type. The
matched text is never kept.

The engine is built on first use: loading the two spaCy models takes seconds and most runs have no new text.
"""

import re
from dataclasses import dataclass
from typing import Any

ENGINE = "presidio-fr-en-1"
LANGUAGES = ("en", "fr")
SPACY_MODELS = {"en": "en_core_web_sm", "fr": "fr_core_news_sm"}
ENTITIES = (
    "PERSON",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "IBAN_CODE",
    "CREDIT_CARD",
    "ORDER_NUMBER",
)
MIN_SCORE = 0.4

# +33 6 12 34 56 78, 06.12.34.56.78, 0612345678; Belgian +32 470 12 34 56, 0470/12.34.56, 02 123 45 67
PHONE_PATTERNS = (
    r"(?<![\w+])(?:(?:\+|00)33[\s.-]?\(?0?\)?[\s.-]?|0)[1-9](?:[\s.-]?\d{2}){4}(?!\d)",
    r"(?<![\w+])(?:(?:\+|00)32[\s.-]?\(?0?\)?[\s.-]?|0)[1-9]\d?(?:[\s./-]?\d{2,3}){2,3}(?!\d)",
)
# any number written with an international prefix, e.g. +44 7700 900123, +1 415-555-0132
INTERNATIONAL_PHONE = r"(?<![\w+])\+\d{1,3}[\s.-]?\(?\d{1,4}\)?(?:[\s.-]?\d{2,4}){2,4}(?!\d)"
FRENCH_WORDS = frozenset(
    (  # noqa: SIM905 (a readable list of function words)
        "je tu il elle nous vous ils le la les un une des du de et est pas très trop mais pour avec "
        "dans sur mon ma mes ce cette ces qui que plus bien sans c'est j'ai suis trouve goût peu "
        "sinon rien à au aux en ou où sont être comme aussi tout tous même ai ne se si y bon l' d' "
        "qu' m' ça cela donc car puis ni encore déjà"
    ).split()
)
ENGLISH_WORDS = frozenset(
    (  # noqa: SIM905
        "i you he she we they the a an and is are was not very too but for with in on my this "
        "that these it its than more well without taste like would no so as at to of if or be "
        "been bit little really quite otherwise however only just also some any nothing usual "
        "fine it's i'm don't can could should will have has had do does did me us them our your"
    ).split()
)
# "commande A1234567", "order #FR-998877", "cmd 12345678": a code after one of these words
ORDER_PATTERN = (
    r"(?i)(?<=commande\s)(?:n[°o]\.?\s*|#\s*)?[A-Z0-9][A-Z0-9-]{5,}|"
    r"(?<=order\s)(?:no\.?\s*|#\s*)?[A-Z0-9][A-Z0-9-]{5,}|"
    r"(?<=cmd\s)(?:#\s*)?[A-Z0-9][A-Z0-9-]{5,}"
)


@dataclass(frozen=True)
class Redaction:
    text: str
    counts: dict[str, int]


def guess_languages(value: str) -> tuple[str, ...]:
    """The language of a comment from common function words; both when it cannot tell."""
    words = re.findall(r"[\w'\u2019]+", value.lower())
    french = sum(word in FRENCH_WORDS for word in words)
    english = sum(word in ENGLISH_WORDS for word in words)
    if french > english:
        return ("fr",)
    if english > french:
        return ("en",)
    return LANGUAGES


class Redactor:
    def __init__(self) -> None:
        self._analyzer: Any = None
        self._anonymizer: Any = None
        self._operators: Any = None

    def _build(self) -> None:
        from presidio_analyzer import (
            AnalyzerEngine,
            Pattern,
            PatternRecognizer,
            RecognizerRegistry,
        )
        from presidio_analyzer.nlp_engine import NlpEngineProvider
        from presidio_anonymizer import AnonymizerEngine
        from presidio_anonymizer.entities import OperatorConfig

        nlp = NlpEngineProvider(
            nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [
                    {"lang_code": lang, "model_name": SPACY_MODELS[lang]} for lang in LANGUAGES
                ],
            }
        ).create_engine()
        registry = RecognizerRegistry(supported_languages=list(LANGUAGES))
        registry.load_predefined_recognizers(nlp_engine=nlp, languages=list(LANGUAGES))
        for lang in LANGUAGES:
            registry.add_recognizer(
                PatternRecognizer(
                    supported_entity="PHONE_NUMBER",
                    name=f"fr_be_phone_{lang}",
                    supported_language=lang,
                    patterns=[
                        Pattern(f"phone_{i}", pattern, 0.7)
                        for i, pattern in enumerate((*PHONE_PATTERNS, INTERNATIONAL_PHONE))
                    ],
                )
            )
            registry.add_recognizer(
                PatternRecognizer(
                    supported_entity="ORDER_NUMBER",
                    name=f"order_number_{lang}",
                    supported_language=lang,
                    patterns=[Pattern("order", ORDER_PATTERN, 0.7)],
                )
            )
        self._analyzer = AnalyzerEngine(
            nlp_engine=nlp, registry=registry, supported_languages=list(LANGUAGES)
        )
        self._anonymizer = AnonymizerEngine()  # type: ignore[no-untyped-call]
        self._operators = {
            entity: OperatorConfig("replace", {"new_value": f"<{entity}>"}) for entity in ENTITIES
        }

    def _entities(self, language: str) -> list[str]:
        supported = set(self._analyzer.get_supported_entities(language=language))
        return [entity for entity in ENTITIES if entity in supported]

    def redact(self, value: str) -> Redaction:
        if not value.strip():
            return Redaction(value, {})
        if self._analyzer is None:
            self._build()
        found = [
            hit
            for language in guess_languages(value)
            for hit in self._analyzer.analyze(
                text=value,
                language=language,
                entities=self._entities(language),
                score_threshold=MIN_SCORE,
            )
        ]
        if not found:
            return Redaction(value, {})
        result = self._anonymizer.anonymize(
            text=value, analyzer_results=found, operators=self._operators
        )
        counts: dict[str, int] = {}
        for item in result.items:
            counts[item.entity_type] = counts.get(item.entity_type, 0) + 1
        return Redaction(result.text, counts)

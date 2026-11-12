"""
Privacy gate - nothing a tool returns reaches the model before it passes here.

1. Allowlist: only the keys in ALLOWED_KEYS survive, everything else is dropped.
2. Presidio: every string is checked for e-mails, phones, IBANs, IPs, birth numbers and people's names.
   A hit is masked and logged (key and entity type, never the value).
Any failure in here raises - the caller must not send the response.
"""
import logging
import threading
from typing import Any, Dict, Iterable, List, Set, Tuple

from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer, RecognizerRegistry
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_analyzer.predefined_recognizers import (
    EmailRecognizer, IbanRecognizer, IpRecognizer, PhoneRecognizer, SpacyRecognizer
)
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig


log = logging.getLogger("gate")

LANG = "cs"
MASK = "[skryto]"
MIN_SCORE = 0.35
MIN_NAME_LENGTH = 3

# Every field a tool may return. A new field has to be added here on purpose.
ALLOWED_KEYS = {
    # shared
    "name", "members", "on_date", "date_from", "date_to", "generated_at", "cache_age_minutes", "note",
    # packages
    "packages", "package_id", "members_today", "with_email", "with_phone",
    # resources and activity
    "resources", "resource_id", "sessions", "unique_members", "hours", "active_hours", "stale_sessions",
    "weeks", "week",
    # cohort
    "package", "still_running", "finished", "came_after_end", "came_last_year", "came_last_3_months",
    "active_package_today", "cohorts", "cohort", "excluded",
    # newsletter
    "list_id", "subscribed", "active_members", "inactive_members", "non_members", "total",
    "visited_last_year", "members_with_package_not_subscribed",
    # set by the gate itself
    "masked_values",
}

PATTERN_ENTITIES = ["EMAIL_ADDRESS", "PHONE_NUMBER", "IBAN_CODE", "IP_ADDRESS", "BIRTH_NUMBER"]
NAME_ENTITIES = ["PERSON", "MEMBER_NAME"]

_lock = threading.Lock()
_analyzer: AnalyzerEngine = None
_anonymizer = AnonymizerEngine()
_vocabulary: Set[str] = set()


def _build_analyzer() -> AnalyzerEngine:
    # xx_ent_wiki_sm is multilingual and small; the Fabman name list below is what really catches Czech names
    nlp_engine = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": LANG, "model_name": "xx_ent_wiki_sm"}],
        "ner_model_configuration": {
            "model_to_presidio_entity_mapping": {"PER": "PERSON"},
            "labels_to_ignore": ["LOC", "ORG", "MISC"],
        },
    }).create_engine()

    registry = RecognizerRegistry(supported_languages=[LANG])
    registry.add_recognizer(EmailRecognizer(supported_language=LANG))
    registry.add_recognizer(PhoneRecognizer(supported_language=LANG, supported_regions=("CZ", "SK", "DE", "AT", "PL")))
    registry.add_recognizer(IbanRecognizer(supported_language=LANG))
    registry.add_recognizer(IpRecognizer(supported_language=LANG))
    registry.add_recognizer(SpacyRecognizer(supported_language=LANG, supported_entities=["PERSON"]))
    registry.add_recognizer(PatternRecognizer(
        supported_entity="BIRTH_NUMBER",
        supported_language=LANG,
        patterns=[Pattern("rodne cislo", r"\b\d{6}/\d{3,4}\b", 0.9)]
    ))

    return AnalyzerEngine(registry=registry, nlp_engine=nlp_engine, supported_languages=[LANG])


def _engine() -> AnalyzerEngine:
    global _analyzer

    with _lock:
        if _analyzer is None:
            _analyzer = _build_analyzer()

        return _analyzer


def set_member_names(names: Iterable[str]) -> None:
    """
    Names of Fabman members - any of them in a response is masked, whatever the NER model thinks.
    """
    words = {w for n in names for w in str(n or "").replace("-", " ").split() if len(w) >= MIN_NAME_LENGTH}
    engine = _engine()

    with _lock:
        engine.registry.remove_recognizer("MemberNameRecognizer")

        if words:
            engine.registry.add_recognizer(PatternRecognizer(
                supported_entity="MEMBER_NAME",
                supported_language=LANG,
                name="MemberNameRecognizer",
                deny_list=sorted(words)
            ))


def set_vocabulary(strings: Iterable[str]) -> None:
    """
    Package and machine names from Fabman. They are not about people ("3D printer - Prusa Lucia"), so the name
    recognisers skip a string that is exactly one of them. E-mails, phones and the like are checked regardless.
    """
    global _vocabulary

    _vocabulary = {s for s in strings if s}


def _clean_string(key: str, value: str) -> Tuple[str, int]:
    entities = PATTERN_ENTITIES if value in _vocabulary else PATTERN_ENTITIES + NAME_ENTITIES
    hits = _engine().analyze(text=value, language=LANG, entities=entities, score_threshold=MIN_SCORE)

    if not hits:
        return value, 0

    log.warning("gate masked %s in field '%s'", sorted({h.entity_type for h in hits}), key)
    masked = _anonymizer.anonymize(
        text=value,
        analyzer_results=hits,
        operators={"DEFAULT": OperatorConfig("replace", {"new_value": MASK})}
    )

    return masked.text, 1


def _walk(key: str, value: Any, masked: List[int]) -> Any:
    if isinstance(value, dict):
        out = {}

        for k, v in value.items():
            if k not in ALLOWED_KEYS:
                log.warning("gate dropped field '%s' - not on the allowlist", k)
                continue

            out[k] = _walk(k, v, masked)

        return out

    if isinstance(value, (list, tuple)):
        return [_walk(key, v, masked) for v in value]

    if isinstance(value, str):
        text, count = _clean_string(key, value)
        masked[0] += count

        return text

    if value is None or isinstance(value, (bool, int, float)):
        return value

    raise TypeError(f'gate cannot check a {type(value).__name__} in field {key}')


def gate(payload: Dict) -> Dict:
    """
    Returns a copy of the payload that is safe to show to the model, or raises.
    """
    if not isinstance(payload, dict):
        raise TypeError("a tool has to return a dict")

    masked = [0]
    out = _walk("", payload, masked)

    if masked[0]:
        out["masked_values"] = masked[0]

    return out

from __future__ import annotations

import re
import json
from functools import lru_cache
from pathlib import Path
from typing import Any


PAIN_SCORE_PATTERN = re.compile(r"\b(?:10|[1-9])\/10\b")
SPEAKER_LABEL_PATTERN = re.compile(r"^speaker[_-]?\d+$", re.IGNORECASE)
UK_POSTCODE_PATTERN = re.compile(r"\b[A-Z]{1,2}\d{1,2}[A-Z]?\s?\d[A-Z]{2}\b", re.IGNORECASE)

NUMERIC_DATE_PATTERN = re.compile(
    r"\b(?:\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d{4}[/-]\d{1,2}[/-]\d{1,2})\b"
)
MONTH_DATE_PATTERN = re.compile(
    r"\b(?:jan|january|feb|february|mar|march|apr|april|may|jun|june|jul|july|"
    r"aug|august|sep|sept|september|oct|october|nov|november|dec|december)\b",
    re.IGNORECASE,
)
_WRITTEN_DAY_CARDINAL = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    "fifteen|sixteen|seventeen|eighteen|nineteen|twenty(?:[- ]one|[- ]two|[- ]three|[- ]four|"
    "[- ]five|[- ]six|[- ]seven|[- ]eight|[- ]nine)?|thirty(?:[- ]one)?"
)
_WRITTEN_DAY_ORDINAL = (
    "first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|"
    "thirteenth|fourteenth|fifteenth|sixteenth|seventeenth|eighteenth|nineteenth|"
    "twentieth|twenty[- ](?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)|"
    "thirtieth|thirty[- ]first"
)
_WRITTEN_DAY = rf"(?:{_WRITTEN_DAY_CARDINAL}|{_WRITTEN_DAY_ORDINAL})"
_WRITTEN_MONTH_EXCEPT_MAY = (
    "(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|jun(?:e)?|jul(?:y)?|"
    "aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
WRITTEN_CALENDAR_DATE_PATTERN = re.compile(
    rf"\b(?:{_WRITTEN_DAY}[ \t]+(?:of[ \t]+)?{_WRITTEN_MONTH_EXCEPT_MAY}|"
    rf"{_WRITTEN_DAY}[ \t]+of[ \t]+may|{_WRITTEN_DAY}[ \t]+may(?=[ \t]+(?:19|20)\d{{2}}))"
    rf"(?:,?[ \t]+(?:19|20)\d{{2}})?\b",
    re.IGNORECASE,
)
YEAR_PATTERN = re.compile(r"\b(?:19|20)\d{2}\b")
DURATION_PATTERN = re.compile(
    r"\b(?:a|an|about|around|approximately|roughly|few|several|couple(?:\s+of)?)?\s*"
    r"(?:minute|hour|day|week|month|year)s?\b",
    re.IGNORECASE,
)
FREQUENCY_PATTERN = re.compile(
    r"\b(?:daily|weekly|monthly|yearly|annually|every\s+\w+\s+(?:day|week|month|year)s?)\b",
    re.IGNORECASE,
)
RELATIVE_TEMPORAL_PATTERN = re.compile(
    r"\b(?:today|yesterday|tomorrow|tonight|day\s+before|last\s+night|"
    r"this\s+(?:morning|afternoon|evening|night|week|month|year)|"
    r"last\s+(?:morning|afternoon|evening|night|week|month|year)|"
    r"next\s+(?:morning|afternoon|evening|night|week|month|year))\b",
    re.IGNORECASE,
)
SPELLED_NUMBER_TIME_PATTERN = re.compile(
    r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    r"(?:point\s+\w+|\w+)\b",
    re.IGNORECASE,
)

UNIT_TOKEN_PATTERN = re.compile(
    r"\b(?:flat|apt|apartment|suite|unit|room|rm|house|building|block)\b",
    re.IGNORECASE,
)
ADDRESS_NUMBER_PATTERN = re.compile(r"\b\d{1,5}[A-Za-z]?\b")
ADDRESS_SUFFIX_PATTERN = re.compile(
    r"\b(?:road|rd|street|st|avenue|ave|lane|ln|close|way|drive|dr|"
    r"crescent|cres|place|pl|court|ct|terrace|ter|square|sq|grove|row|"
    r"mews|gardens|green|hill|rise|walk|path|view|vale|wharf|wynd|parade|"
    r"approach|bank|chase|circus|common|gate|mount|park|quay|yard)\b",
    re.IGNORECASE,
)
TITLE_CASE_TOKEN_PATTERN = re.compile(r"\b[A-Z][a-z]{2,}\b")

ADDRESS_LEADING_STOPWORDS = {
    "go",
    "just",
    "no",
    "the",
    "which",
    "very",
    "all",
    "is",
    "are",
    "was",
    "were",
    "be",
    "being",
    "been",
}

_STREET_NAME = r"(?:St\.?\s+)?[A-Z][A-Za-z’'-]*(?:\s+[A-Z][A-Za-z’'-]*){0,4}"
_STREET_SUFFIX = (
    r"road|rd|street|st|avenue|ave|lane|ln|close|way|drive|dr|crescent|cres|"
    r"place|pl|court|ct|terrace|ter|square|sq|grove|row|mews|gardens|green|"
    r"hill|rise|walk|path|view|vale|wharf|wynd|parade|approach|bank|chase|"
    r"circus|common|gate|mount|park|quay|yard"
)
_PRIVATE_STREET_PATTERN = re.compile(
    rf"(?<!\w)(?!(?i:it['’]s)\s+)({_STREET_NAME}\s+(?i:{_STREET_SUFFIX})\b)"
)
_STILL_AT_CUE = re.compile(r"\bstill\s+at\s+", re.IGNORECASE)
_STREET_AFTER_STILL_AT_PATTERN = re.compile(
    rf"(?P<street>(?:(?:st\.?\s+)?[a-z][A-Za-z’'-]*(?:\s+[a-z][A-Za-z’'-]*){{0,4}}\s+(?i:{_STREET_SUFFIX})\b))",
    re.IGNORECASE,
)
_STREET_FILLER_STARTS = frozenset({"able", "all", "at", "close", "home", "least", "near", "the", "to", "very"})
_STREET_FILLER_WORDS = frozenset({
    "a", "an", "and", "are", "back", "can", "for", "i", "is", "it", "of", "or",
    "then", "the", "to", "we", "went", "were", "you",
})
_POSTCODE_WITH_LOCALITY = re.compile(
    r"\s*(?:,\s*(?P<locality>[A-Z][A-Za-z’'-]*(?:\s+[A-Z][A-Za-z’'-]*){0,2}))?\s+"
    + f"(?P<postcode>{UK_POSTCODE_PATTERN.pattern})"
)
_STILL_AT_ASR_TAIL = re.compile(r"\s+(?:yes|yeah|yep|okay|ok)\b", re.IGNORECASE)
_PUBLIC_INSTITUTION_TAIL = re.compile(
    r"\s+(?:hospital|clinic|university|school|library|station|surgery|infirmary|"
    r"medical\s+(?:centre|center)|community\s+(?:centre|center))\b",
    re.IGNORECASE,
)
_DIRECT_ADDRESS_PREFIX = re.compile(
    r"(?:\b(?:address|home)\s*[:=]\s*|\b(?:lives?\s+(?:at|on)|moved\s+to)\s+|"
    r"\b(?:the\s+)?address\s+is\s+|\b(?:number|no\.)\s+\d{1,5}[A-Za-z]?\s+)\s*$",
    re.IGNORECASE,
)
_DIRECT_STREET_NUMBER_PREFIX = re.compile(
    r"(?:^|\b)(?:(?:at|number|no\.)\s+)?\d{1,5}[A-Za-z]?(?:\s*[-–]\s*\d{1,5}[A-Za-z]?)?\s+$|"
    r"(?:^|\b)(?:flat|apt|apartment|unit|suite|room)\s+[\w-]+\s+$",
    re.IGNORECASE,
)


def native_private_street_spans(text: str, existing_spans: list[Any]) -> list[tuple[int, int]]:
    """Find a bounded street span only with independent address structure or confirmation."""
    found: list[tuple[int, int]] = []
    for match in _PRIVATE_STREET_PATTERN.finditer(text):
        start, end = match.span(1)
        line_start = text.rfind("\n", 0, start) + 1
        prefix = text[line_start:start]
        suffix = text[end:min(len(text), end + 64)]
        # A house/unit number must immediately precede the street. A dose or
        # a number elsewhere in the sentence is not address evidence.
        has_number = bool(_DIRECT_STREET_NUMBER_PREFIX.search(prefix[-48:]))
        postcode_match = _POSTCODE_WITH_LOCALITY.match(suffix)
        has_postcode = bool(postcode_match) or any(
            span.entity_type == "UK_POSTCODE"
            and 0 <= span.start - end <= 32
            for span in existing_spans
        )
        has_direct_cue = bool(_DIRECT_ADDRESS_PREFIX.search(prefix[-96:]))
        still_at_match = _STILL_AT_CUE.search(prefix)
        has_still_at = bool(still_at_match and still_at_match.end() == len(prefix))
        # The confirming question and patient's answer are separate transcript
        # lines, so accept that exact adjacent turn shape as a confirmation cue.
        previous_line_end = max(0, line_start - 1)
        previous_line_start = text.rfind("\n", 0, previous_line_end) + 1
        previous_line = text[previous_line_start:previous_line_end].strip()
        answer_prefix = prefix.strip()
        has_confirmed_answer = bool(
            re.fullmatch(
                r"Clinician\s*:\s*(?:can|could|may)\s+you\s+confirm\s+(?:your\s+)?address\s*\?",
                previous_line,
                re.IGNORECASE,
            )
            and re.match(r"Patient\s*:\s*(?:it['’]s|the\s+address\s+is)\s*$", answer_prefix, re.IGNORECASE)
        )
        if not (has_number or has_postcode or has_direct_cue or has_still_at or has_confirmed_answer):
            continue
        if _PUBLIC_INSTITUTION_TAIL.match(suffix):
            continue

        # Include only a comma-delimited locality directly followed by a valid
        # postcode, leaving clause text outside the address span.
        if postcode_match and postcode_match.group("locality"):
            end += postcode_match.start("locality") + len(postcode_match.group("locality"))
        found.append((start, end))

    # ASR may lowercase a street only in the distinctive immediate cue
    # "still at". Require a clause boundary after the suffix so phrases such
    # as "still at least able to walk" do not become street detections.
    for cue in _STILL_AT_CUE.finditer(text):
        candidate = _STREET_AFTER_STILL_AT_PATTERN.match(text, cue.end())
        if candidate is None:
            continue
        street = candidate.group("street")
        words = re.findall(r"[A-Za-z’'-]+", street.lower())
        first_word = re.match(r"[A-Za-z’'-]+", street)
        if (
            first_word is None
            or first_word.group(0).lower() in _STREET_FILLER_STARTS
            or _STREET_FILLER_WORDS.intersection(words[1:-1])
        ):
            continue
        start, end = candidate.span("street")
        tail = text[end:]
        ack_terminator = bool(_STILL_AT_ASR_TAIL.match(tail))
        postcode_terminator = bool(_POSTCODE_WITH_LOCALITY.match(tail))
        if tail and tail[0] not in ",.;!?" and not ack_terminator and not postcode_terminator:
            continue
        if _PUBLIC_INSTITUTION_TAIL.match(tail):
            continue
        found.append((start, end))
    return sorted(set(found))


FIELD_LABEL_PATTERN = re.compile(r"^[A-Z][A-Za-z]+(?:\s+[A-Za-z][A-Za-z]+){0,7}$")
LABELLED_ACKNOWLEDGEMENT_PREFIX_PATTERN = re.compile(
    r"(?:^|[.!?]\s+|\n+)"
    r"(?:(?:the\s+)?(?:patient|pt\.?|doctor|clinician)\s*:\s*|"
    r"(?:(?:the\s+)?(?:patient|pt\.?|doctor|clinician)|he|she|they)\s+"
    r"(?:replied|responded|said|answered|answers|acknowledged|affirmed)\s*:?\s*)"
    r"(?:[\"“]\s*)?$",
    re.IGNORECASE,
)
ACKNOWLEDGEMENT_SUFFIX_PATTERN = re.compile(
    r"^\s*(?:(?:[\"”]\s*)?[.?!](?:[\"”]\s*)?(?=\s|$)|(?:[\"”]\s*)?$)"
)

NATIVE_MEDICATION_TERMS = frozenset({"ibuprofen", "sertraline", "clarithromycin", "statin"})
_NATIVE_MEDICATION_ASSET = Path(__file__).resolve().parents[1] / "redaction" / "medications.json"
NATIVE_FAMILY_TERMS = frozenset({"dad", "mum", "grandad", "granddad"})
_NATIVE_IDENTITY_PREFIX = re.compile(
    r"\b(?:my\s+)?(?:(?:first|last|full)\s+name(?:\s+is)?|surname(?:\s+is)?|name\s+is)\s*$|"
    r"\b(?:(?:first|last|full)\s+name|surname)\s*:\s*$",
    re.IGNORECASE,
)
_SENNA_MEDICINAL_CUE = re.compile(r"\b(?:laxative|constipat\w*|poo)\b", re.IGNORECASE)
_SENNA_EXPLICIT_NAME_SUFFIX = re.compile(
    r"^\s+is\s+(?:(?:also|just|the)\s+)*(?:(?:my|the|a|his|her|their)\s+)?name\b",
    re.IGNORECASE,
)
_SENNA_CALLED_NAME_PREFIX = re.compile(r"\b(?:is\s+)?(?:called|named)\s*$", re.IGNORECASE)
_SENNA_KINSHIP_SUFFIX = re.compile(
    r"^\s+(?:is\s+)?(?:my|his|her|their|our|the)\s+"
    r"(?:daughter|son|sister|brother|mother|father|mum|dad|aunt|uncle|cousin|"
    r"grandmother|grandfather|grandma|grandad|granddad|niece|nephew|partner|wife|husband)\b",
    re.IGNORECASE,
)
_NATIVE_KINSHIP_PREFIX = re.compile(
    r"\b(?:my|your|his|her|our|their)\s+"
    r"(?:daughter|son|sister|brother|mother|father|mum|dad|aunt|uncle|cousin|"
    r"grandmother|grandfather|grandma|grandad|granddad|niece|nephew|partner|wife|husband)\s+$",
    re.IGNORECASE,
)
_NATIVE_MEDICINE_PRODUCT_NAME_SUFFIX = re.compile(
    r"^\s+is\s+(?:the\s+)?name\s+on\s+(?:the\s+)?"
    r"(?:bottle|packet|box|label|prescription)\b",
    re.IGNORECASE,
)
_NATIVE_ALLERGY_QUESTION_PREFIX = re.compile(
    r"(?:\bany\s+allerg(?:y|ies)(?:\s+to\s+(?:medicines?|meds?|drugs?))?|"
    r"\ballergy\s+to\s+what)\?\s*(?:(?:patient|pt\.?)\s*:\s*)?$",
    re.IGNORECASE,
)
_NATIVE_ALLERGY_TO_PREFIX = re.compile(
    r"\b(?:allergy|allergic|allergies)\s+(?:to|for)\s+$",
    re.IGNORECASE,
)
_NATIVE_VENTOLIN_ASR_PREFIX = re.compile(
    r"\b(?:i\s+)?(?:use|uses|take|takes|took|used)\s+ventolin\b"
    r"[^.!?;\n]{0,60}\bor\s*$",
    re.IGNORECASE,
)
_NATIVE_MEDICATION_ACTION_PREFIX = re.compile(
    r"(?:\b(?:take|takes|taking|use|uses|using|prescribe|prescribes|prescribed|"
    r"prescribing|administer|administers|administered|administering)\s+|"
    r"(?:^|\n)[ \t]*medication[ \t]*:[ \t]*)$",
    re.IGNORECASE,
)
_SENNA_TITLE_PREFIX = re.compile(r"\b(?:dr|doctor|mr|mrs|ms|miss|prof)\.?\s*$", re.IGNORECASE)
_SENNA_PERSONAL_VERB = re.compile(
    r"^\s+(?:has|had|called|lives|works|came|went|said|told|texted|spoke)\b",
    re.IGNORECASE,
)
_NATIVE_IDENTITY_SUFFIX = re.compile(
    r"^\s+(?:surname\b|last\s+name\b|first\s+name\b|full\s+name\b|name\s+is\b)",
    re.IGNORECASE,
)
_NATIVE_TITLE_CASE_SUFFIX = re.compile(r"^[,;]?\s+[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?\b")
_NATIVE_CLINICIAN_LABEL = re.compile(r"^[ \t]*Clinician[ \t]*:", re.IGNORECASE)
_NATIVE_FAMILY_HISTORY_QUESTION = re.compile(
    r"^[ \t]*Clinician[ \t]*:[^\n]*\bfamily history\b[^\n]*\?[ \t]*$",
    re.IGNORECASE,
)
_NATIVE_PATIENT_LINE = re.compile(r"^[ \t]*Patient[ \t]*:", re.IGNORECASE)
_NATIVE_FAMILY_HISTORY_ANSWER_START = re.compile(
    r"^[ \t]*(?:(?:my|your|his|her|our|their)\s+)?$",
    re.IGNORECASE,
)
_NATIVE_FAMILY_HISTORY_LIST_ITEM = re.compile(r"[,;][ \t]+and[ \t]+$", re.IGNORECASE)
_NATIVE_FAMILY_PREDICATE = re.compile(r"^\s+(?:had|suffered)\b", re.IGNORECASE)


def _is_speaker_label(value: str) -> bool:
    return bool(SPEAKER_LABEL_PATTERN.fullmatch(value.strip()))


def _is_concrete_datetime(value: str) -> bool:
    text = value.strip()
    if NUMERIC_DATE_PATTERN.search(text):
        return True
    if MONTH_DATE_PATTERN.search(text) and (re.search(r"\d", text) or YEAR_PATTERN.search(text)):
        return True
    return False


def _is_non_identifying_datetime(value: str) -> bool:
    text = value.strip()
    low = text.lower()
    if RELATIVE_TEMPORAL_PATTERN.search(low):
        return True
    if DURATION_PATTERN.search(low):
        return True
    if FREQUENCY_PATTERN.search(low):
        return True
    if SPELLED_NUMBER_TIME_PATTERN.search(low):
        return True
    return not _is_concrete_datetime(text)


def _looks_conversational_address(value: str) -> bool:
    low = value.strip().lower()
    if "all the way" in low or "very close" in low:
        return True
    tokens = re.findall(r"[a-z]+", low)
    if not tokens:
        return True
    if tokens[0] in ADDRESS_LEADING_STOPWORDS and len(tokens) <= 5:
        return True
    return False


def _has_address_evidence(value: str) -> bool:
    if UK_POSTCODE_PATTERN.search(value):
        return True
    if UNIT_TOKEN_PATTERN.search(value):
        return True
    if ADDRESS_NUMBER_PATTERN.search(value):
        return True
    if "," in value and TITLE_CASE_TOKEN_PATTERN.search(value):
        return True
    if ADDRESS_SUFFIX_PATTERN.search(value) and TITLE_CASE_TOKEN_PATTERN.search(value):
        return True
    return False


def _looks_like_field_label(text: str, line_start: int, line_end: int) -> bool:
    line = text[line_start:line_end].strip()
    if not line or not FIELD_LABEL_PATTERN.fullmatch(line):
        return False
    next_char_index = line_end
    while next_char_index < len(text) and text[next_char_index] in " \t":
        next_char_index += 1
    return next_char_index < len(text) and text[next_char_index] == ":"


def normalize_span_bounds(
    text: str,
    start: int,
    end: int,
    entity_type: str,
) -> tuple[int, int] | None:
    if start >= end:
        return None

    value = text[start:end]

    if entity_type == "PERSON" and "\n" in value:
        offset = 0
        for line in value.splitlines(keepends=True):
            line_text = line.rstrip("\r\n")
            line_start = start + offset
            line_end = line_start + len(line_text)
            if offset > 0 and _looks_like_field_label(text, line_start, line_end):
                trimmed_end = line_start - 1
                if trimmed_end > start:
                    end = trimmed_end
                break
            offset += len(line)

    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1

    if start >= end:
        return None
    return start, end


def is_labelled_acknowledgement_person(text: str, start: int, end: int, entity_type: str) -> bool:
    """Recognize native NER filler false positives only in labelled acknowledgements."""
    if entity_type != "PERSON" or text[start:end].casefold() not in {"mhmm", "mm-hmm"}:
        return False
    return bool(
        LABELLED_ACKNOWLEDGEMENT_PREFIX_PATTERN.search(text[:start])
        and ACKNOWLEDGEMENT_SUFFIX_PATTERN.match(text[end:])
    )


def _native_explicit_identity_context(text: str, start: int, end: int) -> bool:
    """Keep an exact medicine-like token when nearby wording identifies a person."""
    prefix = text[max(0, start - 64):start]
    suffix = text[end:min(len(text), end + 64)]
    return bool(
        _NATIVE_IDENTITY_PREFIX.search(prefix)
        or (
            _SENNA_EXPLICIT_NAME_SUFFIX.search(suffix)
            and not _NATIVE_MEDICINE_PRODUCT_NAME_SUFFIX.match(suffix)
        )
        or _SENNA_TITLE_PREFIX.search(prefix)
        or _SENNA_CALLED_NAME_PREFIX.search(prefix)
        or _NATIVE_KINSHIP_PREFIX.search(prefix)
        or _NATIVE_TITLE_CASE_SUFFIX.search(suffix)
        or _SENNA_KINSHIP_SUFFIX.search(suffix)
        or _SENNA_PERSONAL_VERB.match(suffix)
    )


def _native_medication_context_exemption(text: str, start: int, term: str) -> bool:
    """Recognize a few unambiguous medication contexts for native NER false positives."""
    prefix = text[max(0, start - 128):start]
    if term in {"penicillin", "sulfa"}:
        if _NATIVE_ALLERGY_QUESTION_PREFIX.search(prefix) or _NATIVE_ALLERGY_TO_PREFIX.search(prefix):
            return True
    if term == "vento-lin" and _NATIVE_VENTOLIN_ASR_PREFIX.search(prefix):
        return True
    return False


@lru_cache(maxsize=1)
def _native_multiword_medication_pattern() -> re.Pattern[str] | None:
    """Compile the shipped multiword medicine list once for bounded span matching."""
    terms = sorted((term for term in _native_medication_terms() if " " in term), key=len, reverse=True)
    if not terms:
        return None
    alternatives = "|".join(re.escape(term) for term in terms)
    return re.compile(rf"(?<![\w])(?:{alternatives})(?![\w])", re.IGNORECASE)


@lru_cache(maxsize=1)
def _native_multiword_medication_words() -> frozenset[str]:
    return frozenset(
        word
        for term in _native_medication_terms()
        if " " in term
        for word in re.findall(r"[a-z0-9]+", term)
    )


def _native_multiword_medication_fragment_exemption(text: str, start: int, end: int) -> bool:
    """Keep only strict native fragments of a multiword medicine after an immediate action cue."""
    detected_words = set(re.findall(r"[a-z0-9]+", text[start:end].casefold()))
    if not detected_words.intersection(_native_multiword_medication_words()):
        return False
    pattern = _native_multiword_medication_pattern()
    if pattern is None:
        return False
    for match in pattern.finditer(text, max(0, start - 128), min(len(text), end + 128)):
        medicine_start, medicine_end = match.span()
        if start >= medicine_start and end <= medicine_end:
            if start == medicine_start and end == medicine_end:
                continue
            prefix = text[max(0, medicine_start - 64):medicine_start]
            if not _NATIVE_MEDICATION_ACTION_PREFIX.search(prefix):
                continue
            if _native_explicit_identity_context(text, medicine_start, medicine_end):
                continue
            return True
        if start == medicine_start and end > medicine_end:
            if text[medicine_end:end].casefold() != " daily":
                continue
            prefix = text[max(0, medicine_start - 64):medicine_start]
            if not _NATIVE_MEDICATION_ACTION_PREFIX.search(prefix):
                continue
            if _native_explicit_identity_context(text, medicine_start, end):
                continue
            return True
    return False


def _native_daily_medication_expansion_exemption(text: str, start: int, end: int) -> bool:
    """Allow only an exact shipped medicine followed by the literal word daily."""
    detected = text[start:end].casefold()
    if not detected.endswith(" daily"):
        return False
    term = detected[:-len(" daily")]
    if not term or term == "senna" or term not in _native_medication_terms():
        return False
    medicine_end = start + len(term)
    if (
        _native_explicit_identity_context(text, start, medicine_end)
        or _native_explicit_identity_context(text, start, end)
    ):
        return False
    prefix = text[max(0, start - 64):start]
    return bool(_NATIVE_MEDICATION_ACTION_PREFIX.search(prefix))


def is_native_false_positive_exemption(text: str, start: int, end: int, result: Any) -> bool:
    """Recognize narrow native spaCy false positives after span normalization."""
    metadata = getattr(result, "recognition_metadata", None) or {}
    recognizer_name = metadata.get("recognizer_name") if isinstance(metadata, dict) else None
    if recognizer_name != "SpacyRecognizer" or not _is_exact_word_span(text, start, end):
        return False

    value = text[start:end]
    term = value.strip().casefold()
    is_medication_term = (
        term in _native_medication_terms() or term in NATIVE_MEDICATION_TERMS or term == "oxygen"
    )
    is_context_candidate = is_medication_term or term in {"penicillin", "sulfa", "vento-lin"}
    if _is_attached_name_fragment(text, start, end):
        return False
    if is_context_candidate and _native_explicit_identity_context(text, start, end):
        return False
    if _native_daily_medication_expansion_exemption(text, start, end):
        return True
    if _native_multiword_medication_fragment_exemption(text, start, end):
        return True
    if _native_medication_context_exemption(text, start, term):
        return True
    if is_medication_term:
        if term != "senna":
            return True
        prefix = text[max(0, start - 64):start]
        suffix = text[end:min(len(text), end + 64)]
        # Clause punctuation bounds evidence; commas are allowed so a clinician can
        # say “For constipation, try Senna” without losing the medicinal cue.
        left_bound = max(0, start - 64)
        left = max(text.rfind(mark, left_bound, start) for mark in ".!?;\n") + 1
        left = max(left_bound, left)
        right_candidates = [text.find(mark, end, min(len(text), end + 64)) for mark in ".!?;\n"]
        right = min((point for point in right_candidates if point >= 0), default=min(len(text), end + 64))
        if _SENNA_MEDICINAL_CUE.search(text[left:right]):
            return True
    if (
        value.casefold() == "clinician"
        and str(getattr(result, "entity_type", "")).upper() in {"PERSON", "NRP"}
        and _is_clinician_speaker_label(text, start, end)
    ):
        return True
    return (
        value.casefold() in NATIVE_FAMILY_TERMS
        and str(getattr(result, "entity_type", "")).upper() in {"PERSON", "LOCATION"}
        and _is_native_family_relation(text, start, end)
    )


@lru_cache(maxsize=1)
def _native_medication_terms() -> frozenset[str]:
    """Load the repository's compact medication lexicon once; missing data fails closed."""
    try:
        payload = json.loads(_NATIVE_MEDICATION_ASSET.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return frozenset()
    if not isinstance(payload, dict):
        return frozenset()
    terms: set[str] = set()
    for key in ("generic", "contextual"):
        values = payload.get(key, [])
        if isinstance(values, list):
            terms.update(
                item.strip().casefold()
                for item in values
                if isinstance(item, str) and len(item.strip()) >= 4
            )
    return frozenset(terms - NATIVE_MEDICATION_TERMS)


def _is_exact_word_span(text: str, start: int, end: int) -> bool:
    left_boundary = start == 0 or not (text[start - 1].isalnum() or text[start - 1] == "_")
    right_boundary = end == len(text) or not (text[end].isalnum() or text[end] == "_")
    return left_boundary and right_boundary


def _is_attached_name_fragment(text: str, start: int, end: int) -> bool:
    """Reject lexicon hits joined to another name component by apostrophe/hyphen."""
    if start > 0 and text[start - 1] in "-'’" and start > 1 and text[start - 2].isalpha():
        return True
    if end < len(text) and text[end] in "-'’" and end + 1 < len(text) and text[end + 1].isalpha():
        return True
    return False


def _is_clinician_speaker_label(text: str, start: int, end: int) -> bool:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    line = text[line_start:line_end]
    return bool(_NATIVE_CLINICIAN_LABEL.match(line) and start - line_start == len(line) - len(line.lstrip(" \t")))


def _native_identity_cue(prefix: str, suffix: str) -> bool:
    return bool(
        _NATIVE_IDENTITY_PREFIX.search(prefix)
        or _NATIVE_IDENTITY_SUFFIX.search(suffix)
        or _NATIVE_TITLE_CASE_SUFFIX.search(suffix)
    )


def _is_native_family_relation(text: str, start: int, end: int) -> bool:
    prefix = text[max(0, start - 48):start]
    suffix = text[end:min(len(text), end + 48)]
    if _native_identity_cue(prefix, suffix):
        return False
    line_start = text.rfind("\n", 0, start) + 1
    previous_end = line_start - 1
    if previous_end < 0:
        return False
    previous_start = text.rfind("\n", 0, previous_end) + 1
    previous_line = text[previous_start:previous_end].strip()
    current_line_end = text.find("\n", end)
    if current_line_end < 0:
        current_line_end = len(text)
    current_line = text[line_start:current_line_end]
    patient_label = _NATIVE_PATIENT_LINE.match(current_line)
    if patient_label is None:
        return False
    answer_prefix = current_line[patient_label.end():start - line_start]
    return bool(
        _NATIVE_FAMILY_HISTORY_QUESTION.fullmatch(previous_line)
        and (
            _NATIVE_FAMILY_HISTORY_ANSWER_START.fullmatch(answer_prefix)
            or _NATIVE_FAMILY_HISTORY_LIST_ITEM.search(answer_prefix)
        )
        and _NATIVE_FAMILY_PREDICATE.match(suffix)
    )


def should_keep_detection(text: str, result: Any) -> bool:
    value = text[result.start:result.end]
    entity = str(result.entity_type)

    if not value.strip():
        return False
    if PAIN_SCORE_PATTERN.fullmatch(value):
        return False
    if _is_speaker_label(value):
        return False
    if entity == "DATE_TIME" and _is_non_identifying_datetime(value):
        return False
    if entity == "STREET_ADDRESS_PHRASE":
        if _looks_conversational_address(value):
            return False
        if not _has_address_evidence(value):
            return False
    return True


def filter_analyzer_results(text: str, raw_results: list[Any]) -> list[Any]:
    return [result for result in raw_results if should_keep_detection(text, result)]

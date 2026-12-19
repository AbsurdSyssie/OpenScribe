from types import SimpleNamespace

import pytest

from app.services.redaction import Span, _detect_with_presidio, _filter_provider_spans, _filter_results, _redaction_runtime
from app.services.redaction_primitives import ManualPiiProtection, apply_manual_pii_redaction
from app.services import redaction_policy


def test_native_presidio_filters_configured_labelled_acknowledgement_false_positive_corpus():
    """The configured engine labels these synthetic acknowledgement fillers PERSON at .5."""
    examples = (
        ("Patient: Mhmm.", "Mhmm"),
        ("Doctor: Mhmm.", "Mhmm"),
        ("He replied: Mhmm.", "Mhmm"),
        ("She said Mhmm.", "Mhmm"),
        ('The patient replied: "Mhmm."', "Mhmm"),
        ("Patient: mm-hmm.", "mm-hmm"),
    )
    analyzer, _config = _redaction_runtime()
    for text, filler in examples:
        raw_results = analyzer.analyze(text=text, language="en", entities=None, score_threshold=0.5)
        assert (filler, "PERSON") in [(text[result.start:result.end], result.entity_type) for result in raw_results]
        assert _filter_results(text, raw_results) == []
        assert _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None).spans == []


def test_native_presidio_acknowledgement_filter_preserves_identifying_and_non_matching_person_spans():
    identifying_text = "Patient name: Mhmm."
    initial_text = "The patient is A."
    multiword_text = "The patient is Mhmm Smith."

    assert _filter_results(
        identifying_text,
        [SimpleNamespace(start=identifying_text.index("Mhmm"), end=identifying_text.index("Mhmm") + len("Mhmm"), entity_type="PERSON", score=0.85)],
    )
    assert _filter_results(
        initial_text,
        [SimpleNamespace(start=15, end=17, entity_type="PERSON", score=0.85)],
    )
    assert _filter_results(
        multiword_text,
        [SimpleNamespace(start=15, end=25, entity_type="PERSON", score=0.85)],
    )
    for text in (
        "My name is Mhmm.",
        "Mr. Mhmm",
        "Patient said: Mhmm is my name.",
        'Patient said: "Mhmm" is my name.',
        'Patient: “Mhmm” is my name.',
        "Patient replied: Mhmm is my surname.",
        "Mhmm, I understand.",
    ):
        start = text.index("Mhmm")
        assert _filter_results(
            text,
            [SimpleNamespace(start=start, end=start + len("Mhmm"), entity_type="PERSON", score=0.85)],
        )


def test_native_presidio_acknowledgement_filter_handles_case_quotes_and_newline_boundaries():
    for acknowledgement in ("Mhmm", "MHMM", "mhmm", "mm-hmm"):
        text = f"The clinician\nresponded: \"{acknowledgement}\"."
        start = text.index(acknowledgement)
        assert _filter_results(
            text,
            [SimpleNamespace(start=start, end=start + len(acknowledgement), entity_type="PERSON", score=0.85)],
        ) == []

    for text in ('Patient: "Mhmm."', 'Doctor: "Mhmm".', 'Patient: “Mhmm.”', 'Doctor: “Mhmm”.'):
        start = text.index("Mhmm")
        assert _filter_results(
            text,
            [SimpleNamespace(start=start, end=start + len("Mhmm"), entity_type="PERSON", score=0.85)],
        ) == []

    text = "Doctor: Mhmm Smith."
    start = text.index("Mhmm")
    assert _filter_results(
        text,
        [SimpleNamespace(start=start, end=start + len("Mhmm"), entity_type="PERSON", score=0.85)],
    )
    assert _filter_results(
        "Patient: Mhmm.",
        [SimpleNamespace(start=9, end=13, entity_type="LOCATION", score=0.85)],
    )


def test_mhmm_acknowledgement_filter_does_not_apply_to_generic_or_manual_redaction():
    text = "Patient replied: Mhmm."
    start = text.index("Mhmm")

    assert _filter_provider_spans(
        text,
        [Span(start=start, end=start + len("Mhmm"), entity_type="PERSON", score=0.85)],
        score_threshold=0.0,
        entities=None,
    )
    assert _filter_provider_spans(
        text,
        [Span(start=start, end=start + len("Mhmm"), entity_type="LOCATION", score=0.85)],
        score_threshold=0.0,
        entities=None,
    )
    redacted, _, mappings = apply_manual_pii_redaction(
        transcript_text=text,
        dictation_text="",
        start_index=1,
        protections=[ManualPiiProtection("PERSON", "Mhmm")],
    )
    assert redacted == "Patient replied: [PHI-1]."
    assert mappings == [{"index": 1, "type": "PERSON", "value": "Mhmm", "placeholder": "[PHI-1]"}]


def test_native_flow_suppresses_speaker_and_dose_qualified_medication_false_positives(monkeypatch):
    text = "Clinician: I take ibuprofen 200 mg, sertraline 50 mg, clarithromycin 500 mg, and a statin 20 mg. Dad Smith."
    expected = ("Clinician", "ibuprofen", "sertraline", "clarithromycin", "statin")
    results = []
    for value in expected:
        start = text.index(value)
        results.append(SimpleNamespace(
            start=start,
            end=start + len(value),
            entity_type="PERSON",
            score=0.9,
            recognition_metadata={"recognizer_name": "SpacyRecognizer"},
        ))
    # This is a known-name-shaped control: familial vocabulary must not hide a real name.
    control = "Dad Smith"
    control_start = text.index(control)
    results.append(SimpleNamespace(
        start=control_start, end=control_start + len(control), entity_type="PERSON", score=0.9,
        recognition_metadata={"recognizer_name": "SpacyRecognizer"},
    ))

    class Analyzer:
        def analyze(self, **_kwargs):
            return results

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)
    assert detection.api_provider == "native_presidio"
    assert [text[span.start:span.end] for span in detection.spans] == [control]
    assert _filter_results(text, results[:-1]) == []
    assert _filter_results(control, [SimpleNamespace(
        start=0, end=len(control), entity_type="PERSON", score=0.9,
        recognition_metadata={"recognizer_name": "SpacyRecognizer"},
    )]) == [Span(0, len(control), "PERSON", 0.9)]


def test_native_lexicon_medication_filter_uses_exact_case_insensitive_terms(monkeypatch, tmp_path):
    asset = tmp_path / "medications.json"
    asset.write_text(
        '{"generic":["metformin","amlodipine","co-amoxiclav","senna","penicillin","calpol"],'
        '"contextual":["met","ventolin","eliquis"]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(redaction_policy, "_NATIVE_MEDICATION_ASSET", asset)
    redaction_policy._native_medication_terms.cache_clear()
    redaction_policy._native_multiword_medication_pattern.cache_clear()
    redaction_policy._native_multiword_medication_words.cache_clear()

    def is_filtered(text, value, entity="PERSON"):
        start = text.index(value)
        result = SimpleNamespace(
            start=start, end=start + len(value), entity_type=entity, score=0.9,
            recognition_metadata={"recognizer_name": "SpacyRecognizer"},
        )
        return redaction_policy.is_native_false_positive_exemption(
            text, start, start + len(value), result
        )

    assert is_filtered("Patient takes METFORMIN", "METFORMIN")
    # Speaker labels are transcript structure, not evidence that the following
    # clinical answer is a person's name.
    assert is_filtered("Patient: Penicillin", "Penicillin")
    assert is_filtered("Patient has an AmlOdIpInE allergy", "AmlOdIpInE", "LOCATION")
    assert is_filtered("Ventolin is the caller's town", "Ventolin", "LOCATION")
    assert not is_filtered("Mr Senna called", "Senna")
    assert not is_filtered("My name is Metformin", "Metformin")
    assert not is_filtered("Mr Metformin attended", "Metformin")
    assert not is_filtered("Metformin Smith attended", "Metformin")
    assert not is_filtered("Metformin is my daughter", "Metformin")
    assert not is_filtered("Metformin called about the appointment", "Metformin")
    assert not is_filtered("My daughter Senna takes medication for constipation", "Senna")
    assert not is_filtered("My brother Oxygen takes Ventolin", "Oxygen")
    assert is_filtered("Calpol is the name on the bottle from my old prescription", "Calpol")
    assert not is_filtered("My name is Calpol", "Calpol")
    assert is_filtered("For diabetes, take metformin with food", "metformin")
    assert is_filtered("Oxygen is running at two litres", "Oxygen", "ORG")
    external = SimpleNamespace(
        start=len("My name is "), end=len("My name is Metformin"), entity_type="PERSON",
        score=0.9, recognition_metadata={"recognizer_name": "PatternRecognizer"},
    )
    assert not redaction_policy.is_native_false_positive_exemption(
        "My name is Metformin", external.start, external.end, external
    )
    assert not is_filtered("Patient takes Jane Smith", "Jane Smith")
    assert not is_filtered("Patient met a friend", "met")
    assert not is_filtered("Patient met 500 mg", "met")
    assert not is_filtered("Patient takes metformin 500 mg", "metformin 500")
    assert is_filtered("Patient takes ibuprofen", "ibuprofen")
    assert is_filtered("Patient takes ibuprofen 200 mg", "ibuprofen")
    assert is_filtered("The patient receives OXYGEN", "OXYGEN")
    assert not is_filtered("Medication: Amlodipine-Smith", "Amlodipine", "ORG")
    assert is_filtered("co-amoxiclav", "co-amoxiclav", "ORG")
    assert is_filtered("Eliquis", "Eliquis", "PERSON")
    assert not is_filtered("Senna", "Senna")
    assert is_filtered("For constipation I use senna tea", "senna")
    assert is_filtered("For constipation, try Senna", "Senna")
    assert is_filtered("Senna is a laxative", "Senna")
    assert is_filtered("Poo is difficult, senna may help", "senna")
    assert is_filtered("SENNA IS A LAXATIVE", "SENNA")
    assert not is_filtered("I use senna tea; Senna called", "Senna")
    assert not is_filtered("Senna has constipation", "Senna")
    assert not is_filtered("Senna called about constipation", "Senna")
    assert not is_filtered("My name is Senna; laxative", "Senna")
    assert not is_filtered("Senna is also the name my cousin uses", "Senna")
    assert not is_filtered("Dr Senna recommended a laxative", "Senna")
    assert not is_filtered("Senna Smith has constipation", "Senna")
    assert not is_filtered("The patient is called Senna and has constipation", "Senna")
    assert not is_filtered("Senna is my daughter with constipation", "Senna")
    assert not is_filtered("constipation " + ("unrelated words " * 7) + "Senna", "Senna")
    redaction_policy._native_medication_terms.cache_clear()
    redaction_policy._native_multiword_medication_pattern.cache_clear()
    redaction_policy._native_multiword_medication_words.cache_clear()


def test_native_medicine_context_exemptions_are_narrow_and_spacy_only():
    def exempt(text, value, recognizer="SpacyRecognizer"):
        start = text.index(value)
        result = SimpleNamespace(
            start=start, end=start + len(value), entity_type="PERSON", score=0.9,
            recognition_metadata={"recognizer_name": recognizer},
        )
        return redaction_policy.is_native_false_positive_exemption(
            text, start, start + len(value), result
        )

    assert exempt("Any allergies? Penicillin.", "Penicillin")
    assert exempt("Clinician: Any allergies to medicines?\nPatient: Penicillin.", "Penicillin")
    assert exempt("Allergy to what? Sulfa, I think.", "Sulfa")
    assert exempt("The patient reports an allergy to Penicillin", "Penicillin")
    assert exempt("I use Ventolin when wheezy, or Vento-lin", "Vento-lin")
    assert not exempt("Penicillin called about the appointment", "Penicillin")
    assert not exempt("My cousin Penicillin called", "Penicillin")
    assert not exempt("My name is Sulfa", "Sulfa")
    assert not exempt("My cousin Vento-lin called", "Vento-lin")
    assert not exempt("Ventolin is the name of the town, or Vento-lin", "Vento-lin")
    assert not exempt("Any allergies? Penicillin.", "Penicillin", "PatternRecognizer")


def test_native_multiword_medicine_fragments_need_immediate_action_context():
    def exempt(text, start, end, recognizer="SpacyRecognizer"):
        result = SimpleNamespace(
            start=start, end=end, entity_type="PERSON", score=0.9,
            recognition_metadata={"recognizer_name": recognizer},
        )
        return redaction_policy.is_native_false_positive_exemption(text, start, end, result)

    phrase = "I take folic acid daily"
    medicine_start = phrase.index("folic acid")
    assert exempt(phrase, medicine_start, medicine_start + len("folic"))
    assert exempt(phrase, medicine_start, len(phrase))
    label = "Medication: folic acid"
    assert exempt(label, label.index("folic"), label.index("folic") + len("folic"))
    assert not exempt("I met folic acid yesterday", 6, 11)
    unrelated_action = "I take another tablet folic acid"
    assert not exempt(unrelated_action, unrelated_action.index("folic"), unrelated_action.index("folic") + len("folic"))
    unrelated = "I take folic acid every day"
    assert not exempt(unrelated, unrelated.index("folic"), len(unrelated))
    extra_tail = "I take folic acid daily as advised"
    assert not exempt(extra_tail, extra_tail.index("folic"), len(extra_tail))
    adjacent_name = "I take Folic Acid Smith"
    assert not exempt(adjacent_name, adjacent_name.index("Folic"), adjacent_name.index("Folic") + len("Folic"))
    assert not exempt(phrase, medicine_start, medicine_start + len("folic"), "PatternRecognizer")


@pytest.mark.parametrize("medicine", ["Levothyroxine", "Dorzolamide", "Propylthiouracil"])
def test_native_spacy_exact_medicine_daily_span_uses_immediate_action_context(medicine):
    from app.services.redaction import _detect_with_presidio

    text = f"Patient takes {medicine} daily."
    start = text.index(medicine)
    end = start + len(medicine + " daily")
    result = SimpleNamespace(
        start=start, end=end, entity_type="ORGANIZATION", score=0.85,
        recognition_metadata={"recognizer_name": "SpacyRecognizer"},
    )
    assert redaction_policy.is_native_false_positive_exemption(text, start, end, result)

    detection = _detect_with_presidio(
        text, language="en", score_threshold=0.35, entities=None
    )
    assert not any(span.start < end and span.end > start for span in detection.spans)


def test_native_daily_medicine_expansion_keeps_name_and_context_guards():
    def exempt(text, value, recognizer="SpacyRecognizer"):
        start = text.index(value)
        result = SimpleNamespace(
            start=start, end=start + len(value), entity_type="ORGANIZATION", score=0.85,
            recognition_metadata={"recognizer_name": recognizer},
        )
        return redaction_policy.is_native_false_positive_exemption(
            text, start, start + len(value), result
        )

    assert not exempt("Levothyroxine daily was mentioned", "Levothyroxine daily")
    assert not exempt("Mr Levothyroxine daily attended", "Levothyroxine daily")
    assert not exempt("Patient takes Levothyroxine daily Smith", "Levothyroxine daily")
    assert not exempt("Patient takes Senna daily", "Senna daily")
    assert not exempt("Patient takes Levothyroxine daily", "Levothyroxine daily", "PatternRecognizer")


def test_native_flow_suppresses_family_relation_in_tight_family_history_exchange(monkeypatch):
    text = "Clinician: Is there any family history of heart disease?\nPatient: My Dad had heart disease."
    start = text.index("Dad")
    result = SimpleNamespace(
        start=start, end=start + len("Dad"), entity_type="PERSON", score=0.9,
        recognition_metadata={"recognizer_name": "SpacyRecognizer"},
    )

    class Analyzer:
        def analyze(self, **_kwargs):
            return [result]

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    assert _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None).spans == []


def test_native_family_history_does_not_suppress_name_after_relation_word(monkeypatch):
    text = "Clinician: Is there any family history?\nPatient: My brother Dad had heart disease."
    start = text.index("Dad")
    result = SimpleNamespace(
        start=start, end=start + len("Dad"), entity_type="PERSON", score=0.9,
        recognition_metadata={"recognizer_name": "SpacyRecognizer"},
    )

    class Analyzer:
        def analyze(self, **_kwargs):
            return [result]

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)
    assert [(text[span.start:span.end], span.entity_type) for span in detection.spans] == [
        ("Dad", "PERSON")
    ]


def test_native_family_context_does_not_filter_non_spacy_or_external_or_manual_spans(monkeypatch):
    text = "Clinician: Is there a family history of stroke?\nPatient: Dad had a stroke."
    start = text.index("Dad")
    non_spacy = SimpleNamespace(
        start=start, end=start + 3, entity_type="PERSON", score=0.9,
        recognition_metadata={"recognizer_name": "PatternRecognizer"},
    )

    class Analyzer:
        def analyze(self, **_kwargs):
            return [non_spacy]

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    assert [text[s.start:s.end] for s in _detect_with_presidio(
        text, language="en", score_threshold=0.5, entities=None
    ).spans] == ["Dad"]
    provider_span = Span(start, start + 3, "PERSON", 0.9)
    assert _filter_provider_spans(
        text, [provider_span], score_threshold=0.0, entities=None
    ) == [provider_span]
    redacted, _, mappings = apply_manual_pii_redaction(
        transcript_text=text, dictation_text="", start_index=1,
        protections=[ManualPiiProtection("PERSON", "Dad")],
    )
    assert redacted == "Clinician: Is there a family history of stroke?\nPatient: [PHI-1] had a stroke."
    assert mappings[0]["value"] == "Dad"


@pytest.mark.parametrize(("text", "date_text", "entity_type"), [
    ("The glucose result was recorded on 05/06/2026.", "05/06/2026", "DATE_TIME"),
    ("Follow-up date: 0506 2026.", "0506 2026", "PHONE_NUMBER"),
    ("Follow-up date: 5 June 2026.", "5 June 2026", "DATE_TIME"),
])
def test_native_structured_calendar_dates_remain_redacted(monkeypatch, text, date_text, entity_type):
    start = text.index(date_text)
    result = SimpleNamespace(
        start=start, end=start + len(date_text), entity_type=entity_type, score=0.9,
        recognition_metadata={"recognizer_name": "PatternRecognizer"},
    )

    class Analyzer:
        def analyze(self, **_kwargs):
            return [result]

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)
    assert [(text[span.start:span.end], span.entity_type) for span in detection.spans] == [
        (date_text, entity_type)
    ]


@pytest.mark.parametrize("date_text", [
    "six July",
    "seventh of June",
    "third of April",
    "first of May",
    "Sixth of JULY",
    "twenty-first of September",
    "twenty first of September",
    "six July 2026",
    "six May 2026",
    "seventh of June 2026",
])
def test_native_written_calendar_dates_are_redacted_as_complete_spans(date_text):
    text = f"The appointment was on {date_text}."

    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)

    assert detection.api_provider == "native_presidio"
    assert any(
        text[span.start:span.end] == date_text and span.entity_type == "DATE_TIME"
        for span in detection.spans
    )


@pytest.mark.parametrize(("text", "protected_text"), [
    ("The patient has had symptoms for six weeks.", "six weeks"),
    ("The patient was assessed today.", "today"),
    ("The patient took six mg of the medication.", "six mg"),
    ("The patient took 500 mg daily for two days.", "500 mg"),
    ("May I ask about the symptoms?", "May"),
    ("May Smith attended the clinic.", "May Smith"),
    ("The patient may return tomorrow.", "may"),
    ("One may need a referral.", "one may"),
])
def test_native_written_date_recognizer_does_not_mask_non_date_context(text, protected_text):
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)

    # Other configured recognizers may independently mark a name or number. This
    # assertion isolates the date label and ensures it does not consume the control.
    assert not any(
        span.entity_type == "DATE_TIME"
        and span.start < text.index(protected_text) + len(protected_text)
        and span.end > text.index(protected_text)
        for span in detection.spans
    )


def test_native_written_date_overlap_preserves_numeric_date_coverage(monkeypatch):
    text = "The appointment was six July to 7/7/2026."
    spans = []
    for value in ("six July", "July to 7/7/2026"):
        start = text.index(value)
        spans.append(SimpleNamespace(
            start=start, end=start + len(value), entity_type="DATE_TIME", score=0.9,
            recognition_metadata={"recognizer_name": "PatternRecognizer"},
        ))

    class Analyzer:
        def analyze(self, **_kwargs):
            return spans

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)

    for value in ("six July", "7/7/2026"):
        start = text.index(value)
        assert all(any(span.start <= position < span.end for span in detection.spans)
                   for position in range(start, start + len(value)))


def test_native_written_date_preserves_crossing_person_and_numeric_date(monkeypatch):
    text = "Appointment six July to 7/7/2026"
    person_text = "Appointment six"
    date_text = "six July"
    numeric_date_text = "July to 7/7/2026"
    person_start = text.index(person_text)
    date_start = text.index(date_text)
    numeric_start = text.index(numeric_date_text)
    results = [
        SimpleNamespace(
            start=person_start, end=person_start + len(person_text), entity_type="PERSON", score=0.9,
            recognition_metadata={"recognizer_name": "SpacyRecognizer"},
        ),
        SimpleNamespace(
            start=date_start, end=date_start + len(date_text), entity_type="DATE_TIME", score=0.99,
            recognition_metadata={"recognizer_name": "written_calendar_date"},
        ),
        SimpleNamespace(
            start=numeric_start, end=numeric_start + len(numeric_date_text), entity_type="DATE_TIME", score=0.9,
            recognition_metadata={"recognizer_name": "PatternRecognizer"},
        ),
    ]

    class Analyzer:
        def analyze(self, **_kwargs):
            return results

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)

    assert (person_text, "PERSON") in [
        (text[span.start:span.end], span.entity_type) for span in detection.spans
    ]
    for value in (date_text, "7/7/2026"):
        start = text.index(value)
        assert all(any(span.start <= position < span.end for span in detection.spans)
                   for position in range(start, start + len(value)))
    assert [span.start for span in detection.spans] == sorted(span.start for span in detection.spans)


@pytest.mark.parametrize(("text", "address_parts"), [
    ("Patient lives at 14 St John's Road, Exampleton.", ("St", "John's", "Road")),
    ("Patient lives at 8 St Mary’s Crescent, Exampleton.", ("St", "Mary’s", "Crescent")),
    ("Patient lives on Bramble Walk, Exampleton.", ("Bramble", "Walk")),
    ("Patient lives on Willow Rise, Exampleton.", ("Willow", "Rise")),
    ("Patient lives at 4 Willow Rise, Cardiff CF10 1AA.", ("Willow", "Rise", "Cardiff", "CF10 1AA")),
    ("Patient lives on Foxglove Rise, Cardiff CF11 9AB.", ("Foxglove", "Rise", "Cardiff", "CF11 9AB")),
    ("Patient lives on Bramble Walk, Leeds LS1 4AB.", ("Bramble", "Walk", "Leeds", "LS1 4AB")),
    (
        "Clinician: Can you confirm your address?\nPatient: It's Bramble Walk, Exampleton.",
        ("Bramble", "Walk"),
    ),
])
def test_native_presidio_address_recognizer_preserves_address_letters_and_digits(text, address_parts):
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)

    assert detection.api_provider == "native_presidio"
    # Existing native entities can already cover a street; their established
    # labels remain intact while custom address coverage fills any gaps.
    address_spans = detection.spans
    for part in address_parts:
        start = text.index(part)
        assert all(any(span.start <= position < span.end for span in address_spans)
                   for position in range(start, start + len(part))), part
    # A leading house number is optional for coverage; preserving the street name
    # still protects the identifying portion of a phrase when ASR loses a number.


@pytest.mark.parametrize("text", [
    "The patient was treated at Exampleton General Hospital.",
    "Walk to the public library and turn left.",
    "The patient can walk without assistance.",
    "Blood pressure is due to rise slightly.",
    "The patient is close to home.",
    "Increase the dose to 5 mg daily.",
])
def test_native_presidio_address_recognizer_does_not_add_conversational_or_public_location_masks(text):
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)

    assert not any(
        span.entity_type in {"STREET_ADDRESS_PHRASE", "UK_PRIVATE_STREET"}
        for span in detection.spans
    )


@pytest.mark.parametrize("text", [
    "Patient was treated at 10 Downing Street Hospital.",
    "Patient was seen at 20 London Road Clinic.",
])
def test_native_presidio_custom_street_selection_ignores_public_institutions(text):
    detection = _detect_with_presidio(
        text, language="en", score_threshold=0.5, entities=["UK_PRIVATE_STREET"]
    )

    assert detection.spans == []


def test_native_address_overlap_preserves_postcode_and_structured_address_across_transitive_spans(monkeypatch):
    text = "Patient address: Bramble Walk AB1 2CD"
    structured_text = "Bramble Walk"
    generic_text = "Bramble Walk AB1"
    postcode_text = "AB1 2CD"

    def result(value, entity_type, recognizer):
        start = text.index(value)
        return SimpleNamespace(
            start=start, end=start + len(value), entity_type=entity_type, score=0.9,
            recognition_metadata={"recognizer_name": recognizer},
        )

    results = [
        result(structured_text, "STREET_ADDRESS_PHRASE", "uk_private_street"),
        result(generic_text, "PERSON", "SpacyRecognizer"),
        result(postcode_text, "UK_POSTCODE", "UKPostcodeRecognizer"),
    ]

    class Analyzer:
        def analyze(self, **_kwargs):
            return results

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    detection = _detect_with_presidio(text, language="en", score_threshold=0.5, entities=None)

    # Preserve the existing generic and postcode coverage while adding the
    # structured street result, even though the three results overlap transitively.
    for value in (structured_text, postcode_text):
        start = text.index(value)
        assert all(any(span.start <= position < span.end for span in detection.spans)
                   for position in range(start, start + len(value)))
    assert [span.start for span in detection.spans] == sorted(span.start for span in detection.spans)
    assert all(left.end <= right.start for left, right in zip(detection.spans, detection.spans[1:]))


def test_native_address_overlap_does_not_restore_suppressed_generic_tails():
    from app.services.redaction import _resolve_native_address_overlaps

    spans = [
        Span(0, 4, "UK_POSTCODE", 0.9),
        Span(3, 10, "PERSON", 0.9),
        Span(9, 20, "PERSON", 0.9),
    ]

    resolved = _resolve_native_address_overlaps(spans)

    assert [(span.start, span.end, span.entity_type) for span in resolved] == [
        (0, 4, "UK_POSTCODE"),
        (9, 20, "PERSON"),
    ]


def test_native_address_overlap_preserves_full_legacy_person_coverage():
    from app.services.redaction import _resolve_native_address_overlaps

    spans = [
        Span(0, 5, "UK_PRIVATE_STREET", 0.72),
        Span(3, 10, "PERSON", 0.9),
    ]

    resolved = _resolve_native_address_overlaps(spans)

    assert [(span.start, span.end, span.entity_type) for span in resolved] == [
        (0, 3, "UK_PRIVATE_STREET"),
        (3, 10, "PERSON"),
    ]


def test_native_address_recognizer_keeps_candidates_bounded_and_evidence_local():
    assert redaction_policy.native_private_street_spans(
        "Patient lives on Bramble Walk, then walk five minutes.", []
    ) == [(17, 29)]
    assert redaction_policy.native_private_street_spans(
        "42 Bramble Walk, then walk five minutes.", []
    ) == [(3, 15)]
    confirmed = "Clinician: Can you confirm your address?\nPatient: It's Bramble Walk, Exampleton."
    confirmed_start = confirmed.index("Bramble Walk")
    assert redaction_policy.native_private_street_spans(confirmed, []) == [
        (confirmed_start, confirmed_start + len("Bramble Walk"))
    ]
    assert redaction_policy.native_private_street_spans(
        "Are you still at St John's St, Testford?", []
    ) == [(17, 29)]
    lowercase_asr = "are you still at bramble walk yes"
    assert redaction_policy.native_private_street_spans(lowercase_asr, []) == [
        (lowercase_asr.index("bramble"), lowercase_asr.index("walk") + len("walk"))
    ]
    for text in (
        "Patient lives on Foxglove Rise, Cardiff CF11 9AB.",
        "Patient lives on Bramble Walk, Leeds LS1 4AB.",
    ):
        start = text.index("Foxglove") if "Foxglove" in text else text.index("Bramble")
        comma = text.index(",", start)
        locality = "Cardiff" if "Cardiff" in text else "Leeds"
        assert redaction_policy.native_private_street_spans(text, []) == [
            (start, comma + 2 + len(locality))
        ]
    assert redaction_policy.native_private_street_spans(
        "Patient address: Bramble Walk. Then Green Park has a clinic.", []
    ) == [(17, 29)]
    for text in (
        "we have your address yes she can walk today",
        "The patient can walk 2 miles to home.",
        "There was a blood pressure rise in room 6.",
        "Still at least able to walk.",
        "still at work then went for a walk",
        "Patient was treated at 10 Downing Street Hospital.",
        "Patient was seen at 20 London Road Clinic.",
    ):
        assert redaction_policy.native_private_street_spans(text, []) == [], text


def test_native_presidio_private_street_entity_selection_is_safe_and_keeps_empty_list_behavior(monkeypatch):
    text = "Patient address: Bramble Walk"
    requested_entities = []
    postcode_start = text.index("Bramble") + len("Bramble Walk ")

    class Analyzer:
        def analyze(self, *, entities, **_kwargs):
            requested_entities.append(entities)
            return [SimpleNamespace(
                start=0, end=len("Patient"), entity_type="PERSON", score=0.9,
                recognition_metadata={"recognizer_name": "SpacyRecognizer"},
            )] if not entities else []

    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (Analyzer(), {}))
    empty_selection = _detect_with_presidio(
        text, language="en", score_threshold=0.5, entities=[]
    )
    assert empty_selection.spans == [Span(0, len("Patient"), "PERSON", 0.9)]
    assert requested_entities[-1] == []

    class PostcodeAnalyzer:
        def analyze(self, *, entities, **_kwargs):
            requested_entities.append(entities)
            return [SimpleNamespace(
                start=postcode_start, end=postcode_start + len("AB1 2CD"),
                entity_type="UK_POSTCODE", score=0.9,
                recognition_metadata={"recognizer_name": "UKPostcodeRecognizer"},
            )] if "UK_POSTCODE" in entities else []

    # Keep postcode evidence in the analyzer pass while returning only the
    # explicitly requested custom street entity.
    text_with_postcode = "Patient address: Bramble Walk AB1 2CD"
    postcode_start = text_with_postcode.index("AB1 2CD")
    monkeypatch.setattr("app.services.redaction._redaction_runtime", lambda: (PostcodeAnalyzer(), {}))
    selected = _detect_with_presidio(
        text_with_postcode, language="en", score_threshold=0.5, entities=["UK_PRIVATE_STREET"]
    )
    assert requested_entities[-1] == ["UK_POSTCODE"]
    assert [(span.entity_type, text_with_postcode[span.start:span.end]) for span in selected.spans] == [
        ("UK_PRIVATE_STREET", "Bramble Walk")
    ]

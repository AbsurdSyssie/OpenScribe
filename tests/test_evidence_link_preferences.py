"""Unit tests of evidence-link preference serialization (no provider calls)."""
from app.schemas.preferences import UserAppPreferencesUpsert
from app.services.preferences import _serialize_preferences_payload


def test_default_evidence_links_opt_out():
    payload = UserAppPreferencesUpsert()
    assert payload.evidence_links_enabled is False
    assert "evidence_links_enabled" not in payload.model_fields_set
    assert "evidence_links_enabled" not in _serialize_preferences_payload(payload)


def test_explicit_evidence_links_opt_in():
    payload = UserAppPreferencesUpsert(evidence_links_enabled=True)
    assert _serialize_preferences_payload(payload)["evidence_links_enabled"] is True


def test_explicit_evidence_links_opt_out_is_distinguishable():
    payload = UserAppPreferencesUpsert(evidence_links_enabled=False)
    assert "evidence_links_enabled" in payload.model_fields_set
    assert "evidence_links_enabled" not in _serialize_preferences_payload(payload)

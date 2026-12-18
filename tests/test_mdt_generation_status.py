"""Content-free response and query bounds for MDT generation status."""
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models import GeneratedDocumentStatus
from app.routes.mdt_generation_api import (
    AutomaticGenerationIntent,
    PatientDraftGenerationStatus,
    PatientDraftGenerationStatusList,
)
from app.services import mdt_generation_status


def test_status_projection_is_allowlisted_and_bounded():
    meeting_id = uuid4()
    patient_id = uuid4()
    draft_id = uuid4()
    created_at = datetime(2026, 12, 11, tzinfo=timezone.utc)
    row = PatientDraftGenerationStatus(
        draft_id=draft_id, status="failed", created_at=created_at,
        failure_category="unknown",
    )
    automatic = AutomaticGenerationIntent(
        automatic_state="pending", automatic_due_at=created_at,
        automatic_switch_revision=4,
    )
    projection = PatientDraftGenerationStatusList(
        meeting_id=meeting_id, patient_id=patient_id,
        automatic_work=[automatic], items=[row],
    )
    assert set(projection.model_dump()) == {
        "meeting_id", "patient_id", "automatic_work", "items",
        "incomplete_generation_available", "incomplete_switch_revision",
    }
    assert projection.incomplete_generation_available is False
    assert projection.incomplete_switch_revision is None
    assert projection.items[0].status == "failed"
    assert projection.items[0].failure_category == "unknown"
    assert projection.automatic_work[0].automatic_state == "pending"
    assert projection.automatic_work[0].automatic_switch_revision == 4
    with pytest.raises(ValidationError):
        PatientDraftGenerationStatus.model_validate({
            "draft_id": draft_id, "status": "failed", "created_at": created_at,
            "provider_error": "Synthetic secret detail",
        })
    assert PatientDraftGenerationStatus(draft_id=draft_id, status="processing", created_at=created_at).status == "processing"
    with pytest.raises(ValidationError):
        PatientDraftGenerationStatus(draft_id=draft_id, status="provider_submitted", created_at=created_at)
    with pytest.raises(ValidationError):
        PatientDraftGenerationStatus(
            draft_id=draft_id, status="failed", created_at=created_at,
            failure_category="provider_error",
        )


def test_status_service_uses_review_scope_and_limits_query_to_25(monkeypatch):
    owner = SimpleNamespace(id=uuid4())
    root = SimpleNamespace(id=uuid4())
    meeting_id = uuid4()
    patient_id = uuid4()
    created_at = datetime(2026, 12, 11, tzinfo=timezone.utc)
    document = SimpleNamespace(
        id=uuid4(), status=GeneratedDocumentStatus.ready, created_at=created_at,
        error_code=None, provider_error_code=None, provider_http_status=None,
    )
    seen_scope = {}

    def review_scope(db, **scope):
        seen_scope.update(scope)
        return root

    class Result:
        def all(self):
            return [document]

    class SessionStub:
        statement = None

        def execute(self, statement):
            self.statement = statement
            return Result()

        def scalars(self, statement):
            self.intent_statement = statement
            return SimpleNamespace(all=lambda: [])

    monkeypatch.setattr(mdt_generation_status, "_review_scope", review_scope)
    db = SessionStub()
    result = mdt_generation_status.list_mdt_patient_generation_statuses(
        db, owner=owner, transcript_id=root.id, meeting_id=meeting_id,
        patient_id=patient_id,
    )
    assert seen_scope == {
        "transcript_id": root.id, "meeting_id": meeting_id,
        "patient_id": patient_id, "owner": owner, "guest": None,
    }
    assert db.statement._limit_clause.value == 25
    assert list(db.statement.selected_columns.keys()) == [
        "id", "status", "created_at", "error_code", "provider_error_code", "provider_http_status",
    ]
    assert db.intent_statement._limit_clause.value == 10
    assert result == {
        "meeting_id": meeting_id, "patient_id": patient_id,
        "automatic_work": [],
        "items": [{
            "draft_id": document.id, "status": "ready", "created_at": created_at,
            "failure_category": None,
        }],
    }


def test_failed_status_classifies_unauthorized_provider_without_error_code(monkeypatch):
    owner = SimpleNamespace(id=uuid4())
    root = SimpleNamespace(id=uuid4())
    meeting_id = uuid4()
    patient_id = uuid4()
    created_at = datetime(2026, 12, 11, tzinfo=timezone.utc)
    document = SimpleNamespace(
        id=uuid4(), status=GeneratedDocumentStatus.failed, created_at=created_at,
        error_code=None, provider_error_code=None, provider_http_status=401,
    )

    monkeypatch.setattr(mdt_generation_status, "_review_scope", lambda *_a, **_kw: root)

    class SessionStub:
        statement = None

        def execute(self, statement):
            self.statement = statement
            return SimpleNamespace(all=lambda: [document])

        def scalars(self, statement):
            self.intent_statement = statement
            return SimpleNamespace(all=lambda: [])

    db = SessionStub()
    result = mdt_generation_status.list_mdt_patient_generation_statuses(
        db, owner=owner, transcript_id=root.id, meeting_id=meeting_id,
        patient_id=patient_id,
    )
    assert list(db.statement.selected_columns.keys()) == [
        "id", "status", "created_at", "error_code", "provider_error_code", "provider_http_status",
    ]
    assert db.intent_statement._limit_clause.value == 10
    assert result["items"] == [{
        "draft_id": document.id,
        "status": "failed",
        "created_at": created_at,
        "failure_category": "configuration",
    }]

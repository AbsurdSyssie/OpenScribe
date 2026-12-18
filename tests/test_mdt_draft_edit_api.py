"""Host-only MDT draft editing stays patient and revision scoped."""
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.routes.mdt_draft_review_api import MDTDraftEditRequest
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_timeline import select_mdt_patient
from app.models import GeneratedDocument, GeneratedDocumentSection, TemplateMode, utcnow
from tests.test_mdt_control_api import _host_setup
from tests.test_mdt_draft_review import _draft
from app.services.templates import set_generated_document_section_text


def test_mdt_edit_request_cannot_mutate_titles_or_section_metadata():
    valid = {
        "expected_updated_at": utcnow().isoformat(),
        "sections": [{"section_key": "history", "text": "Synthetic revised text"}],
    }
    MDTDraftEditRequest.model_validate(valid)
    with pytest.raises(ValidationError):
        MDTDraftEditRequest.model_validate({**valid, "title": "Synthetic title"})
    with pytest.raises(ValidationError):
        MDTDraftEditRequest.model_validate({
            **valid, "sections": [{"section_key": "history", "section_order": 0, "text": "x"}],
        })


def test_host_edit_is_scoped_to_room_patient_epoch_and_expected_revision(
    client, db_session, make_team, make_user,
):
    owner, _terms = _host_setup(client, db_session, make_team, make_user)
    room = create_mdt_meeting(
        db_session, owner, name="Synthetic editing room", meeting_date=utcnow().date(),
    )
    keys = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **keys)["controller_epoch"]
    patient_a = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient A",
    )["id"]
    patient_b = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient B",
    )["id"]
    draft_a = _draft(db_session, owner, room, patient_a, 1, "Synthetic original A")
    draft_b = _draft(db_session, owner, room, patient_b, 1, "Synthetic original B")
    db_session.commit()

    base = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/patients"
    path_a = f"{base}/{patient_a}/drafts/{draft_a}/edit"
    headers = {"X-MDT-Controller-Epoch": str(epoch)}
    read = client.get(path_a)
    assert read.status_code == 200
    assert read.headers["cache-control"] == "no-store"
    assert read.json()["text"] == "Synthetic original A"
    assert read.json()["sections"] == []
    revision = read.json()["updated_at"]

    saved = client.patch(path_a, headers=headers, json={
        "expected_updated_at": revision,
        "edited_output_text": "Synthetic reviewed A",
    })
    assert saved.status_code == 200
    assert saved.json()["text"] == "Synthetic reviewed A"
    assert saved.json()["updated_at"] != revision

    stale = client.patch(path_a, headers=headers, json={
        "expected_updated_at": revision,
        "edited_output_text": "Synthetic stale overwrite",
    })
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "mdt_draft_stale"
    assert client.get(f"{base}/{patient_a}/drafts/{draft_b}/edit").status_code == 404

    # A reconnect fences the old epoch even with a current document revision.
    new_epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, takeover=True, **keys,
    )["controller_epoch"]
    fenced = client.patch(path_a, headers=headers, json={
        "expected_updated_at": saved.json()["updated_at"],
        "edited_output_text": "Synthetic stale controller",
    })
    assert fenced.status_code == 409
    assert fenced.json()["error"]["code"] == "mdt_host_controller_stale"

    select_mdt_patient(
        db_session, actor_user_id=owner.id, controller_epoch=new_epoch,
        selected_patient_id=patient_b, **keys,
    )
    transition_capture(
        db_session, actor_user_id=owner.id, controller_epoch=new_epoch,
        action="start", **keys,
    )
    db_session.commit()
    locked = client.get(path_a)
    assert locked.status_code == 409
    assert locked.json()["error"]["code"] == "mdt_patient_workspace_locked"


def test_structured_edit_preserves_saved_section_keys_labels_and_order(
    client, db_session, make_team, make_user,
):
    owner, _terms = _host_setup(client, db_session, make_team, make_user)
    room = create_mdt_meeting(
        db_session, owner, name="Synthetic structured edit room", meeting_date=utcnow().date(),
    )
    keys = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **keys)["controller_epoch"]
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic structured patient",
    )["id"]
    draft_id = _draft(db_session, owner, room, patient_id, 1, "Synthetic structured source")
    document = db_session.get(GeneratedDocument, draft_id)
    document.document_mode = TemplateMode.structured
    document.structured_section_definitions_json = {
        "profile": "synthetic",
        "sections": [
            {"section_key": "history", "section_label": "History", "section_order": 4},
            {"section_key": "plan", "section_label": "Plan", "section_order": 9},
        ],
    }
    for section_key, label, order, text in (
        ("history", "History", 4, "Synthetic history"),
        ("plan", "Plan", 9, "Synthetic plan"),
    ):
        section = GeneratedDocumentSection(
            id=uuid4(), generated_document_id=document.id,
            section_key=section_key, section_label=label, section_order=order,
            original_text_encrypted="", edited_text_encrypted="", is_edited=False,
        )
        document.sections.append(section)
        set_generated_document_section_text(
            db_session, section=section, field="original_text_encrypted",
            owner_user_id=owner.id, plaintext=text,
        )
        set_generated_document_section_text(
            db_session, section=section, field="edited_text_encrypted",
            owner_user_id=owner.id, plaintext="",
        )
    db_session.commit()

    path = (f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}"
            f"/patients/{patient_id}/drafts/{draft_id}/edit")
    headers = {"X-MDT-Controller-Epoch": str(epoch)}
    initial = client.get(path)
    assert initial.status_code == 200
    before = initial.json()
    assert before["text"] is None
    assert before["sections"] == [
        {"section_key": "history", "label": "History", "section_order": 4,
         "text": "Synthetic history"},
        {"section_key": "plan", "label": "Plan", "section_order": 9,
         "text": "Synthetic plan"},
    ]

    saved = client.patch(path, headers=headers, json={
        "expected_updated_at": before["updated_at"],
        "sections": [
            {"section_key": "plan", "text": "Synthetic revised plan"},
            {"section_key": "history", "text": "Synthetic revised history"},
        ],
    })
    assert saved.status_code == 200
    assert saved.json()["sections"] == [
        {"section_key": "history", "label": "History", "section_order": 4,
         "text": "Synthetic revised history"},
        {"section_key": "plan", "label": "Plan", "section_order": 9,
         "text": "Synthetic revised plan"},
    ]
    stale = client.patch(path, headers=headers, json={
        "expected_updated_at": before["updated_at"],
        "sections": [
            {"section_key": "history", "text": "Synthetic stale history"},
            {"section_key": "plan", "text": "Synthetic stale plan"},
        ],
    })
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "mdt_draft_stale"

    db_session.refresh(document)
    assert [(section.section_key, section.section_label, section.section_order)
            for section in document.sections] == [
        ("history", "History", 4), ("plan", "Plan", 9),
    ]

from datetime import timedelta
from pathlib import Path
import runpy
from uuid import uuid4

import pytest

from app.models import AttemptOutcome, utcnow
from app.errors import AppError
from app.models_mdt_assignments import MDTResultAssignmentRevision
from app.services.content_crypto import is_encrypted_envelope
from app.services.mdt_assignment_ranges import (
    AssignmentRange, NoPatientSelected, NotPatientRelated, StaleAssignmentRevision,
    reassign_text_range, validate_assignment_partition,
)
from app.services.mdt_assignments import (
    extract_mdt_patient_source, read_mdt_result_assignments, reassign_mdt_text_range,
)
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_control import transition_capture
from app.services.mdt_rooms import add_mdt_patient
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_timeline import select_mdt_patient, undo_mdt_patient_switch
from tests.test_mdt_results import _accepted_receipt, _persist_args
from app.services.quotas import settle_provider_attempt_audio


def test_assignment_migration_and_cascade_contract():
    migration = runpy.run_path(str(Path(__file__).parents[1] / "alembic/versions/mdt20261211h_add_mdt_assignment_revisions.py"))
    assert migration["revision"] == "mdt20261211h"
    assert migration["down_revision"] == "mdt20261211g"
    assert any(str(fk.ondelete).upper() == "CASCADE" for fk in MDTResultAssignmentRevision.__table__.foreign_keys)


def test_range_partition_uses_unicode_codepoints_and_preserves_unselected_text():
    text = "A🙂e\u0301Z"
    initial = (AssignmentRange(0, len(text), None),)
    selected = reassign_text_range(
        text, initial, start=1, end=2, new_label=uuid4(), expected_revision=0, current_revision=0,
    )
    assert text[selected[1].start:selected[1].end] == "🙂"
    assert text[:selected[1].start] == "A"
    assert validate_assignment_partition(text, selected) == selected
    with pytest.raises(StaleAssignmentRevision):
        reassign_text_range(text, selected, start=0, end=1, new_label=NoPatientSelected.value,
                            expected_revision=0, current_revision=1)


def test_labels_distinguish_unknown_no_patient_and_exclusion():
    text = "abc"
    rows = (AssignmentRange(0, 1, None), AssignmentRange(1, 2, NoPatientSelected.value),
            AssignmentRange(2, 3, NotPatientRelated.value))
    assert validate_assignment_partition(text, rows) == rows


def test_assignment_revisions_encrypted_and_patient_fingerprint_isolated(db_session, make_user):
    owner = make_user(email=f"mdt-assignment-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Alpha beta."),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds, outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    patient_a = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic A")["id"]
    patient_b = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic B")["id"]
    controller_epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    first = reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
        start=0, end=5, new_label=patient_a, expected_revision=0,
    )
    no_patient = reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
        start=5, end=11, new_label=NoPatientSelected.value, expected_revision=first["revision"],
    )
    no_patient_readback = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id,
    )
    assert any(row["status"] == "no_patient_selected" for row in no_patient_readback["ranges"])
    excluded = reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
        start=5, end=11, new_label=NotPatientRelated.value, expected_revision=no_patient["revision"],
    )
    excluded_readback = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id,
    )
    assert any(row["status"] == "not_patient_related" for row in excluded_readback["ranges"])
    assignment_rows = db_session.query(MDTResultAssignmentRevision).filter_by(result_id=result.id).order_by(
        MDTResultAssignmentRevision.revision,
    ).all()
    assert len(assignment_rows) == 3
    assert all(is_encrypted_envelope(row.ranges_encrypted) for row in assignment_rows)
    db_session.commit()
    source_a = extract_mdt_patient_source(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_a,
    )
    source_b = extract_mdt_patient_source(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_b,
    )
    assert source_a["text"] == "Alpha"
    assert source_b["text"] == ""
    beta_only = reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
        start=5, end=11, new_label=patient_b, expected_revision=excluded["revision"],
    )
    assert beta_only["affected_patient_ids"] == [str(patient_b)]
    db_session.commit()
    unchanged_a = extract_mdt_patient_source(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_a,
    )
    assert unchanged_a["source_fingerprint"] == source_a["source_fingerprint"]
    second = reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
        start=0, end=5, new_label=patient_b, expected_revision=beta_only["revision"],
    )
    db_session.commit()
    assert second["affected_patient_ids"] == sorted([str(patient_a), str(patient_b)])
    moved_a = extract_mdt_patient_source(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_a,
    )
    moved_b = extract_mdt_patient_source(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_b,
    )
    assert moved_a["source_fingerprint"] != source_a["source_fingerprint"]
    assert moved_b["source_fingerprint"] != source_b["source_fingerprint"]
    readback = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id,
    )
    assert readback["text"] == "Alpha beta."


    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller_epoch,
        selected_patient_id=patient_b,
    )
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller_epoch, action="start",
    )
    latest_revision = second["revision"]
    excluded_active = reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
        start=0, end=5, new_label=NotPatientRelated.value, expected_revision=latest_revision,
    )
    with pytest.raises(AppError) as cannot_restore_during_capture:
        reassign_mdt_text_range(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
            start=0, end=5, new_label=patient_b, expected_revision=excluded_active["revision"],
        )
    assert cannot_restore_during_capture.value.code == "mdt_patient_workspace_locked"


def test_closed_owner_can_correct_assignment_without_controller_but_not_stale_or_open_room(
    db_session, make_user,
):
    from app.services.mdt_control import close_mdt_meeting

    owner = make_user(email=f"mdt-closed-assignment-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Synthetic phrase."),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient",
    )["id"]
    epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    close_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
    )
    db_session.commit()
    closed = reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=None,
        closed_owner=True, start=0, end=len("Synthetic phrase."), new_label=patient_id,
        expected_revision=0,
    )
    assert closed["revision"] == 1
    with pytest.raises(AppError):
        reassign_mdt_text_range(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=epoch,
            closed_owner=True, start=0, end=1, new_label=None, expected_revision=1,
        )
    with pytest.raises(StaleAssignmentRevision):
        reassign_mdt_text_range(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=None,
            closed_owner=True, start=0, end=1, new_label=None, expected_revision=0,
        )


def test_a_to_b_undo_reconciles_saved_provisional_assignments(db_session, make_user):
    owner = make_user(email=f"mdt-assignment-undo-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Synthetic boundary speech."),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    patient_a = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic A",
    )["id"]
    patient_b = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic B",
    )["id"]
    start = utcnow() + timedelta(seconds=10)
    epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=start,
    )["controller_epoch"]
    switch_at = start + timedelta(milliseconds=10)
    undone_at = start + timedelta(seconds=1)
    receipt.coverage_first_earliest_at = start
    receipt.coverage_last_latest_at = start + timedelta(seconds=2)
    db_session.commit()
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, selected_patient_id=patient_a,
        now=start + timedelta(milliseconds=1),
    )
    departed = select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, selected_patient_id=patient_b,
        now=switch_at,
    )
    corrected = undo_mdt_patient_switch(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        expected_revision=departed["revision"], now=undone_at,
    )
    assert corrected["selected_patient_id"] == patient_a
    assert corrected["revision"] > departed["revision"]

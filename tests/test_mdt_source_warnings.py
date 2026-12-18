"""Content-free MDT patient source revision and stale-draft warnings."""
from uuid import uuid4

import pytest

from app.errors import AppError
from app.models import AttemptOutcome, GeneratedDocument, utcnow
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_snapshots import MDTPatientSnapshotSegment, MDTPatientSourceSnapshot
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.quotas import settle_provider_attempt_audio
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_draft_review import read_ready_mdt_patient_draft
from app.services.mdt_rooms import add_mdt_patient
from app.services.mdt_source_warnings import (
    bump_mdt_patient_source_revisions, mark_mdt_assignment_changed_snapshots,
)
from app.services.mdt_results import persist_mdt_transcription_result
from tests.test_mdt_draft_review import _draft
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_source_revision_projection_and_legacy_unknown_state(
    db_session, make_team, make_user,
):
    team = make_team(name=f"MDT source warnings {uuid4()}")
    owner = make_user(email=f"mdt-source-warning-{uuid4()}@example.com", team=team)
    room, _source, _receipt, _job, _attempt = _accepted_receipt(db_session, owner)
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic warning patient",
    )["id"]
    acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )
    draft_id = _draft(db_session, owner, room, patient_id, 1, "Synthetic saved source")
    document = db_session.get(GeneratedDocument, draft_id)
    snapshot = db_session.get(MDTPatientSourceSnapshot, document.mdt_patient_source_snapshot_id)
    captured_revision = snapshot.patient_source_change_revision
    db_session.commit()

    current = read_ready_mdt_patient_draft(
        db_session, owner=owner, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_id, draft_id=draft_id,
    )
    assert current["source_changed"] is False
    assert current["source_status_unknown"] is False
    assert current["patient_assignment_changed"] is False

    assert bump_mdt_patient_source_revisions(
        db_session, meeting_id=room["meeting_id"], patient_ids=[patient_id, patient_id],
    ) == {patient_id: captured_revision + 1}
    db_session.commit()
    changed = read_ready_mdt_patient_draft(
        db_session, owner=owner, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_id, draft_id=draft_id,
    )
    assert changed["source_changed"] is True
    assert changed["source_status_unknown"] is False

    legacy_id = _draft(db_session, owner, room, patient_id, 2, "Synthetic legacy source")
    legacy_document = db_session.get(GeneratedDocument, legacy_id)
    db_session.get(MDTPatientSourceSnapshot, legacy_document.mdt_patient_source_snapshot_id).patient_source_change_revision = None
    db_session.commit()
    legacy = read_ready_mdt_patient_draft(
        db_session, owner=owner, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_id, draft_id=legacy_id,
    )
    assert legacy["source_changed"] is None
    assert legacy["source_status_unknown"] is True

    with pytest.raises(AppError) as wrong_room:
        bump_mdt_patient_source_revisions(
            db_session, meeting_id=uuid4(), patient_ids=[patient_id],
        )
    assert wrong_room.value.code == "mdt_patient_not_found"


def test_assignment_move_warning_marks_only_overlapping_old_patient_snapshots(
    db_session, make_team, make_user,
):
    team = make_team(name=f"MDT assignment warning {uuid4()}")
    owner = make_user(email=f"mdt-assignment-warning-{uuid4()}@example.com", team=team)
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    patient_a = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient A",
    )["id"]
    patient_b = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient B",
    )["id"]
    result, _replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="ABCDEFGHIJ"),
    )

    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds, outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    control_scope = dict(
        actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    epoch = acquire_host_controller(db_session, **control_scope)["controller_epoch"]
    def reassign(label, revision):
        reassign_mdt_text_range(
            db_session, **control_scope, controller_epoch=epoch, result_id=result.id,
            start=2, end=4, new_label=label, expected_revision=revision,
        )

    reassign(patient_a, 0)
    db_session.commit()

    def snapshot(patient_id, revision, start, end):
        row_id = uuid4()
        header = MDTPatientSourceSnapshot(
            id=row_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            patient_id=patient_id, source_revision=revision, source_fingerprint="a" * 64,
            patient_source_change_revision=0, patient_assignment_changed=False,
        )
        db_session.add(header)
        db_session.flush()
        db_session.add(MDTPatientSnapshotSegment(
            id=uuid4(), snapshot_id=row_id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], result_id=result.id, source_id=source.id,
            segment_order=0, start_offset=start, end_offset=end, assignment_revision=0,
            source_segment_fingerprint="b" * 64,
        ))
        return row_id

    overlapping_old = snapshot(patient_a, 1, 0, 5)
    nonoverlapping_old = snapshot(patient_a, 2, 5, 10)
    destination_version = snapshot(patient_b, 1, 0, 10)
    db_session.commit()

    reassign(None, 1)
    db_session.commit()
    assert db_session.get(MDTPatientSourceSnapshot, overlapping_old).patient_assignment_changed is False

    reassign(patient_b, 2)
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(MDTPatientSourceSnapshot, overlapping_old).patient_assignment_changed is True
    assert db_session.get(MDTPatientSourceSnapshot, nonoverlapping_old).patient_assignment_changed is False
    assert db_session.get(MDTPatientSourceSnapshot, destination_version).patient_assignment_changed is False

    assert db_session.get(MDTPatientAgendaEntry, patient_a).source_change_revision == 2
    assert db_session.get(MDTPatientAgendaEntry, patient_b).source_change_revision == 1
    reassign(patient_b, 3)
    db_session.commit()
    assert db_session.get(MDTPatientAgendaEntry, patient_b).source_change_revision == 1

    # The marker is sticky and idempotent for later edits to the same span.
    assert mark_mdt_assignment_changed_snapshots(
        db_session, meeting_id=room["meeting_id"], result_id=result.id,
        start=2, end=4, new_patient_id=patient_b,
    ) == 0

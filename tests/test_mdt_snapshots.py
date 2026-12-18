from pathlib import Path
import inspect
import runpy
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.models import GeneratedDocument, Transcript, TranscriptVersion, utcnow
from app.errors import AppError
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_snapshots import (
    MDTPatientSourceSnapshot, MDTPatientSnapshotPayload, MDTPatientSnapshotSegment,
)
from app.models_mdt import MDTMeeting
from app.models_mdt_assignments import MDTResultAssignmentRevision


def _constraint(table, name):
    return next(item for item in table.constraints if item.name == name)


def test_snapshot_migration_follows_assignments_and_has_safe_downgrade():
    path = Path(__file__).parents[1] / "alembic/versions/mdt20261211i_add_patient_source_snapshots.py"
    migration = runpy.run_path(str(path))
    assert migration["revision"] == "mdt20261211i"
    assert migration["down_revision"] == "mdt20261211h"
    assert "Cannot downgrade MDT source snapshots" in inspect.getsource(migration["downgrade"])
    downgrade = inspect.getsource(migration["downgrade"])
    assert "ACCESS EXCLUSIVE MODE" in downgrade


def test_attribution_snapshot_migration_follows_review_workspace_and_is_guarded():
    path = Path(__file__).parents[1] / "alembic/versions/mdt20261217f_snapshot_attribution.py"
    migration = runpy.run_path(str(path))
    assert migration["revision"] == "mdt20261217f"
    assert migration["down_revision"] == "mdt20261217e"
    downgrade = inspect.getsource(migration["downgrade"])
    assert "attribution_encrypted IS NOT NULL" in downgrade
    assert "attribution_revision <> 0" in downgrade


def test_mdt_workflow_migrations_are_linear_and_f_is_the_head():
    repo = Path(__file__).parents[1]
    expected = [
        ("mdt20261217a", "mdt20261212u"),
        ("mdt20261217b", "mdt20261217a"),
        ("mdt20261217c", "mdt20261217b"),
        ("mdt20261217d", "mdt20261217c"),
        ("mdt20261217e", "mdt20261217d"),
        ("mdt20261217f", "mdt20261217e"),
    ]
    for revision, parent in expected:
        path = next((repo / "alembic/versions").glob(f"{revision}_*.py"))
        migration = runpy.run_path(str(path))
        assert migration["revision"] == revision
        assert migration["down_revision"] == parent
    script = ScriptDirectory.from_config(Config(str(repo / "alembic.ini")))
    assert script.get_heads() == ["mdt20261217f"]


def test_generated_documents_have_exactly_one_root_bound_source():
    check = _constraint(GeneratedDocument.__table__, "ck_generated_documents_exactly_one_source")
    assert "transcript_version_id IS NOT NULL" in str(check.sqltext)
    assert "mdt_patient_source_snapshot_id IS NOT NULL" in str(check.sqltext)
    ordinary = _constraint(GeneratedDocument.__table__, "fk_generated_documents_transcript_version_root")
    mdt = _constraint(GeneratedDocument.__table__, "fk_generated_documents_mdt_snapshot_root")
    assert {element.parent.name for element in ordinary.elements} == {"transcript_version_id", "transcript_id"}
    assert {element.parent.name for element in mdt.elements} == {"mdt_patient_source_snapshot_id", "transcript_id"}
    assert TranscriptVersion.__table__.c.transcript_id.nullable is False
    assert GeneratedDocument.__table__.c.transcript_version_id.nullable is True
    assert GeneratedDocument.__table__.c.mdt_patient_source_snapshot_id.nullable is True


def test_snapshot_header_and_segment_enforce_same_root_meeting_source_and_patient():
    header = MDTPatientSourceSnapshot.__table__
    assert _constraint(header, "fk_mdt_patient_snapshot_meeting_root") is not None
    assert _constraint(header, "fk_mdt_patient_snapshot_patient_meeting") is not None
    assert {tuple(column.name for column in c.columns) for c in MDTMeeting.__table__.constraints if c.name == "uq_mdt_meetings_id_transcript"} == {
        ("id", "transcript_id"),
    }
    segment = MDTPatientSnapshotSegment.__table__
    assert _constraint(segment, "fk_mdt_patient_snapshot_segment_snapshot_scope") is not None
    assert _constraint(segment, "fk_mdt_patient_snapshot_segment_result_scope") is not None
    assert _constraint(segment, "fk_mdt_patient_snapshot_segment_source_scope") is not None
    assert any(
        tuple(column.name for column in c.columns) == ("id", "transcript_id", "meeting_id", "source_id")
        for c in MDTTranscriptionResult.__table__.constraints if c.name == "uq_mdt_transcription_results_scope_source"
    )


def test_result_removal_cascades_only_private_segment_payload():
    segment_fk = _constraint(MDTPatientSnapshotSegment.__table__, "fk_mdt_patient_snapshot_segment_result_scope")
    payload_fk = next(fk for fk in MDTPatientSnapshotPayload.__table__.foreign_keys if fk.parent.name == "segment_id")
    assert segment_fk.ondelete == "CASCADE"
    assert payload_fk.ondelete == "CASCADE"
    assert "payload_encrypted" in MDTPatientSnapshotPayload.__table__.c
    assert "source_fingerprint" in MDTPatientSourceSnapshot.__table__.c
    assert "source_segment_fingerprint" in MDTPatientSnapshotSegment.__table__.c
    assert "text" not in MDTPatientSnapshotSegment.__table__.c
    assert _constraint(MDTPatientSnapshotSegment.__table__, "ck_mdt_patient_snapshot_segment_order_bounded") is not None
    assert _constraint(MDTPatientSnapshotSegment.__table__, "ck_mdt_patient_snapshot_segment_offsets") is not None


def test_result_delete_removes_snapshot_payload_but_keeps_ready_document_and_patient_header(
    db_session, make_user, make_generated_document,
):
    from app.models import GeneratedDocumentStatus
    from app.models_mdt_snapshots import MDTPatientSourceSnapshot, MDTPatientSnapshotPayload, MDTPatientSnapshotSegment
    from app.services.content_crypto import encrypt_text_for_owner
    from app.services.mdt_results import persist_mdt_transcription_result
    from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
    from app.services.quotas import settle_provider_attempt_audio
    from app.models import AttemptOutcome
    from tests.test_mdt_results import _accepted_receipt, _persist_args

    owner = make_user(email=f"mdt-snapshot-cascade-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Synthetic assigned phrase."),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds, outcome=AttemptOutcome.succeeded,
    )
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient",
    )["id"]
    snapshot_id = uuid4()
    segment_id = uuid4()
    db_session.add(MDTPatientSourceSnapshot(
        id=snapshot_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, source_revision=1, source_fingerprint="a" * 64,
    ))
    db_session.flush()
    db_session.add(MDTPatientSnapshotSegment(
        id=segment_id, snapshot_id=snapshot_id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, source_id=source.id,
        segment_order=0, start_offset=0, end_offset=26, assignment_revision=1,
        source_segment_fingerprint="b" * 64,
    ))
    db_session.flush()
    db_session.add(MDTPatientSnapshotPayload(
        segment_id=segment_id,
        payload_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_patient_snapshot_payloads",
            field="payload_encrypted", record_id=segment_id, plaintext="Synthetic assigned phrase.",
        ),
    ))
    transcript = db_session.get(Transcript, room["transcript_id"])
    version_id = uuid4()
    version = TranscriptVersion(
        id=version_id,
        transcript_id=transcript.id, version_no=1,
        text_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="transcript_versions", field="text_encrypted",
            record_id=version_id, plaintext="Synthetic source.",
        ),
        created_at=utcnow(),
    )
    db_session.add(version)
    db_session.commit()

    document = make_generated_document(owner=owner, transcript=transcript, transcript_version=version)
    document.transcript_version_id = None
    document.mdt_patient_source_snapshot_id = snapshot_id
    db_session.commit()
    assert document.status is GeneratedDocumentStatus.ready

    db_session.delete(result)
    db_session.commit()
    assert db_session.get(MDTPatientSnapshotPayload, segment_id) is None
    assert db_session.get(MDTPatientSnapshotSegment, segment_id) is None
    header = db_session.get(MDTPatientSourceSnapshot, snapshot_id)
    assert header is not None and header.patient_id == patient_id
    surviving_document = db_session.get(GeneratedDocument, document.id)
    assert surviving_document is not None
    assert surviving_document.status is GeneratedDocumentStatus.ready
    assert surviving_document.mdt_patient_source_snapshot_id == snapshot_id
    from app.services.mdt_snapshots import read_mdt_patient_source_snapshot
    import pytest
    with pytest.raises(AppError) as incomplete:
        read_mdt_patient_source_snapshot(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], snapshot_id=snapshot_id,
        )
    assert incomplete.value.code == "mdt_snapshot_source_incomplete"


def test_snapshot_materialization_encrypts_each_assigned_segment_and_keeps_transaction(db_session, make_user):
    from app.models import AttemptOutcome
    from app.models_mdt_snapshots import MDTPatientSourceSnapshot, MDTPatientSnapshotPayload, MDTPatientSnapshotSegment
    from app.services.content_crypto import is_encrypted_envelope
    from app.services.mdt_assignments import reassign_mdt_text_range
    from app.services.mdt_control import acquire_host_controller
    from app.services.mdt_results import persist_mdt_transcription_result
    from app.services.mdt_rooms import add_mdt_patient
    from app.services.mdt_snapshots import create_mdt_patient_source_snapshot, read_mdt_patient_source_snapshot
    from app.services.quotas import settle_provider_attempt_audio
    from tests.test_mdt_results import _accepted_receipt, _persist_args

    owner = make_user(email=f"mdt-snapshot-materialize-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    speech = "Synthetic patient source."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=speech),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds, outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient",
    )["id"]
    empty_patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic empty patient",
    )["id"]
    controller_epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id,
        controller_epoch=controller_epoch, start=0, end=len(speech),
        new_label=patient_id, expected_revision=0,
    )
    transaction_before = db_session.get_transaction()
    snapshot = create_mdt_patient_source_snapshot(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_id,
    )
    assert db_session.get_transaction() is transaction_before
    assert snapshot["text"] == speech
    assert snapshot["source_revision"] == 1
    header = db_session.get(MDTPatientSourceSnapshot, snapshot["id"])
    segment = db_session.query(MDTPatientSnapshotSegment).filter_by(snapshot_id=snapshot["id"]).one()
    payload = db_session.get(MDTPatientSnapshotPayload, segment.id)
    assert header is not None
    assert segment.assignment_revision == 1
    assert header.attribution_style == "role"
    assert segment.attribution_revision == 0
    assert is_encrypted_envelope(payload.payload_encrypted)
    assert is_encrypted_envelope(payload.attribution_encrypted)
    assert speech not in payload.payload_encrypted
    assert speech not in payload.attribution_encrypted
    restored = read_mdt_patient_source_snapshot(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], snapshot_id=snapshot["id"],
    )
    assert restored["text"] == speech
    assert restored["attribution_style"] == "role"
    assert restored["segments"][0]["attributions"] == [{
        "start": 0, "end": len(speech), "role": None, "name": None,
    }]
    from sqlalchemy import select, func
    before_empty = db_session.scalar(select(func.count()).select_from(MDTPatientSourceSnapshot))
    with pytest.raises(AppError) as empty_source:
        create_mdt_patient_source_snapshot(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=empty_patient_id,
        )
    assert empty_source.value.code == "mdt_snapshot_source_empty"
    assert db_session.scalar(select(func.count()).select_from(MDTPatientSourceSnapshot)) == before_empty


def test_untouched_original_snapshot_offsets_survive_erasure_before_them_and_warning_blocks_decryption(
    db_session, make_user, monkeypatch,
):
    from app.models import AttemptOutcome
    from app.models_mdt_deletion import (
        MDTContributionDeletion, MDTContributionErasedRange, MDTContributionSnapshotWarning,
    )
    from app.models_mdt_snapshots import MDTPatientSourceSnapshot, MDTPatientSnapshotSegment
    from app.services.content_crypto import encrypt_json_for_existing_owner, encrypt_text_for_existing_owner
    from app.services.mdt_assignment_ranges import AssignmentRange, NoPatientSelected, NotPatientRelated
    from app.services.mdt_assignments import _encode, read_mdt_result_assignments, reassign_mdt_text_range
    from app.services.mdt_contribution_erasure import erase_mdt_contribution
    from app.services.mdt_control import acquire_host_controller
    from app.services.mdt_result_payloads import encode_erased_result
    from app.services.mdt_results import persist_mdt_transcription_result, read_mdt_transcription_result
    from app.services.mdt_rooms import add_mdt_patient
    from app.services.mdt_snapshots import create_mdt_patient_source_snapshot, read_mdt_patient_source_snapshot
    from app.services.quotas import settle_provider_attempt_audio
    from app.services.stt import SttSpeakerTurn, SttTranscriptResult
    from tests.test_mdt_results import _accepted_receipt, _persist_args

    owner = make_user(email=f"mdt-snapshot-erasure-offsets-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    speech = "prefix body tail"
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job,
            result=SttTranscriptResult(speech, (SttSpeakerTurn(speech, None),))),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic snapshot patient",
    )["id"]
    controller_epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=controller_epoch,
        start=7, end=11, new_label=patient_id, expected_revision=0,
    )
    db_session.commit()
    old_snapshot = create_mdt_patient_source_snapshot(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_id,
    )
    old_segment = db_session.query(MDTPatientSnapshotSegment).filter_by(
        snapshot_id=old_snapshot["id"],
    ).one()
    assert (old_segment.start_offset, old_segment.end_offset) == (7, 11)

    canonical = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, include_assignment_seed=True,
    )
    assignment_read = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id,
    )
    labels = []
    for item in assignment_read["ranges"]:
        status = item["status"]
        label = (item["patient_id"] if status == "assigned" else
                 NoPatientSelected.value if status == "no_patient_selected" else
                 NotPatientRelated.value if status == "not_patient_related" else None)
        labels.append(AssignmentRange(item["start"], item["end"], label))
    erased = erase_mdt_contribution(
        canonical["text"], canonical["turns"], canonical["assignment_seed"], labels,
        erased_ranges=canonical["erased_ranges"], selections=[(0, 7)],
    )
    deletion_id = uuid4()
    db_session.add(MDTContributionDeletion(
        id=deletion_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        request_id=uuid4(), selection_digest="a" * 64,
    ))
    db_session.flush()
    for start, end in erased.projection.erased_original_ranges:
        db_session.add(MDTContributionErasedRange(
            operation_id=deletion_id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], result_id=result.id, source_id=source.id,
            start_offset=start, end_offset=end,
        ))
    result.transcript_text_encrypted = encrypt_text_for_existing_owner(
        db_session, owner_user_id=owner.id, table="mdt_transcription_results",
        field="transcript_text_encrypted", record_id=result.id, plaintext=erased.text,
    )
    result.turns_encrypted = encrypt_json_for_existing_owner(
        db_session, owner_user_id=owner.id, table="mdt_transcription_results",
        field="turns_encrypted", record_id=result.id,
        plaintext=encode_erased_result(erased, original_length=len(speech)),
    )
    revision_id = uuid4()
    db_session.add(MDTResultAssignmentRevision(
        id=revision_id, result_id=result.id, revision=assignment_read["revision"] + 1,
        ranges_encrypted=encrypt_json_for_existing_owner(
            db_session, owner_user_id=owner.id, table="mdt_result_assignment_revisions",
            field="ranges_encrypted", record_id=revision_id,
            plaintext=_encode(erased.assignment_ranges),
        ),
    ))
    db_session.flush()
    db_session.commit()

    restored_old = read_mdt_patient_source_snapshot(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], snapshot_id=old_snapshot["id"],
    )
    assert restored_old["text"] == "body"
    assert restored_old["segments"][0]["start"] == 7
    assert restored_old["segments"][0]["end"] == 11
    new_snapshot = create_mdt_patient_source_snapshot(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_id,
    )
    new_segment = db_session.query(MDTPatientSnapshotSegment).filter_by(
        snapshot_id=new_snapshot["id"],
    ).one()
    assert (new_segment.start_offset, new_segment.end_offset) == (7, 11)
    assert new_snapshot["text"] == "body"

    db_session.add(MDTContributionSnapshotWarning(
        operation_id=deletion_id, snapshot_id=old_snapshot["id"],
        transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    ))
    db_session.flush()
    decrypted = []
    monkeypatch.setattr(
        "app.services.mdt_snapshots.decrypt_text_for_owner",
        lambda *_args, **_kwargs: decrypted.append(True),
    )
    with pytest.raises(AppError) as blocked:
        read_mdt_patient_source_snapshot(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], snapshot_id=old_snapshot["id"],
        )
    assert blocked.value.code == "mdt_snapshot_source_deleted"
    assert decrypted == []

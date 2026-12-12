"""Owner-only persistence and reconstruction of patient-scoped MDT inputs."""
from __future__ import annotations

import json
import hmac
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import User, utcnow
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_snapshots import (
    MDTPatientSourceSnapshot, MDTPatientSnapshotPayload, MDTPatientSnapshotSegment,
)
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_deletion import MDTContributionSnapshotWarning
from app.services.content_crypto import (
    decrypt_text_for_owner, encrypt_text_for_existing_owner,
    is_encrypted_envelope, keyed_digest_for_existing_owner,
)
from app.services.mdt_assignments import extract_mdt_patient_source
from app.services.mdt_results import read_mdt_transcription_result
from app.services.mdt_contribution_provenance import original_to_live
from app.services.mdt_result_payloads import InvalidMdtResultPayload, coordinate_projection_for_result
from app.services.mdt_rooms import _meeting_scope
from app.services.transcripts import transcript_is_expired

_SEGMENT_DIGEST_PURPOSE = "mdt_patient_snapshot_segment_v1"
_SOURCE_DIGEST_PURPOSE = "mdt_patient_assignment_source_v1"


def _source_fingerprint(db: Session, *, owner_id: UUID, patient_id: UUID,
                        segments: list[dict[str, object]]) -> str:
    payload = json.dumps({"version": 1, "patient_id": str(patient_id), "segments": segments},
                         ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return keyed_digest_for_existing_owner(
        db, owner_user_id=owner_id, purpose=_SOURCE_DIGEST_PURPOSE, value=payload,
    )


def _segment_payload(part: dict[str, object]) -> str:
    return json.dumps({
        "version": 1, "result_id": str(part["result_id"]), "source_id": str(part["source_id"]),
        "capture_epoch": part["capture_epoch"], "sequence_no": part["sequence_no"],
        "start": part["start"], "end": part["end"], "text": part["text"],
    }, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def create_mdt_patient_source_snapshot(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    patient_id: UUID,
) -> dict[str, object]:
    """Freeze one patient's assigned source under the caller's transaction.

    `extract_mdt_patient_source` retains the owner/root/control/source/result
    and assignment locks through this function. The caller must keep this
    transaction open until its downstream snapshot consumer has durably bound
    the returned snapshot ID. This function flushes dependency levels but never
    commits or rolls back.
    """
    owner = db.get(User, actor_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    extracted = extract_mdt_patient_source(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, patient_id=patient_id,
    )
    fingerprint = extracted.get("source_fingerprint")
    segments = extracted.get("segments")
    if not isinstance(fingerprint, str) or len(fingerprint) != 64 or not isinstance(segments, list):
        raise AppError(500, "mdt_snapshot_source_invalid", "Patient source snapshot is unavailable")
    source_text = extracted.get("text")
    if not segments or not isinstance(source_text, str) or not source_text.strip():
        raise AppError(409, "mdt_snapshot_source_empty", "No assigned patient source is available to snapshot")
    if len(segments) >= 100_000:
        raise AppError(413, "mdt_snapshot_source_too_large", "Patient source snapshot is too large")

    result_ids: list[UUID] = []
    normalized: list[tuple[dict[str, object], UUID, UUID]] = []
    for part in segments:
        try:
            result_id = UUID(str(part["result_id"]))
            source_id = UUID(str(part["source_id"]))
            start, end = part["start"], part["end"]
            capture_epoch, sequence_no = part["capture_epoch"], part["sequence_no"]
            segment_text = part["text"]
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError(500, "mdt_snapshot_source_invalid", "Patient source snapshot is unavailable") from exc
        if (type(start) is not int or type(end) is not int or start < 0 or end <= start
                or end > 8_388_608 or type(capture_epoch) is not int or capture_epoch < 1
                or type(sequence_no) is not int or sequence_no < 0 or not isinstance(segment_text, str)):
            raise AppError(500, "mdt_snapshot_source_invalid", "Patient source snapshot is unavailable")
        result_ids.append(result_id)
        normalized.append((part, result_id, source_id))

    projection = [{
        "result_id": str(part["result_id"]), "source_id": str(part["source_id"]),
        "capture_epoch": part["capture_epoch"], "sequence_no": part["sequence_no"],
        "start": part["start"], "end": part["end"], "text": part["text"],
    } for part, _result_id, _source_id in normalized]
    expected_fingerprint = _source_fingerprint(
        db, owner_id=owner.id, patient_id=patient_id, segments=projection,
    )
    if not hmac.compare_digest(expected_fingerprint, fingerprint):
        raise AppError(409, "mdt_snapshot_source_changed", "Patient source changed before the snapshot was saved")

    # Source assignment revisions are stored in the assignment revision table,
    # not in older snapshots. Read their maxima directly for this frozen input.
    from app.models_mdt_assignments import MDTResultAssignmentRevision

    revision_rows = db.execute(
        select(MDTResultAssignmentRevision.result_id, func.max(MDTResultAssignmentRevision.revision))
        .where(MDTResultAssignmentRevision.result_id.in_(result_ids))
        .group_by(MDTResultAssignmentRevision.result_id)
    ).all() if result_ids else []
    revisions = {result_id: int(revision) for result_id, revision in revision_rows}
    assignment_revisions = {result_id: revisions.get(result_id, 0) for result_id in result_ids}

    # The extractor retains the canonical room lock; assignment revision
    # writers also require it, so this value matches the snapshot content.
    agenda_entry = db.scalar(select(MDTPatientAgendaEntry).where(
        MDTPatientAgendaEntry.id == patient_id,
        MDTPatientAgendaEntry.meeting_id == meeting_id,
    ).execution_options(populate_existing=True))
    if agenda_entry is None:
        raise AppError(404, "mdt_patient_not_found", "Patient was not found")
    from app.models_mdt import MDTMeeting
    meeting_row = db.get(MDTMeeting, meeting_id)

    snapshot_id = uuid4()
    # The ordinal is per patient and room, independent of source assignment
    # revisions and unrelated patients' edits. `_scope` holds the room lock.
    source_revision = int(db.scalar(select(func.max(MDTPatientSourceSnapshot.source_revision)).where(
        MDTPatientSourceSnapshot.transcript_id == transcript_id,
        MDTPatientSourceSnapshot.meeting_id == meeting_id,
        MDTPatientSourceSnapshot.patient_id == patient_id,
    )) or 0) + 1
    header = MDTPatientSourceSnapshot(
        id=snapshot_id, transcript_id=transcript_id, meeting_id=meeting_id,
        patient_id=patient_id, source_revision=source_revision,
        source_fingerprint=fingerprint,
        patient_source_change_revision=agenda_entry.source_change_revision,
        recording_coverage_version=meeting_row.capture_coverage_version if meeting_row else None,
        created_at=utcnow(),
    )
    db.add(header)
    db.flush()

    rows: list[tuple[MDTPatientSnapshotSegment, str]] = []
    for order, (part, result_id, source_id) in enumerate(normalized):
        segment_text = part["text"]
        digest_payload = _segment_payload(part)
        segment_fingerprint = keyed_digest_for_existing_owner(
            db, owner_user_id=owner.id, purpose=_SEGMENT_DIGEST_PURPOSE, value=digest_payload,
        )
        segment_id = uuid4()
        row = MDTPatientSnapshotSegment(
            id=segment_id, snapshot_id=snapshot_id, transcript_id=transcript_id,
            meeting_id=meeting_id, result_id=result_id, source_id=source_id,
            segment_order=order, start_offset=part["start"], end_offset=part["end"],
            assignment_revision=assignment_revisions[result_id],
            source_segment_fingerprint=segment_fingerprint, created_at=utcnow(),
        )
        rows.append((row, segment_text))
        db.add(row)
    db.flush()

    for row, segment_text in rows:
        db.add(MDTPatientSnapshotPayload(
            segment_id=row.id,
            payload_encrypted=encrypt_text_for_existing_owner(
                db, owner_user_id=owner.id, table="mdt_patient_snapshot_payloads",
                field="payload_encrypted", record_id=row.id, plaintext=segment_text,
            ),
            created_at=utcnow(),
        ))
    db.flush()
    # Coverage evidence is reconciled for this immutable cutoff while the
    # canonical room lock and caller transaction still protect the snapshot.
    from app.services.mdt_recording_coverage import reconcile_snapshot_recording_coverage
    reconcile_snapshot_recording_coverage(db, owner_id=owner.id, header=header)
    return {
        "id": snapshot_id, "transcript_id": transcript_id, "meeting_id": meeting_id,
        "patient_id": patient_id, "source_revision": source_revision,
        "patient_source_change_revision": agenda_entry.source_change_revision,
        "source_fingerprint": fingerprint,
        "segments": [
            {"id": row.id, "result_id": row.result_id, "source_id": row.source_id,
             "start": row.start_offset, "end": row.end_offset, "text": text,
             "assignment_revision": row.assignment_revision,
             "source_segment_fingerprint": row.source_segment_fingerprint}
            for row, text in rows
        ],
        "text": extracted["text"],
    }


def read_mdt_patient_source_snapshot(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    snapshot_id: UUID,
) -> dict[str, object]:
    """Read the remaining owner-encrypted patient source before root expiry."""
    owner = db.get(User, actor_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    if (root.owner_user_id != actor_user_id or meeting.id != meeting_id
            or transcript_is_expired(root)):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    header = db.scalar(select(MDTPatientSourceSnapshot).where(
        MDTPatientSourceSnapshot.id == snapshot_id,
        MDTPatientSourceSnapshot.transcript_id == transcript_id,
        MDTPatientSourceSnapshot.meeting_id == meeting_id,
    ))
    if header is None:
        raise AppError(404, "mdt_snapshot_unavailable", "Patient source snapshot is unavailable")
    if db.scalar(select(MDTContributionSnapshotWarning.id).where(
        MDTContributionSnapshotWarning.snapshot_id == header.id,
        MDTContributionSnapshotWarning.transcript_id == transcript_id,
        MDTContributionSnapshotWarning.meeting_id == meeting_id,
    ).limit(1)) is not None:
        raise AppError(409, "mdt_snapshot_source_deleted", "Patient source snapshot includes deleted speech")
    rows = db.execute(
        select(MDTPatientSnapshotSegment, MDTPatientSnapshotPayload, MDTTranscriptionResult)
        .outerjoin(MDTPatientSnapshotPayload, MDTPatientSnapshotPayload.segment_id == MDTPatientSnapshotSegment.id)
        .outerjoin(MDTTranscriptionResult, MDTTranscriptionResult.id == MDTPatientSnapshotSegment.result_id)
        .where(MDTPatientSnapshotSegment.snapshot_id == header.id)
        .order_by(MDTPatientSnapshotSegment.segment_order)
    ).all()
    if not rows or len(rows) >= 100_000:
        raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
    output: list[dict[str, object]] = []
    projection: list[dict[str, object]] = []
    order_keys: list[tuple[UUID, int, int, UUID, int, int]] = []
    result_cache: dict[UUID, dict[str, object]] = {}
    for expected_order, (segment, payload, result_row) in enumerate(rows):
        if (segment.segment_order != expected_order or segment.transcript_id != transcript_id
                or segment.meeting_id != meeting_id or payload is None or result_row is None
                or result_row.transcript_id != transcript_id or result_row.meeting_id != meeting_id
                or result_row.source_id != segment.source_id):
            raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
        if not is_encrypted_envelope(payload.payload_encrypted):
            raise AppError(500, "mdt_content_encryption_invalid", "Encrypted MDT content is unavailable")
        text = decrypt_text_for_owner(
            db, owner_user_id=owner.id, table="mdt_patient_snapshot_payloads",
            field="payload_encrypted", record_id=segment.id,
            stored_value=payload.payload_encrypted,
        )
        canonical = result_cache.get(segment.result_id)
        if canonical is None:
            canonical = read_mdt_transcription_result(
                db, actor_user_id=actor_user_id, transcript_id=transcript_id,
                meeting_id=meeting_id, result_id=segment.result_id,
            )
            result_cache[segment.result_id] = canonical
        try:
            coordinate_map = coordinate_projection_for_result(
                result_id=segment.result_id, source_id=segment.source_id,
                text=canonical["text"], original_length=canonical["original_length"],
                erased_ranges=canonical["erased_ranges"],
            )
            live_intervals = original_to_live(
                coordinate_map, segment.start_offset, segment.end_offset,
            )
        except (InvalidMdtResultPayload, ValueError, TypeError) as exc:
            raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete") from exc
        if (len(live_intervals) != 1
                or live_intervals[0][1] - live_intervals[0][0] != segment.end_offset - segment.start_offset):
            raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
        live_start, live_end = live_intervals[0]
        if (canonical["source_id"] != segment.source_id
                or canonical["capture_epoch"] != result_row.capture_epoch
                or canonical["sequence_no"] != result_row.sequence_no
                or segment.end_offset > canonical["original_length"]
                or text != canonical["text"][live_start:live_end]):
            raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
        projected = {
            "result_id": str(segment.result_id), "source_id": str(segment.source_id),
            "capture_epoch": result_row.capture_epoch, "sequence_no": result_row.sequence_no,
            "start": segment.start_offset, "end": segment.end_offset, "text": text,
        }
        expected_segment_fingerprint = keyed_digest_for_existing_owner(
            db, owner_user_id=owner.id, purpose=_SEGMENT_DIGEST_PURPOSE,
            value=_segment_payload(projected),
        )
        if (not isinstance(segment.source_segment_fingerprint, str)
                or not hmac.compare_digest(expected_segment_fingerprint, segment.source_segment_fingerprint)):
            raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
        projection.append(projected)
        order_keys.append((segment.source_id, result_row.capture_epoch, result_row.sequence_no,
                           segment.result_id, segment.start_offset, segment.end_offset))
        output.append({
            "id": segment.id, "result_id": segment.result_id, "source_id": segment.source_id,
            "start": segment.start_offset, "end": segment.end_offset,
            "assignment_revision": segment.assignment_revision,
            "source_segment_fingerprint": segment.source_segment_fingerprint, "text": text,
        })
    if order_keys != sorted(order_keys):
        raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
    computed_fingerprint = _source_fingerprint(
        db, owner_id=owner.id, patient_id=header.patient_id, segments=projection,
    )
    if not hmac.compare_digest(computed_fingerprint, header.source_fingerprint):
        raise AppError(409, "mdt_snapshot_source_changed", "Patient source snapshot changed")
    return {
        "id": header.id, "transcript_id": header.transcript_id,
        "meeting_id": header.meeting_id, "patient_id": header.patient_id,
        "source_revision": header.source_revision,
        "source_fingerprint": header.source_fingerprint,
        "segments": output, "text": "\n".join(str(row["text"]) for row in output),
    }

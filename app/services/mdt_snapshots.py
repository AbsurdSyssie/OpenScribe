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
    decrypt_json_for_owner, decrypt_text_for_owner,
    encrypt_json_for_existing_owner, encrypt_text_for_existing_owner,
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
                        segments: list[dict[str, object]],
                        attribution_style: str | None = None) -> str:
    if attribution_style is None:
        value = {"version": 1, "patient_id": str(patient_id), "segments": segments}
    else:
        value = {"version": 2, "patient_id": str(patient_id),
                 "attribution_style": attribution_style, "segments": segments}
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return keyed_digest_for_existing_owner(
        db, owner_user_id=owner_id, purpose=_SOURCE_DIGEST_PURPOSE, value=payload,
    )


def _segment_payload(part: dict[str, object]) -> str:
    return json.dumps({
        "version": 1, "result_id": str(part["result_id"]), "source_id": str(part["source_id"]),
        "capture_epoch": part["capture_epoch"], "sequence_no": part["sequence_no"],
        "start": part["start"], "end": part["end"], "text": part["text"],
    }, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _read_attribution_spans(value: object, *, text_length: int | None = None) -> list[dict[str, object]]:
    if (not isinstance(value, dict) or set(value) != {"version", "spans"}
            or type(value.get("version")) is not int or value["version"] != 1):
        raise AppError(409, "mdt_snapshot_attribution_invalid", "Saved speaker attribution is unavailable")
    spans = value.get("spans")
    if not isinstance(spans, list) or len(spans) > 100_000:
        raise AppError(409, "mdt_snapshot_attribution_invalid", "Saved speaker attribution is unavailable")
    output: list[dict[str, object]] = []
    cursor = 0
    for row in spans:
        if not isinstance(row, dict) or set(row) != {"start", "end", "role", "name"}:
            raise AppError(409, "mdt_snapshot_attribution_invalid", "Saved speaker attribution is unavailable")
        start, end, role, name = row["start"], row["end"], row["role"], row["name"]
        if (type(start) is not int or type(end) is not int or start != cursor
                or end <= start or end > 8_388_608
                or (role is not None and (not isinstance(role, str) or not role or len(role) > 80))
                or (name is not None and (not isinstance(name, str) or not name or len(name) > 120))
                or (role is None and name is not None)):
            raise AppError(409, "mdt_snapshot_attribution_invalid", "Saved speaker attribution is unavailable")
        output.append({"start": start, "end": end, "role": role, "name": name})
        cursor = end
    if text_length is not None and cursor != text_length:
        raise AppError(409, "mdt_snapshot_attribution_invalid", "Saved speaker attribution is unavailable")
    return output


def create_mdt_patient_source_snapshot(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    patient_id: UUID,
    automatic_intent_id: UUID | None = None,
    allow_incomplete: bool = False,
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
        automatic_intent_id=automatic_intent_id, allow_incomplete=allow_incomplete,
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

    attribution_style = extracted.get("attribution_style")
    if attribution_style not in {"role", "role_name"}:
        raise AppError(500, "mdt_snapshot_source_invalid", "Patient source snapshot is unavailable")
    projection = []
    for part, _result_id, _source_id in normalized:
        attrs = _read_attribution_spans({"version": 1, "spans": part.get("attributions")})
        attribution_revision = part.get("attribution_revision")
        if type(attribution_revision) is not int or attribution_revision < 0:
            raise AppError(500, "mdt_snapshot_source_invalid", "Patient source snapshot is unavailable")
        if not attrs or attrs[-1]["end"] != len(part["text"]):
            raise AppError(500, "mdt_snapshot_source_invalid", "Patient source snapshot is unavailable")
        projection.append({
            "result_id": str(part["result_id"]), "source_id": str(part["source_id"]),
            "capture_epoch": part["capture_epoch"], "sequence_no": part["sequence_no"],
            "start": part["start"], "end": part["end"], "text": part["text"],
            "attribution_revision": attribution_revision, "attributions": attrs,
        })
    expected_fingerprint = _source_fingerprint(
        db, owner_id=owner.id, patient_id=patient_id, segments=projection,
        attribution_style=attribution_style,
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
        attribution_style=attribution_style,
        created_at=utcnow(),
    )
    db.add(header)
    db.flush()

    rows: list[tuple[MDTPatientSnapshotSegment, str, list[dict[str, object]]]] = []
    for order, ((part, result_id, source_id), segment_projection) in enumerate(zip(normalized, projection, strict=True)):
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
            attribution_revision=segment_projection["attribution_revision"],
            source_segment_fingerprint=segment_fingerprint, created_at=utcnow(),
        )
        rows.append((row, segment_text, segment_projection["attributions"]))
        db.add(row)
    db.flush()

    for row, segment_text, attributions in rows:
        db.add(MDTPatientSnapshotPayload(
            segment_id=row.id,
            payload_encrypted=encrypt_text_for_existing_owner(
                db, owner_user_id=owner.id, table="mdt_patient_snapshot_payloads",
                field="payload_encrypted", record_id=row.id, plaintext=segment_text,
            ),
            attribution_encrypted=encrypt_json_for_existing_owner(
                db, owner_user_id=owner.id, table="mdt_patient_snapshot_payloads",
                field="attribution_encrypted", record_id=row.id,
                plaintext={"version": 1, "spans": attributions},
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
        "attribution_style": attribution_style,
        "segments": [
            {"id": row.id, "result_id": row.result_id, "source_id": row.source_id,
             "start": row.start_offset, "end": row.end_offset, "text": text,
             "assignment_revision": row.assignment_revision,
             "attribution_revision": row.attribution_revision,
             "attributions": attributions,
             "source_segment_fingerprint": row.source_segment_fingerprint}
            for row, text, attributions in rows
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
    if len(rows) >= 100_000:
        raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
    if not rows:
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
        if header.attribution_style is None:
            attributions = []
            if payload.attribution_encrypted is not None or segment.attribution_revision != 0:
                raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
        else:
            if (header.attribution_style not in {"role", "role_name"}
                    or not is_encrypted_envelope(payload.attribution_encrypted)):
                raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
            try:
                raw_attributions = decrypt_json_for_owner(
                    db, owner_user_id=owner.id, table="mdt_patient_snapshot_payloads",
                    field="attribution_encrypted", record_id=segment.id,
                    stored_value=payload.attribution_encrypted,
                )
            except AppError as exc:
                raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete") from exc
            attributions = _read_attribution_spans(raw_attributions, text_length=len(text))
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
        if header.attribution_style is not None:
            projected["attribution_revision"] = segment.attribution_revision
            projected["attributions"] = attributions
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
            "attribution_revision": segment.attribution_revision,
            "attributions": attributions,
            "source_segment_fingerprint": segment.source_segment_fingerprint, "text": text,
        })
    if order_keys != sorted(order_keys):
        raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
    computed_fingerprint = _source_fingerprint(
        db, owner_id=owner.id, patient_id=header.patient_id, segments=projection,
        attribution_style=header.attribution_style,
    )
    if not hmac.compare_digest(computed_fingerprint, header.source_fingerprint):
        raise AppError(409, "mdt_snapshot_source_changed", "Patient source snapshot changed")
    return {
        "id": header.id, "transcript_id": header.transcript_id,
        "meeting_id": header.meeting_id, "patient_id": header.patient_id,
        "source_revision": header.source_revision,
        "source_fingerprint": header.source_fingerprint,
        "attribution_style": header.attribution_style or "role",
        "segments": output, "text": "\n".join(str(row["text"]) for row in output),
    }


def mdt_snapshot_attribution_warning(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID, snapshot_id: UUID,
) -> dict[str, object]:
    """Summarize unknown or corrected attribution for an owner-authorized draft."""
    owner = db.get(User, actor_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=False)
    if root.owner_user_id != actor_user_id or meeting.id != meeting_id or transcript_is_expired(root):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    header = db.scalar(select(MDTPatientSourceSnapshot).where(
        MDTPatientSourceSnapshot.id == snapshot_id,
        MDTPatientSourceSnapshot.transcript_id == transcript_id,
        MDTPatientSourceSnapshot.meeting_id == meeting_id,
    ))
    if header is None:
        raise AppError(404, "mdt_snapshot_unavailable", "Patient source snapshot is unavailable")
    rows = db.execute(
        select(MDTPatientSnapshotSegment, MDTPatientSnapshotPayload)
        .outerjoin(MDTPatientSnapshotPayload, MDTPatientSnapshotPayload.segment_id == MDTPatientSnapshotSegment.id)
        .where(MDTPatientSnapshotSegment.snapshot_id == snapshot_id)
        .order_by(MDTPatientSnapshotSegment.segment_order)
    ).all()
    if len(rows) >= 100_000:
        raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
    if not rows:
        # Erasure cascades the private segments but intentionally preserves the
        # ready draft. Report attribution as unknown only when that lifecycle
        # event is explicitly recorded; unexplained empty snapshots are corrupt.
        erased = db.scalar(select(MDTContributionSnapshotWarning.id).where(
            MDTContributionSnapshotWarning.snapshot_id == snapshot_id,
            MDTContributionSnapshotWarning.transcript_id == transcript_id,
            MDTContributionSnapshotWarning.meeting_id == meeting_id,
        ).limit(1))
        if erased is None:
            raise AppError(409, "mdt_snapshot_source_incomplete", "Patient source snapshot is incomplete")
        return {
            "attribution_warning": {
                "status": "unknown", "has_unknown_speakers": True,
                "changed_since_snapshot": False,
            },
            "attribution_revision": 0,
            "unknown_speaker_count": 1,
        }
    from app.models_mdt_speaker_attribution import MDTResultSpeakerAttribution
    result_ids = sorted({segment.result_id for segment, _payload in rows}, key=str)
    current_revisions = {row.result_id: row.revision for row in db.scalars(select(MDTResultSpeakerAttribution).where(
        MDTResultSpeakerAttribution.result_id.in_(result_ids),
    ))} if result_ids else {}
    unknown_count = 0
    changed = False
    saved_revision = 0
    for segment, payload in rows:
        saved_revision = max(saved_revision, int(segment.attribution_revision))
        if current_revisions.get(segment.result_id, 0) != segment.attribution_revision:
            changed = True
        if (header.attribution_style is None or payload is None
                or not is_encrypted_envelope(payload.attribution_encrypted)):
            unknown_count += 1
            continue
        try:
            raw = decrypt_json_for_owner(
                db, owner_user_id=owner.id, table="mdt_patient_snapshot_payloads",
                field="attribution_encrypted", record_id=segment.id,
                stored_value=payload.attribution_encrypted,
            )
            spans = _read_attribution_spans(raw)
        except AppError:
            unknown_count += 1
            continue
        unknown_count += sum(1 for span in spans if span["role"] is None)
    has_unknown = unknown_count > 0
    status = "unknown_and_changed" if has_unknown and changed else "unknown" if has_unknown else "changed" if changed else "clear"
    return {
        "attribution_warning": {
            "status": status, "has_unknown_speakers": has_unknown,
            "changed_since_snapshot": changed,
        },
        "attribution_revision": saved_revision,
        "unknown_speaker_count": unknown_count,
    }

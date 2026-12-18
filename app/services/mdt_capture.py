"""MDT capture source, mute and bounded range-validation primitives.

This module does not accept or persist audio. M3B must call the source gate,
write a durable receipt and stage owner-encrypted audio in one transaction.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import fsum
from typing import Sequence
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Transcript, User
from app.models_mdt_access import MDTRoomCredential, MDTWaitingEntry
from app.models_mdt_capture import MDTSource, MDTSourceRosterEntry
from app.services.content_crypto import encrypt_text_for_owner
from app.services.mdt_access import AuthorizedGuest
from app.services.mdt_capture_windows import close_capture_windows
from app.services.mdt_control import assert_mdt_capture_acceptance, assert_mdt_host_controller
from app.services.mdt_rooms import _meeting_scope
from app.services.telehealth_audio import MAX_SOURCE_PART_SECONDS, MAX_SPANS_PER_PART, TelehealthSourceSpan
from app.services.team_transfer import assert_owner_transfer_admission_open

MDT_PCM_SAMPLE_RATE = 16_000
MDT_PCM_BYTES_PER_SAMPLE = 2
MDT_MAX_PART_SAMPLES = MDT_PCM_SAMPLE_RATE * MAX_SOURCE_PART_SECONDS
MDT_MAX_SOURCE_ROSTER = 64
MDT_MAX_SOURCES_PER_MEETING = 16
MDT_MAX_LABEL_LENGTH = 120
MDT_MAX_SEQUENCE_NO = 100_000
MDT_MAX_SAMPLE_OFFSET = 2**53 - 1
MDT_MAPPING_TOLERANCE_MS = 25


def _now(value: datetime | None = None) -> datetime:
    result = value or datetime.now(timezone.utc)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("MDT capture timestamps must be timezone-aware")
    return result.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class MDTRosterInput:
    display_name: str
    waiting_entry_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class MDTCaptureGap:
    sequence_start: int | None
    sequence_end: int | None
    source_sample_start: int | None
    source_sample_end: int | None
    timeline_frame_start: int | None
    timeline_frame_end: int | None


@dataclass(frozen=True, slots=True)
class MDTCaptureChunk:
    """Validated metadata for an upload; never contains or retains audio bytes."""

    source_id: UUID
    capture_epoch: int
    sequence_no: int
    first_sample_offset: int
    sample_count: int
    timeline_sample_rate: int
    spans: tuple[TelehealthSourceSpan, ...]
    gap: MDTCaptureGap | None


def _validate_spans(*, spans: Sequence[TelehealthSourceSpan], sample_count: int,
                    timeline_sample_rate: int) -> tuple[TelehealthSourceSpan, ...]:
    if not isinstance(spans, (tuple, list)) or not 1 <= len(spans) <= MAX_SPANS_PER_PART:
        raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
    # Timeline frame positions use the same canonical 16 kHz meeting clock
    # for every source and capture epoch.
    if type(timeline_sample_rate) is not int or timeline_sample_rate != MDT_PCM_SAMPLE_RATE:
        raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
    result = tuple(spans)
    previous_file_end = 0
    previous_timeline_end = 0
    duration_differences_ms: list[float] = []
    for index, span in enumerate(result):
        if not isinstance(span, TelehealthSourceSpan):
            raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
        start, end = span.file_start_sample, span.file_end_sample
        timeline_start, timeline_end = span.timeline_start_frame, span.timeline_end_frame
        values = (start, end, timeline_start, timeline_end)
        if any(type(value) is not int or value < 0 or value > MDT_MAX_SAMPLE_OFFSET for value in values):
            raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
        if start != previous_file_end or end <= start or end > sample_count or timeline_end <= timeline_start:
            raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
        if index and timeline_start < previous_timeline_end:
            raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
        file_ms = (end - start) * 1000 / MDT_PCM_SAMPLE_RATE
        timeline_ms = (timeline_end - timeline_start) * 1000 / timeline_sample_rate
        duration_differences_ms.append(abs(file_ms - timeline_ms))
        previous_file_end = end
        previous_timeline_end = timeline_end
    if previous_file_end != sample_count:
        raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
    # Per-span tolerance alone would allow clock distortion to accumulate
    # across many VAD spans. Provider timing remains untrusted until a later
    # clock-reconciliation step verifies device offset and drift.
    if fsum(duration_differences_ms) > MDT_MAPPING_TOLERANCE_MS:
        raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
    return result


def validate_mdt_capture_chunk(
    *, source_id: UUID, capture_epoch: int, sequence_no: int,
    first_sample_offset: int, pcm16_bytes: bytes, timeline_sample_rate: int,
    spans: Sequence[TelehealthSourceSpan], previous_sequence_no: int | None = None,
    previous_sample_end: int | None = None, previous_timeline_end: int | None = None,
) -> MDTCaptureChunk:
    """Validate one canonical 16 kHz mono PCM16 segment and its source clock.

    Sequence/sample/timeline skips are returned as an explicit gap. Callers
    must persist the range and gap with the same commit as durable audio
    staging; this pure validator does not make an upload accepted.
    """
    if not isinstance(source_id, UUID) or type(capture_epoch) is not int or capture_epoch < 1:
        raise AppError(422, "mdt_capture_range_invalid", "Capture range is invalid")
    if type(sequence_no) is not int or not 0 <= sequence_no <= MDT_MAX_SEQUENCE_NO:
        raise AppError(422, "mdt_capture_range_invalid", "Capture range is invalid")
    if type(first_sample_offset) is not int or not 0 <= first_sample_offset <= MDT_MAX_SAMPLE_OFFSET:
        raise AppError(422, "mdt_capture_range_invalid", "Capture range is invalid")
    if not isinstance(pcm16_bytes, bytes) or not pcm16_bytes or len(pcm16_bytes) % MDT_PCM_BYTES_PER_SAMPLE:
        raise AppError(422, "mdt_capture_audio_invalid", "Capture audio must be canonical PCM16")
    sample_count = len(pcm16_bytes) // MDT_PCM_BYTES_PER_SAMPLE
    if sample_count > MDT_MAX_PART_SAMPLES:
        raise AppError(413, "mdt_capture_part_too_large", "Capture audio part exceeds 30 seconds")
    if previous_sequence_no is not None and (
        type(previous_sequence_no) is not int or sequence_no <= previous_sequence_no
    ):
        raise AppError(409, "mdt_capture_sequence_conflict", "Capture sequence conflicts with prior audio")
    if previous_sample_end is not None and (
        type(previous_sample_end) is not int or first_sample_offset < previous_sample_end
    ):
        raise AppError(409, "mdt_capture_sample_overlap", "Capture samples overlap prior audio")
    if previous_timeline_end is not None and type(previous_timeline_end) is not int:
        raise AppError(422, "mdt_capture_timing_invalid", "Capture timing map is invalid")
    checked_spans = _validate_spans(
        spans=spans, sample_count=sample_count, timeline_sample_rate=timeline_sample_rate,
    )
    timeline_start = checked_spans[0].timeline_start_frame
    if previous_timeline_end is not None and timeline_start < previous_timeline_end:
        raise AppError(409, "mdt_capture_timeline_overlap", "Capture timeline overlaps prior audio")
    source_end = first_sample_offset + sample_count
    if source_end > MDT_MAX_SAMPLE_OFFSET:
        raise AppError(422, "mdt_capture_range_invalid", "Capture range is invalid")
    sequence_gap = (
        sequence_no > (previous_sequence_no + 1 if previous_sequence_no is not None else 0)
    )
    sample_gap = first_sample_offset > (previous_sample_end if previous_sample_end is not None else 0)
    timeline_gap = previous_timeline_end is not None and timeline_start > previous_timeline_end
    gap = None
    if sequence_gap or sample_gap or timeline_gap:
        gap = MDTCaptureGap(
            (previous_sequence_no + 1 if previous_sequence_no is not None else 0) if sequence_gap else None,
            sequence_no - 1 if sequence_gap else None,
            (previous_sample_end if previous_sample_end is not None else 0) if sample_gap else None,
            first_sample_offset if sample_gap else None,
            previous_timeline_end if timeline_gap else None,
            timeline_start if timeline_gap else None,
        )
    return MDTCaptureChunk(
        source_id, capture_epoch, sequence_no, first_sample_offset, sample_count,
        timeline_sample_rate, checked_spans, gap,
    )


def create_mdt_source(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_label: str,
    source_kind: str, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
    participant_muted: bool = False, roster: Sequence[MDTRosterInput] = (),
    diarization_enabled: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    """Create a host or guest source under canonical room locks.

    Guest calls must pass the ``AuthorizedGuest`` produced by
    ``authorize_guest()`` in this same authorization transaction. Do not
    persist or reconstruct that projection, or expose host control epochs to
    guests.
    """
    label = source_label.strip() if isinstance(source_label, str) else ""
    if source_kind not in {"host", "participant"} or not label or len(label) > MDT_MAX_LABEL_LENGTH:
        raise AppError(422, "mdt_source_invalid", "Capture source details are invalid")
    if (type(participant_muted) is not bool or type(diarization_enabled) is not bool
            or not isinstance(roster, (tuple, list)) or len(roster) > MDT_MAX_SOURCE_ROSTER):
        raise AppError(422, "mdt_source_invalid", "Capture source details are invalid")
    try:
        owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
        owner = db.get(User, owner_id) if owner_id else None
        if owner is None:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
        if meeting.id != meeting_id:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        if source_kind == "host":
            if guest is not None or actor_user_id != root.owner_user_id or controller_epoch is None:
                raise AppError(404, "mdt_room_not_found", "Meeting was not found")
            assert_mdt_host_controller(
                db, actor_user_id=actor_user_id, transcript_id=transcript_id,
                meeting_id=meeting.id, controller_epoch=controller_epoch, now=now,
            )
            waiting_entry_id = None
        else:
            if guest is None or guest.meeting_id != meeting.id:
                raise AppError(404, "mdt_room_not_found", "Meeting was not found")
            entry = db.scalar(select(MDTWaitingEntry).where(
                MDTWaitingEntry.id == guest.waiting_entry_id,
                MDTWaitingEntry.meeting_id == meeting.id,
            ).with_for_update())
            if entry is None or entry.status != "approved":
                raise AppError(404, "mdt_room_not_found", "Meeting was not found")
            waiting_entry_id = entry.id
        current = _now(now)
        if meeting.status != "open" or root.retention_expires_at <= current:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        if source_kind == "participant" and guest.expires_at <= current:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        eligible_guest_source = select(MDTRoomCredential.id).where(
            MDTRoomCredential.meeting_id == MDTSource.meeting_id,
            MDTRoomCredential.waiting_entry_id == MDTSource.owner_waiting_entry_id,
            MDTRoomCredential.kind == "guest",
            MDTRoomCredential.revoked_at.is_(None),
            MDTRoomCredential.expires_at > current,
            MDTRoomCredential.team_id_at_issue == root.team_id,
        ).exists()
        active_source_count = db.scalar(
            select(func.count(func.distinct(MDTSource.id)))
            .outerjoin(MDTWaitingEntry, and_(
                MDTWaitingEntry.id == MDTSource.owner_waiting_entry_id,
                MDTWaitingEntry.meeting_id == MDTSource.meeting_id,
            ))
            .where(
                MDTSource.meeting_id == meeting.id,
                or_(
                    MDTSource.source_kind == "host",
                    and_(MDTWaitingEntry.status == "approved", eligible_guest_source),
                ),
            )
        )
        count = int(active_source_count or 0)
        if count >= MDT_MAX_SOURCES_PER_MEETING:
            raise AppError(409, "mdt_source_limit", "Meeting has reached its capture source limit")
        existing_stmt = select(MDTSource.id).where(
            MDTSource.meeting_id == meeting.id,
            MDTSource.source_kind == source_kind,
            MDTSource.owner_waiting_entry_id == waiting_entry_id,
        )
        if db.scalar(existing_stmt.limit(1)) is not None:
            raise AppError(409, "mdt_source_exists", "Capture source already exists for this participant")

        source_id = uuid4()
        source = MDTSource(
            id=source_id, meeting_id=meeting.id, source_kind=source_kind,
            owner_waiting_entry_id=waiting_entry_id,
            label_encrypted=encrypt_text_for_owner(
                db, owner_user_id=root.owner_user_id, table="mdt_sources",
                field="label_encrypted", record_id=source_id, plaintext=label,
            ),
            participant_muted=participant_muted, host_muted=False,
            diarization_enabled=diarization_enabled,
            created_at=current, updated_at=current,
        )
        db.add(source)
        for position, item in enumerate(roster):
            if not isinstance(item, MDTRosterInput):
                raise AppError(422, "mdt_source_invalid", "Capture source details are invalid")
            name = item.display_name.strip() if isinstance(item.display_name, str) else ""
            if not name or len(name) > MDT_MAX_LABEL_LENGTH:
                raise AppError(422, "mdt_source_invalid", "Capture source details are invalid")
            if item.waiting_entry_id is not None:
                roster_entry = db.scalar(select(MDTWaitingEntry.id).where(
                    MDTWaitingEntry.id == item.waiting_entry_id,
                    MDTWaitingEntry.meeting_id == meeting.id,
                    MDTWaitingEntry.status == "approved",
                ))
                if roster_entry is None:
                    raise AppError(422, "mdt_source_roster_invalid", "Capture source roster is invalid")
            row_id = uuid4()
            db.add(MDTSourceRosterEntry(
                id=row_id, source_id=source_id, meeting_id=meeting.id,
                waiting_entry_id=item.waiting_entry_id,
                display_name_encrypted=encrypt_text_for_owner(
                    db, owner_user_id=root.owner_user_id,
                    table="mdt_source_roster_entries", field="display_name_encrypted",
                    record_id=row_id, plaintext=name,
                ),
                position=position, created_at=current,
            ))
        if source_kind == "host":
            from app.services.mdt_roles import bind_local_roster
            bind_local_roster(db, root.owner_user_id, source)
        db.commit()
        return {
            "source_id": source_id, "meeting_id": meeting.id,
            "source_kind": source_kind,
            "host_muted": False, "participant_muted": participant_muted,
            "diarization_enabled": diarization_enabled,
        }
    except Exception:
        db.rollback()
        raise


def append_mdt_source_roster_entry(
    db: Session,
    *,
    transcript_id: UUID,
    meeting_id: UUID,
    source_id: UUID,
    actor_user_id: UUID,
    controller_epoch: int,
    display_name: str,
    waiting_entry_id: UUID | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Append one named attendee to a source in a host-owned room; caller commits."""
    name = display_name.strip() if isinstance(display_name, str) else ""
    if (not name or len(name) > MDT_MAX_LABEL_LENGTH
            or (waiting_entry_id is not None and not isinstance(waiting_entry_id, UUID))):
        raise AppError(422, "mdt_source_roster_invalid", "Capture source roster is invalid")
    owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
    owner = db.get(User, owner_id) if owner_id else None
    if owner is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    if meeting.id != meeting_id:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
    )
    source = db.scalar(select(MDTSource).where(
        MDTSource.id == source_id, MDTSource.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if source is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    current = _now(now)
    if meeting.status != "open" or root.retention_expires_at <= current:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if waiting_entry_id is not None:
        target = db.scalar(select(MDTWaitingEntry.id).where(
            MDTWaitingEntry.id == waiting_entry_id,
            MDTWaitingEntry.meeting_id == meeting.id,
            MDTWaitingEntry.status == "approved",
        ))
        if target is None:
            raise AppError(422, "mdt_source_roster_invalid", "Capture source roster is invalid")
    entries = list(db.scalars(select(MDTSourceRosterEntry).where(
        MDTSourceRosterEntry.source_id == source.id,
        MDTSourceRosterEntry.meeting_id == meeting.id,
    ).order_by(MDTSourceRosterEntry.position).with_for_update()))
    if len(entries) >= MDT_MAX_SOURCE_ROSTER:
        raise AppError(409, "mdt_source_roster_limit", "Capture source roster is full")
    position = max((entry.position for entry in entries), default=-1) + 1
    row_id = uuid4()
    row = MDTSourceRosterEntry(
        id=row_id, source_id=source.id, meeting_id=meeting.id,
        waiting_entry_id=waiting_entry_id,
        display_name_encrypted=encrypt_text_for_owner(
            db, owner_user_id=root.owner_user_id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=row_id, plaintext=name,
        ),
        position=position, created_at=current,
    )
    db.add(row)
    db.flush()
    # Recheck host control at the write boundary before the route commits.
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
    )
    return {"roster_entry_id": row_id, "display_name": name}


def set_mdt_source_mute(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    host_muted: bool | None = None, participant_muted: bool | None = None,
    actor_user_id: UUID | None = None, controller_epoch: int | None = None,
    guest: AuthorizedGuest | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Set host mute or the source owner's local-microphone choice.

    Guest mute updates must pass ``AuthorizedGuest`` from ``authorize_guest``
    in this same authorization transaction. Guest replies never include host
    controller state.
    """
    if host_muted is None and participant_muted is None:
        raise AppError(422, "mdt_source_mute_invalid", "Mute state is invalid")
    if ((host_muted is not None and type(host_muted) is not bool)
            or (participant_muted is not None and type(participant_muted) is not bool)):
        raise AppError(422, "mdt_source_mute_invalid", "Mute state is invalid")
    try:
        transcript_hint = db.get(Transcript, transcript_id)
        owner = db.get(User, transcript_hint.owner_user_id) if transcript_hint is not None else None
        if owner is None:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
        if meeting.id != meeting_id:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        source_hint = db.scalar(select(MDTSource).where(
            MDTSource.id == source_id, MDTSource.meeting_id == meeting.id,
        ))
        if source_hint is None:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        host_command = host_muted is not None or (
            participant_muted is not None and source_hint.source_kind == "host"
        )
        if host_command:
            if controller_epoch is None or actor_user_id is None or guest is not None:
                raise AppError(404, "mdt_source_not_found", "Capture source was not found")
            assert_mdt_host_controller(
                db, actor_user_id=actor_user_id, transcript_id=transcript_id,
                meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
            )
        source = db.scalar(select(MDTSource).where(
            MDTSource.id == source_id, MDTSource.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        if source is None:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        current = _now(now)
        if meeting.status != "open" or root.retention_expires_at <= current:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        next_host_muted = source.host_muted
        next_participant_muted = source.participant_muted
        if host_muted is not None:
            if actor_user_id != root.owner_user_id:
                raise AppError(404, "mdt_source_not_found", "Capture source was not found")
            next_host_muted = host_muted
        if participant_muted is not None:
            if source.source_kind == "host":
                if actor_user_id != root.owner_user_id or guest is not None:
                    raise AppError(404, "mdt_source_not_found", "Capture source was not found")
            elif (guest is None or guest.meeting_id != meeting.id
                  or guest.waiting_entry_id != source.owner_waiting_entry_id or guest.expires_at <= current):
                raise AppError(404, "mdt_source_not_found", "Capture source was not found")
            elif db.scalar(select(MDTWaitingEntry.id).where(
                MDTWaitingEntry.id == guest.waiting_entry_id,
                MDTWaitingEntry.meeting_id == meeting.id,
                MDTWaitingEntry.status == "approved",
            )) is None:
                raise AppError(404, "mdt_source_not_found", "Capture source was not found")
            next_participant_muted = participant_muted
        changed = (
            next_host_muted != source.host_muted
            or next_participant_muted != source.participant_muted
        )
        if changed:
            if current < source.updated_at:
                raise AppError(409, "mdt_clock_regression", "Source mute clock moved backwards")
            source.host_muted = next_host_muted
            source.participant_muted = next_participant_muted
            source.updated_at = current
            if next_host_muted or next_participant_muted:
                close_capture_windows(
                    db, meeting_id=meeting.id, source_id=source.id,
                    reason="muted", ended_at=current,
                )
        db.commit()
        return {"source_id": source.id, "host_muted": source.host_muted,
                "participant_muted": source.participant_muted}
    except Exception:
        db.rollback()
        raise


def assert_mdt_source_capture_allowed(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None,
    guest: AuthorizedGuest | None = None, now: datetime | None = None,
) -> MDTSource:
    """Lock room/control/source and check both mute controls before acceptance.

    The caller must persist the receipt and encrypted audio in this transaction.
    This function itself does not make audio accepted or durable.
    """
    assert_mdt_capture_acceptance(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        capture_epoch=capture_epoch, now=now,
    )
    if actor_user_id is not None:
        if guest is not None or controller_epoch is None:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
    elif guest is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    source = db.scalar(select(MDTSource).where(
        MDTSource.id == source_id, MDTSource.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if source is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    # Guest identity must come from authorize_guest() in this same caller-owned
    # authorization transaction. Guest projections contain no controller data.
    current = _now(now)
    owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
    if source.source_kind == "host":
        if actor_user_id != owner_id or guest is not None or controller_epoch is None:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    elif (guest is None or guest.meeting_id != meeting_id
          or guest.waiting_entry_id != source.owner_waiting_entry_id or guest.expires_at <= current):
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    elif db.scalar(select(MDTWaitingEntry.id).where(
        MDTWaitingEntry.id == guest.waiting_entry_id,
        MDTWaitingEntry.meeting_id == meeting_id,
        MDTWaitingEntry.status == "approved",
    )) is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    if source.host_muted or source.participant_muted:
        raise AppError(409, "mdt_source_muted", "Capture source is muted")
    return source

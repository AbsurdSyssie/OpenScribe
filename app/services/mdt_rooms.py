"""Host-only MDT meeting and patient agenda operations for the first milestone."""
from __future__ import annotations

from datetime import date
from urllib.parse import urlencode
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Team, TeamStatus, Transcript, TranscriptIngestionMode, User, UserStatus, utcnow
from app.models_mdt import MDTMeeting, MDTPatientAgendaEntry
from app.models_mdt_control import MDTControlState
from app.models_mdt_timeline import MDTSelectionTimeline
from app.services.content_crypto import decrypt_text_for_owner, encrypt_text_for_owner, is_encrypted_envelope
from app.services.transcripts import _create_transcript_row, delete_locked_transcript_roots, transcript_is_expired


def normalize_nhs_number(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    digits = "".join(char for char in value if char.isdigit())
    if len(digits) != 10 or any(char not in "0123456789 -" for char in value):
        raise AppError(422, "validation_error", "NHS number must contain ten digits")
    weighted_total = sum(int(digit) * weight for digit, weight in zip(digits[:9], range(10, 1, -1)))
    remainder = weighted_total % 11
    check_digit = 11 - remainder
    if check_digit == 11:
        check_digit = 0
    if check_digit == 10 or check_digit != int(digits[-1]):
        raise AppError(422, "validation_error", "NHS number check digit is invalid")
    return digits


def _meeting_scope(
    db: Session, *, owner: User, transcript_id: UUID, lock: bool,
) -> tuple[Transcript, MDTMeeting]:
    if lock:
        current_owner = db.scalar(select(User).where(User.id == owner.id).with_for_update().execution_options(populate_existing=True))
    else:
        current_owner = db.scalar(select(User).where(User.id == owner.id).execution_options(populate_existing=True))
    if current_owner is None or current_owner.is_system_admin or current_owner.status is not UserStatus.active or current_owner.team_id is None:
        raise AppError(404, "not_found", "MDT meeting not found")
    team = db.scalar(select(Team).where(Team.id == current_owner.team_id).execution_options(populate_existing=True))
    if team is None or team.status is not TeamStatus.active:
        raise AppError(404, "not_found", "MDT meeting not found")
    transcript_stmt = select(Transcript).where(Transcript.id == transcript_id)
    if lock:
        transcript_stmt = transcript_stmt.execution_options(populate_existing=True).with_for_update()
    transcript = db.scalar(transcript_stmt)
    if (
        transcript is None or transcript.owner_user_id != current_owner.id or transcript.team_id != current_owner.team_id
        or not transcript.is_mdt or transcript_is_expired(transcript)
    ):
        raise AppError(404, "not_found", "MDT meeting not found")
    meeting_stmt = select(MDTMeeting).where(
        MDTMeeting.transcript_id == transcript.id,
    )
    if lock:
        meeting_stmt = meeting_stmt.execution_options(populate_existing=True).with_for_update()
    meeting = db.scalar(meeting_stmt)
    if meeting is None:
        raise AppError(404, "not_found", "MDT meeting not found")
    return transcript, meeting


def _encrypt(db: Session, *, owner_id: UUID, table: str, field: str, record_id: UUID, plaintext: str | None) -> str | None:
    return encrypt_text_for_owner(
        db, owner_user_id=owner_id, table=table, field=field, record_id=record_id, plaintext=plaintext,
    )


def _decrypt(db: Session, *, owner_id: UUID, table: str, field: str, record_id: UUID, stored: str | None) -> str | None:
    if stored is not None and not is_encrypted_envelope(stored):
        raise AppError(500, "mdt_content_encryption_invalid", "Encrypted MDT content is unavailable")
    return decrypt_text_for_owner(
        db, owner_user_id=owner_id, table=table, field=field, record_id=record_id, stored_value=stored,
    )


def _meeting_lifecycle(db: Session, meeting: MDTMeeting) -> dict[str, object]:
    state = db.scalar(select(MDTControlState).where(MDTControlState.meeting_id == meeting.id))
    capture_state = state.capture_state if state else "idle"
    phase = ("closed" if meeting.status == "closed" else
             "preparing" if meeting.is_new_room and meeting.opened_at is None else
             "review" if meeting.review_started_at is not None else
             capture_state if capture_state in {"recording", "paused"} else "open")
    return {
        "phase": phase, "is_new_room": meeting.is_new_room, "opened_at": meeting.opened_at,
        "review_started_at": meeting.review_started_at,
        "review_focus_patient_id": meeting.review_focus_patient_id,
        "review_focus_revision": meeting.review_focus_revision,
        "revision": max(meeting.revision, state.revision if state else 0),
        "guests_suspended": bool(state and state.guests_suspended),
    }


def create_mdt_meeting(
    db: Session, owner: User, *, name: str, meeting_date: date,
    is_new_room: bool = False, require_pin: bool = True,
    default_template_id: UUID | None = None, attribution_style: str = "role",
) -> dict[str, object]:
    normalized_name = name.strip()
    if not normalized_name:
        raise AppError(422, "validation_error", "Meeting name is required")
    try:
        owner = db.scalar(select(User).where(User.id == owner.id).with_for_update().execution_options(populate_existing=True))
        if owner is None or owner.is_system_admin or owner.status is not UserStatus.active or owner.team_id is None:
            raise AppError(403, "forbidden", "System-admin accounts cannot own transcript content")
        team = db.get(Team, owner.team_id)
        if team is None or team.status is not TeamStatus.active:
            raise AppError(403, "forbidden", "An active team is required to create an MDT meeting")
        transcript = _create_transcript_row(
            db, owner=owner, title="MDT meeting", current_draft_text_encrypted=None,
            structured_context_json=None, ingestion_mode=TranscriptIngestionMode.whole_file, commit=False,
            is_mdt_root=True,
        )
        meeting_id = uuid4()
        meeting = MDTMeeting(
            id=meeting_id, transcript_id=transcript.id,
            name_encrypted=_encrypt(db, owner_id=owner.id, table="mdt_meetings", field="name_encrypted", record_id=meeting_id, plaintext=normalized_name),
            date_encrypted=_encrypt(db, owner_id=owner.id, table="mdt_meetings", field="date_encrypted", record_id=meeting_id, plaintext=meeting_date.isoformat()),
            capture_coverage_version=1,
            is_new_room=is_new_room,
            opened_at=None if is_new_room else utcnow(),
        )
        db.add(meeting)
        db.flush()
        from app.services.mdt_roles import setup_meeting
        setup_meeting(db, owner=owner, meeting=meeting,
                      default_template_id=default_template_id, attribution_style=attribution_style)
        from app.services.mdt_access import create_initial_invitation
        invitation = create_initial_invitation(
            db, owner_id=owner.id, meeting=meeting, root=transcript, require_pin=require_pin,
        )
        result = {
            "transcript_id": transcript.id, "meeting_id": meeting_id, "name": normalized_name,
            "meeting_date": meeting_date, "status": "open",
            "retention_expires_at": transcript.retention_expires_at,
            "phase": "preparing" if is_new_room else "open",
            "is_new_room": is_new_room,
            "opened_at": meeting.opened_at,
            "review_started_at": None,
            "revision": 0,
            "invitation_url": "/mdt/join#" + urlencode({
                "transcript_id": str(transcript.id), "meeting_id": str(meeting.id),
                "invite": f"{invitation.selector}.{invitation.token}",
            }),
            "invitation_pin": invitation.pin,
            "retention_warning": meeting_date >= transcript.retention_expires_at.date(),
        }
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


def read_mdt_meeting(db: Session, owner: User, *, transcript_id: UUID) -> dict[str, object]:
    transcript, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=False)
    name = _decrypt(db, owner_id=owner.id, table="mdt_meetings", field="name_encrypted", record_id=meeting.id, stored=meeting.name_encrypted)
    raw_date = _decrypt(db, owner_id=owner.id, table="mdt_meetings", field="date_encrypted", record_id=meeting.id, stored=meeting.date_encrypted)
    return {
        "transcript_id": transcript.id, "meeting_id": meeting.id, "name": name,
        "meeting_date": date.fromisoformat(raw_date or ""), "status": meeting.status,
        "closed_at": meeting.closed_at, "retention_expires_at": transcript.retention_expires_at,
        **_meeting_lifecycle(db, meeting),
        "retention_warning": date.fromisoformat(raw_date or "") >= transcript.retention_expires_at.date(),
    }


def list_mdt_meetings(db: Session, owner: User) -> list[dict[str, object]]:
    current_owner = db.scalar(select(User).where(User.id == owner.id).execution_options(populate_existing=True))
    if current_owner is None or current_owner.is_system_admin or current_owner.status is not UserStatus.active or current_owner.team_id is None:
        raise AppError(404, "not_found", "MDT meeting not found")
    team = db.scalar(select(Team).where(Team.id == current_owner.team_id).execution_options(populate_existing=True))
    if team is None or team.status is not TeamStatus.active:
        raise AppError(404, "not_found", "MDT meeting not found")
    rows = list(db.execute(
        select(Transcript, MDTMeeting)
        .join(MDTMeeting, MDTMeeting.transcript_id == Transcript.id)
        .where(
            Transcript.owner_user_id == owner.id,
            Transcript.team_id == current_owner.team_id,
            Transcript.is_mdt.is_(True),
            Transcript.retention_expires_at > utcnow(),
        )
        .order_by(Transcript.created_at.desc(), Transcript.id.desc())
    ))
    return [
        {
            "transcript_id": transcript.id,
            "meeting_id": meeting.id,
            "name": _decrypt(db, owner_id=owner.id, table="mdt_meetings", field="name_encrypted", record_id=meeting.id, stored=meeting.name_encrypted),
            "meeting_date": date.fromisoformat(_decrypt(db, owner_id=owner.id, table="mdt_meetings", field="date_encrypted", record_id=meeting.id, stored=meeting.date_encrypted) or ""),
            "status": meeting.status,
            "closed_at": meeting.closed_at,
            "retention_expires_at": transcript.retention_expires_at,
            **_meeting_lifecycle(db, meeting),
            "retention_warning": date.fromisoformat(_decrypt(db, owner_id=owner.id, table="mdt_meetings", field="date_encrypted", record_id=meeting.id, stored=meeting.date_encrypted) or "") >= transcript.retention_expires_at.date(),
        }
        for transcript, meeting in rows
    ]


def delete_mdt_meeting(db: Session, owner: User, *, transcript_id: UUID, meeting_id: UUID) -> None:
    """Delete the exact owner meeting and its transcript-owned data root."""
    transcript, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    if meeting.id != meeting_id:
        raise AppError(404, "not_found", "MDT meeting not found")
    from app.services.team_transfer import assert_owner_transfer_admission_open

    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    delete_locked_transcript_roots(db, owner=owner, transcripts=[transcript])


def _agenda_item_response(db: Session, *, owner: User, row: MDTPatientAgendaEntry) -> dict[str, object]:
    patient_name = _decrypt(
        db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="patient_name_encrypted",
        record_id=row.id, stored=row.patient_name_encrypted,
    )
    return {
        "id": row.id,
        "position": row.position,
        "patient_number": row.patient_number or row.position,
        "deferred": bool(row.deferred),
        "patient_name": patient_name or f"Patient {row.patient_number or row.position}",
        "patient_name_is_fallback": not bool(patient_name),
        "hospital_id": _decrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="hospital_id_encrypted", record_id=row.id, stored=row.hospital_id_encrypted),
        "nhs_number": _decrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="nhs_number_encrypted", record_id=row.id, stored=row.nhs_number_encrypted),
        "date_of_birth": _decrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="date_of_birth_encrypted", record_id=row.id, stored=row.date_of_birth_encrypted),
    }


def read_mdt_agenda(db: Session, owner: User, *, transcript_id: UUID) -> dict[str, object]:
    _transcript, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=False)
    rows = list(db.scalars(select(MDTPatientAgendaEntry).where(
        MDTPatientAgendaEntry.meeting_id == meeting.id,
    ).order_by(MDTPatientAgendaEntry.position, MDTPatientAgendaEntry.id)))
    from app.services.mdt_agenda import _discussed_patient_ids
    discussed = _discussed_patient_ids(
        db, owner_id=owner.id, transcript_id=transcript_id, meeting_id=meeting.id,
        patient_ids={row.id for row in rows},
    )
    items = [_agenda_item_response(db, owner=owner, row=row) | {"has_discussion": row.id in discussed} for row in rows]
    return {"agenda_revision": meeting.agenda_revision, "items": items}


def list_mdt_agenda(db: Session, owner: User, *, transcript_id: UUID) -> list[dict[str, object]]:
    return read_mdt_agenda(db, owner, transcript_id=transcript_id)["items"]


def _duplicate_warnings(
    db: Session, *, owner: User, current_meeting_id: UUID, hospital_id: str | None, nhs_number: str | None,
    exclude_patient_id: UUID | None = None,
) -> list[dict[str, object]]:
    if hospital_id is None and nhs_number is None:
        return []
    candidates = db.scalars(select(MDTPatientAgendaEntry).where(
        MDTPatientAgendaEntry.meeting_id == current_meeting_id,
    ))
    warnings: list[dict[str, object]] = []
    for row in candidates:
        if row.id == exclude_patient_id:
            continue
        old_hospital = _decrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="hospital_id_encrypted", record_id=row.id, stored=row.hospital_id_encrypted)
        old_nhs = _decrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="nhs_number_encrypted", record_id=row.id, stored=row.nhs_number_encrypted)
        matched = []
        if hospital_id and old_hospital and hospital_id.casefold() == old_hospital.casefold():
            matched.append("hospital_id")
        if nhs_number and old_nhs and nhs_number == old_nhs:
            matched.append("nhs_number")
        if matched:
            warnings.append({"agenda_entry_id": row.id, "matched_identifiers": matched})
    return warnings


def _assert_agenda_edit_allowed(db: Session, *, meeting_id: UUID, patient_id: UUID | None) -> None:
    # The caller holds the meeting lock shared with capture and patient switches.
    review_started_at = db.scalar(select(MDTMeeting.review_started_at).where(MDTMeeting.id == meeting_id))
    if review_started_at is not None:
        raise AppError(409, "mdt_agenda_locked", "Resume discussion before changing the agenda")
    capture_state = db.scalar(select(MDTControlState.capture_state).where(MDTControlState.meeting_id == meeting_id))
    if capture_state is None or capture_state in {"idle", "paused"}:
        return
    raise AppError(409, "mdt_agenda_locked", "Pause recording before changing the agenda")


def add_mdt_patient(
    db: Session, owner: User, *, transcript_id: UUID, patient_name: str | None = None,
    hospital_id: str | None = None, nhs_number: str | None = None, date_of_birth: date | None = None,
) -> dict[str, object]:
    patient_name = (patient_name or "").strip() or None
    hospital_id = hospital_id.strip() if hospital_id and hospital_id.strip() else None
    nhs_number = normalize_nhs_number(nhs_number)
    try:
        _transcript, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if meeting.status != "open":
            raise AppError(409, "conflict", "Closed MDT meetings cannot be changed")
        _assert_agenda_edit_allowed(db, meeting_id=meeting.id, patient_id=None)
        warnings = _duplicate_warnings(db, owner=owner, current_meeting_id=meeting.id, hospital_id=hospital_id, nhs_number=nhs_number)
        position = (db.scalar(select(func.max(MDTPatientAgendaEntry.position)).where(
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        )) or 0) + 1
        patient_number = meeting.next_patient_number
        meeting.next_patient_number += 1
        meeting.agenda_revision += 1
        row_id = uuid4()
        row = MDTPatientAgendaEntry(
            id=row_id, meeting_id=meeting.id, patient_number=patient_number,
            position=position, deferred=False,
            patient_name_encrypted=_encrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="patient_name_encrypted", record_id=row_id, plaintext=patient_name or ""),
            hospital_id_encrypted=_encrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="hospital_id_encrypted", record_id=row_id, plaintext=hospital_id),
            nhs_number_encrypted=_encrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="nhs_number_encrypted", record_id=row_id, plaintext=nhs_number),
            date_of_birth_encrypted=_encrypt(db, owner_id=owner.id, table="mdt_patient_agenda_entries", field="date_of_birth_encrypted", record_id=row_id, plaintext=date_of_birth.isoformat() if date_of_birth else None),
        )
        db.add(row)
        meeting.updated_at = utcnow()
        response = {
            "id": row_id, "position": position, "patient_number": patient_number, "deferred": False,
            "patient_name": patient_name or f"Patient {patient_number}",
            "patient_name_is_fallback": patient_name is None,
            "hospital_id": hospital_id, "nhs_number": nhs_number,
            "date_of_birth": date_of_birth.isoformat() if date_of_birth else None,
            "duplicate_warnings": warnings,
        }
        db.commit()
    except Exception:
        db.rollback()
        raise
    return response


def update_mdt_patient(
    db: Session, owner: User, *, transcript_id: UUID, patient_id: UUID,
    patient_name: str | None, hospital_id: str | None, nhs_number: str | None,
    date_of_birth: date | None, fields_set: set[str],
) -> dict[str, object]:
    if not fields_set or not fields_set.issubset({"patient_name", "hospital_id", "nhs_number", "date_of_birth"}):
        raise AppError(422, "validation_error", "At least one patient field is required")
    try:
        _transcript, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if meeting.status != "open":
            raise AppError(409, "conflict", "Closed MDT meetings cannot be changed")
        row = db.scalar(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.id == patient_id,
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).execution_options(populate_existing=True).with_for_update())
        if row is None:
            raise AppError(404, "not_found", "MDT patient entry not found")

        _assert_agenda_edit_allowed(db, meeting_id=meeting.id, patient_id=row.id)
        current = _agenda_item_response(db, owner=owner, row=row)
        next_name = "" if current["patient_name_is_fallback"] else current["patient_name"]
        if "patient_name" in fields_set:
            next_name = (patient_name or "").strip()
        next_hospital = (hospital_id.strip() or None) if "hospital_id" in fields_set and hospital_id else (None if "hospital_id" in fields_set else current["hospital_id"])
        next_nhs = normalize_nhs_number(nhs_number) if "nhs_number" in fields_set else current["nhs_number"]
        next_dob = date_of_birth.isoformat() if "date_of_birth" in fields_set and date_of_birth else (None if "date_of_birth" in fields_set else current["date_of_birth"])
        warnings = _duplicate_warnings(
            db, owner=owner, current_meeting_id=meeting.id, hospital_id=next_hospital,
            nhs_number=next_nhs, exclude_patient_id=row.id,
        )
        values = {
            "patient_name": ("patient_name_encrypted", next_name),
            "hospital_id": ("hospital_id_encrypted", next_hospital),
            "nhs_number": ("nhs_number_encrypted", next_nhs),
            "date_of_birth": ("date_of_birth_encrypted", next_dob),
        }
        for public_field in fields_set:
            column, plaintext = values[public_field]
            setattr(row, column, _encrypt(
                db, owner_id=owner.id, table="mdt_patient_agenda_entries", field=column,
                record_id=row.id, plaintext=plaintext,
            ))
        row.updated_at = meeting.updated_at = utcnow()
        row.source_change_revision += 1
        meeting.agenda_revision += 1
        response = {
            "id": row.id, "position": row.position, "patient_number": row.patient_number or row.position,
            "deferred": bool(row.deferred), "patient_name": next_name or f"Patient {row.patient_number or row.position}",
            "patient_name_is_fallback": not bool(next_name),
            "hospital_id": next_hospital, "nhs_number": next_nhs, "date_of_birth": next_dob,
            "duplicate_warnings": warnings,
        }
        db.commit()
        return response
    except Exception:
        db.rollback()
        raise

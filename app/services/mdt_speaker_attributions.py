"""Receipt-scoped host mapping of anonymous diarisation labels to source attendees."""
from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import utcnow
from app.models_mdt_capture import MDTSource, MDTSourceRosterEntry
from app.models_mdt_access import MDTWaitingEntry
from app.models_mdt_roles import MDTLocalAttendee, MDTMeetingRole
from app.models_mdt_speaker_attribution import MDTResultSpeakerAttribution
from app.services.content_crypto import (
    decrypt_json_for_owner, encrypt_json_for_existing_owner,
    is_encrypted_envelope,
)
from app.services.mdt_assignment_ranges import AssignmentRange
from app.services.mdt_assignments import (
    _initial_assignment_seed, _latest, _lock_result_chain, _scope,
    read_mdt_result_assignments,
)
from app.services.mdt_control import assert_mdt_host_controller
from app.services.mdt_result_payloads import coordinate_projection_for_result
from app.services.mdt_results import read_mdt_transcription_result
from app.services.mdt_contribution_provenance import live_to_original
from app.services.team_transfer import assert_owner_transfer_admission_open
from app.services.transcripts import transcript_is_expired
from app.services.stt import normalize_speaker_id
from app.models_mdt_control import MDTControlState

_STATE_VERSION = 1
_MAX_ORIGINAL_CODEPOINTS = 8_388_608
_MAX_SPEAKER_LABELS = 100_000


def _invalid_state() -> AppError:
    return AppError(500, "mdt_speaker_attribution_invalid", "Saved speaker attribution is invalid")


def _read_state(value: object) -> dict[str, object]:
    if (not isinstance(value, dict) or set(value) != {"version", "mappings", "overrides"}
            or type(value.get("version")) is not int or value["version"] != _STATE_VERSION
            or not isinstance(value.get("mappings"), list) or not isinstance(value.get("overrides"), list)
            or len(value["mappings"]) > _MAX_SPEAKER_LABELS
            or len(value["overrides"]) > _MAX_ORIGINAL_CODEPOINTS):
        raise _invalid_state()
    mappings: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    for item in value["mappings"]:
        if not isinstance(item, dict) or set(item) != {"speaker_id", "roster_entry_id"}:
            raise _invalid_state()
        speaker_id = item["speaker_id"]
        try:
            roster_id = UUID(item["roster_entry_id"])
        except (TypeError, ValueError, AttributeError) as exc:
            raise _invalid_state() from exc
        if (not isinstance(speaker_id, str) or normalize_speaker_id(speaker_id) != speaker_id
                or speaker_id in seen_labels):
            raise _invalid_state()
        seen_labels.add(speaker_id)
        mappings.append({"speaker_id": speaker_id, "roster_entry_id": str(roster_id)})
    overrides: list[dict[str, object]] = []
    previous_end = -1
    for item in value["overrides"]:
        if not isinstance(item, dict) or set(item) != {"start", "end", "roster_entry_id"}:
            raise _invalid_state()
        start, end = item["start"], item["end"]
        try:
            roster_id = UUID(item["roster_entry_id"])
        except (TypeError, ValueError, AttributeError) as exc:
            raise _invalid_state() from exc
        if (type(start) is not int or type(end) is not int or start < 0 or start < previous_end
                or end <= start or end > _MAX_ORIGINAL_CODEPOINTS):
            raise _invalid_state()
        previous_end = end
        overrides.append({"start": start, "end": end, "roster_entry_id": str(roster_id)})
    return {"version": _STATE_VERSION, "mappings": mappings, "overrides": overrides}


def _read_encrypted_state(
    db: Session, *, owner_user_id: UUID, result_id: UUID,
    row: MDTResultSpeakerAttribution | None,
) -> tuple[int, dict[str, object]]:
    if row is None:
        return 0, {"version": _STATE_VERSION, "mappings": [], "overrides": []}
    if row.revision < 1 or not is_encrypted_envelope(row.state_encrypted):
        raise _invalid_state()
    try:
        value = decrypt_json_for_owner(
            db, owner_user_id=owner_user_id, table="mdt_result_speaker_attributions",
            field="state_encrypted", record_id=result_id, stored_value=row.state_encrypted,
        )
    except AppError as exc:
        raise _invalid_state() from exc
    return row.revision, _read_state(value)


def _encode_state(state: object) -> dict[str, object]:
    checked = _read_state(state)
    return {
        "version": _STATE_VERSION,
        "mappings": sorted(checked["mappings"], key=lambda row: row["speaker_id"]),
        "overrides": sorted(checked["overrides"], key=lambda row: (row["start"], row["end"])),
    }


def _subtract_intervals(
    start: int, end: int, removed: Sequence[tuple[int, int]],
) -> list[tuple[int, int]]:
    pieces = [(start, end)]
    for cut_start, cut_end in removed:
        next_pieces: list[tuple[int, int]] = []
        for left, right in pieces:
            if cut_end <= left or cut_start >= right:
                next_pieces.append((left, right))
            else:
                if left < cut_start:
                    next_pieces.append((left, cut_start))
                if cut_end < right:
                    next_pieces.append((cut_end, right))
        pieces = next_pieces
    return pieces


def project_attribution_state_for_erasure(
    state: object,
    *,
    surviving_speaker_ids: Iterable[str],
    erased_original_ranges: Iterable[tuple[int, int]],
    has_surviving_text_or_turns: bool,
) -> dict[str, object] | None:
    """Purely project attribution metadata through original-coordinate erasures.

    ``None`` means the result has no surviving text or turns and its state row
    should be deleted. Otherwise the returned current state may be empty; it
    should be stored with an incremented revision to prevent an ABA reset.
    """
    if type(has_surviving_text_or_turns) is not bool:
        raise ValueError("Surviving-result flag is invalid")
    if not has_surviving_text_or_turns:
        return None
    checked = _read_state(state)
    try:
        surviving = set(surviving_speaker_ids)
        removed = sorted(tuple(erased_original_ranges))
    except TypeError as exc:
        raise ValueError("Speaker attribution erasure inputs are invalid") from exc
    if any(not isinstance(label, str) or normalize_speaker_id(label) != label for label in surviving):
        raise ValueError("Surviving speaker labels are invalid")
    normalized: list[tuple[int, int]] = []
    for interval in removed:
        if (not isinstance(interval, (tuple, list)) or len(interval) != 2
                or type(interval[0]) is not int or type(interval[1]) is not int
                or interval[0] < 0 or interval[1] <= interval[0]):
            raise ValueError("Erased speaker attribution interval is invalid")
        start, end = interval
        if normalized and start <= normalized[-1][1]:
            normalized[-1] = (normalized[-1][0], max(normalized[-1][1], end))
        else:
            normalized.append((start, end))
    mappings = [row for row in checked["mappings"] if row["speaker_id"] in surviving]
    overrides: list[dict[str, object]] = []
    for row in checked["overrides"]:
        for start, end in _subtract_intervals(row["start"], row["end"], normalized):
            overrides.append({"start": start, "end": end, "roster_entry_id": row["roster_entry_id"]})
    return _encode_state({"version": _STATE_VERSION, "mappings": mappings, "overrides": overrides})


def reconcile_mdt_speaker_attribution_after_erasure(
    db: Session,
    *,
    owner_user_id: UUID,
    result_id: UUID,
    surviving_speaker_ids: Iterable[str],
    erased_original_ranges: Iterable[tuple[int, int]],
    has_surviving_text_or_turns: bool,
) -> int | None:
    """Transaction-only deletion companion; caller owns canonical result lock."""
    row = db.scalar(select(MDTResultSpeakerAttribution).where(
        MDTResultSpeakerAttribution.result_id == result_id,
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        return None
    revision, state = _read_encrypted_state(
        db, owner_user_id=owner_user_id, result_id=result_id, row=row,
    )
    projected = project_attribution_state_for_erasure(
        state, surviving_speaker_ids=surviving_speaker_ids,
        erased_original_ranges=erased_original_ranges,
        has_surviving_text_or_turns=has_surviving_text_or_turns,
    )
    if projected is None:
        db.delete(row)
        db.flush()
        return None
    row.revision = revision + 1
    row.state_encrypted = encrypt_json_for_existing_owner(
        db, owner_user_id=owner_user_id, table="mdt_result_speaker_attributions",
        field="state_encrypted", record_id=result_id, plaintext=projected,
    )
    row.updated_at = utcnow()
    db.add(row)
    db.flush()
    return row.revision


def _roster_choices(
    db: Session, *, owner_user_id: UUID, source_id: UUID,
) -> list[dict[str, object]]:
    rows = db.scalars(select(MDTSourceRosterEntry).where(
        MDTSourceRosterEntry.source_id == source_id,
    ).order_by(MDTSourceRosterEntry.position, MDTSourceRosterEntry.id).limit(65)
    ).all()
    if len(rows) > 64:
        raise AppError(500, "mdt_source_invalid", "Saved capture source details are invalid")
    output: list[dict[str, object]] = []
    for row in rows:
        from app.services.mdt_rooms import _decrypt
        name = _decrypt(
            db, owner_id=owner_user_id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=row.id, stored=row.display_name_encrypted,
        )
        if not isinstance(name, str) or not name:
            raise AppError(500, "mdt_source_invalid", "Saved capture source details are unavailable")
        output.append({"roster_entry_id": row.id, "display_name": name})
    return output


def _roster_identity_details(
    db: Session, *, owner_user_id: UUID, source_id: UUID,
) -> dict[str, dict[str, str | None]]:
    """Resolve role/name only through the selected result's source roster."""
    from app.services.mdt_rooms import _decrypt

    source = db.get(MDTSource, source_id)
    if source is None:
        raise AppError(500, "mdt_source_invalid", "Saved capture source details are unavailable")
    rows = db.scalars(select(MDTSourceRosterEntry).where(
        MDTSourceRosterEntry.source_id == source_id,
        MDTSourceRosterEntry.meeting_id == source.meeting_id,
    ).order_by(MDTSourceRosterEntry.position, MDTSourceRosterEntry.id).limit(65)).all()
    if len(rows) > 64:
        raise AppError(500, "mdt_source_invalid", "Saved capture source details are invalid")
    role_labels: dict[UUID, str] = {}
    identities: dict[str, dict[str, str | None]] = {}
    for roster in rows:
        role_id = None
        name = None
        if roster.waiting_entry_id is not None:
            attendee = db.get(MDTWaitingEntry, roster.waiting_entry_id)
            if attendee is not None and attendee.meeting_id == source.meeting_id:
                role_id = attendee.role_id
                name = _decrypt(
                    db, owner_id=owner_user_id, table="mdt_waiting_entries",
                    field="display_name", record_id=attendee.id,
                    stored=attendee.display_name_encrypted,
                )
        elif roster.local_attendee_id is not None:
            attendee = db.get(MDTLocalAttendee, roster.local_attendee_id)
            if attendee is not None and attendee.meeting_id == source.meeting_id:
                role_id = attendee.role_id
                name = _decrypt(
                    db, owner_id=owner_user_id, table="mdt_local_attendees",
                    field="name_encrypted", record_id=attendee.id,
                    stored=attendee.name_encrypted,
                )
        role = None
        if role_id is not None:
            role_row = db.get(MDTMeetingRole, role_id)
            if role_row is not None and role_row.meeting_id == source.meeting_id:
                role = role_labels.get(role_id)
                if role is None:
                    role = _decrypt(
                        db, owner_id=owner_user_id, table="mdt_meeting_roles",
                        field="label_encrypted", record_id=role_row.id,
                        stored=role_row.label_encrypted,
                    )
                    if role is not None:
                        role_labels[role_id] = role
        # Legacy attendees without a verified role deliberately remain unknown.
        identities[str(roster.id)] = {
            "role": role,
            "name": name if role is not None and isinstance(name, str) and name else None,
        }
    return identities


def project_mdt_speaker_attribution_detail(
    db: Session,
    *,
    owner_user_id: UUID,
    result: dict[str, Any],
    turn_ranges: Sequence[dict[str, int]],
    speaker_turns: Sequence[dict[str, object]],
) -> dict[str, object]:
    """Project encrypted mappings/overrides into a host-only result detail."""
    result_id, source_id = result.get("id"), result.get("source_id")
    if not isinstance(result_id, UUID) or not isinstance(source_id, UUID):
        raise AppError(500, "mdt_result_invalid", "Saved transcript result is invalid")
    row = db.get(MDTResultSpeakerAttribution, result_id)
    revision, state = _read_encrypted_state(
        db, owner_user_id=owner_user_id, result_id=result_id, row=row,
    )
    choices = _roster_choices(db, owner_user_id=owner_user_id, source_id=source_id)
    names = {str(row["roster_entry_id"]): row["display_name"] for row in choices}
    valid_roster_ids = set(names)
    identity_details = _roster_identity_details(
        db, owner_user_id=owner_user_id, source_id=source_id,
    )
    for choice in choices:
        detail = identity_details.get(str(choice["roster_entry_id"]), {})
        choice["role"] = detail.get("role")
        choice["name"] = detail.get("name")
    turns = result.get("turns")
    if not isinstance(turns, (tuple, list)) or len(turns) != len(turn_ranges) or len(turns) != len(speaker_turns):
        raise AppError(500, "mdt_result_invalid", "Saved transcript turns are invalid")
    try:
        coordinate_map = coordinate_projection_for_result(
            result_id=result_id, source_id=source_id, text=result["text"],
            original_length=result["original_length"], erased_ranges=result["erased_ranges"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise AppError(500, "mdt_result_invalid", "Saved transcript coordinate map is invalid") from exc
    original_turn_ranges: list[tuple[int, int]] = []
    for bounds in turn_ranges:
        mapped = live_to_original(coordinate_map, bounds["start"], bounds["end"])
        if len(mapped) != 1:
            raise AppError(500, "mdt_result_invalid", "Saved transcript turn crosses an erased gap")
        original_turn_ranges.append(mapped[0])
    available_speaker_ids = {turn.get("speaker_id") for turn in turns}
    mappings = {
        row["speaker_id"]: row["roster_entry_id"]
        for row in state["mappings"]
        if row["roster_entry_id"] in valid_roster_ids
        and row["speaker_id"] in available_speaker_ids
    }
    overrides = [row for row in state["overrides"] if row["roster_entry_id"] in valid_roster_ids]
    override_starts = [row["start"] for row in overrides]
    projected_turns: list[dict[str, object]] = []
    for public_turn, original_range in zip(speaker_turns, original_turn_ranges, strict=True):
        start, end = original_range
        override_index = bisect_right(override_starts, start) - 1
        override = overrides[override_index] if override_index >= 0 else None
        if override is not None and override["end"] < end:
            override = None
        speaker_id = public_turn.get("speaker_id")
        effective_id = override["roster_entry_id"] if override is not None else mappings.get(speaker_id)
        kind = "override" if override is not None else "mapping" if effective_id is not None else "unassigned"
        identity = identity_details.get(effective_id, {}) if effective_id is not None else {}
        effective_role = identity.get("role")
        effective_name = identity.get("name")
        projected_turns.append({
            **public_turn,
            "effective_roster_entry_id": UUID(effective_id) if effective_id is not None else None,
            "effective_display_name": names.get(effective_id) if effective_id is not None else None,
            "effective_role": effective_role,
            "effective_name": effective_name,
            "attribution_kind": kind,
        })
    attribution_scope = {
        "kind": "receipt", "source_id": source_id, "receipt_id": result["receipt_id"],
        "capture_epoch": result["capture_epoch"],
    }
    visible_mappings = [
        {"speaker_id": label, "roster_entry_id": UUID(roster_id)}
        for label, roster_id in sorted(mappings.items())
    ]
    return {
        "attribution_revision": revision,
        "attribution_scope": attribution_scope,
        "roster_choices": choices,
        "speaker_mappings": visible_mappings,
        "speaker_turns": projected_turns,
    }


def _replace_interval(
    overrides: list[dict[str, object]], *, start: int, end: int,
    roster_entry_id: str | None,
) -> list[dict[str, object]]:
    output: list[dict[str, object]] = []
    for row in overrides:
        if row["end"] <= start or row["start"] >= end:
            output.append(row)
            continue
        if row["start"] < start:
            output.append({**row, "end": start})
        if row["end"] > end:
            output.append({**row, "start": end})
    if roster_entry_id is not None:
        output.append({"start": start, "end": end, "roster_entry_id": roster_entry_id})
    return sorted(output, key=lambda row: (row["start"], row["end"]))


def update_mdt_speaker_attribution(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    result_id: UUID,
    controller_epoch: int | None,
    expected_attribution_revision: int,
    expected_assignment_revision: int,
    action: str,
    speaker_id: str | None = None,
    roster_entry_id: UUID | None = None,
    start: int | None = None,
    end: int | None = None,
    now=None,
    closed_owner: bool = False,
) -> dict[str, object]:
    """Apply one current speaker mapping/turn override; caller commits."""
    if (not isinstance(actor_user_id, UUID) or not isinstance(transcript_id, UUID)
            or not isinstance(meeting_id, UUID) or not isinstance(result_id, UUID)
            or type(closed_owner) is not bool
            or (closed_owner and controller_epoch is not None)
            or (not closed_owner and (type(controller_epoch) is not int or controller_epoch < 1))
            or type(expected_attribution_revision) is not int or expected_attribution_revision < 0
            or type(expected_assignment_revision) is not int or expected_assignment_revision < 0):
        raise AppError(422, "mdt_speaker_attribution_request_invalid", "Speaker attribution request is invalid")
    if not closed_owner:
        assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
    owner, root, meeting = _scope(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id,
    )
    if meeting.status != ("closed" if closed_owner else "open"):
        raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is None and not closed_owner:
        raise AppError(409, "mdt_capture_state_unknown", "Capture state is unavailable")
    if closed_owner and control is not None and control.capture_state != "stopped":
        raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
    _lock_result_chain(db, result_id=result_id, root_id=root.id, meeting_id=meeting.id)
    result = read_mdt_transcription_result(
        db, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, result_id=result_id, include_assignment_seed=True,
    )
    assignment_revision, _assignment_ranges = _latest(
        db, owner_id=owner.id, result_id=result_id, text=result["text"], lock=True,
        initial=_initial_assignment_seed(result.get("assignment_seed"), result["text"]),
    )
    if assignment_revision != expected_assignment_revision:
        raise AppError(409, "mdt_assignment_stale", "The speech assignment changed. Reload the text and try again")
    if type(action) is not str or action not in {
        "map_speaker", "clear_speaker", "set_turn_override", "clear_turn_override",
    }:
        raise AppError(422, "mdt_speaker_attribution_request_invalid", "Speaker attribution request is invalid")
    if action in {"map_speaker", "clear_speaker"}:
        if (not isinstance(speaker_id, str) or normalize_speaker_id(speaker_id) != speaker_id
                or start is not None or end is not None
                or (action == "map_speaker" and not isinstance(roster_entry_id, UUID))
                or (action == "clear_speaker" and roster_entry_id is not None)):
            raise AppError(422, "mdt_speaker_attribution_request_invalid", "Speaker attribution request is invalid")
        if not any(turn.get("speaker_id") == speaker_id for turn in result["turns"]):
            raise AppError(422, "mdt_speaker_label_unavailable", "Speaker label is unavailable for this audio part")
    else:
        if (type(start) is not int or type(end) is not int or start < 0 or end <= start
                or end > len(result["text"]) or speaker_id is not None
                or (action == "set_turn_override" and not isinstance(roster_entry_id, UUID))
                or (action == "clear_turn_override" and roster_entry_id is not None)):
            raise AppError(422, "mdt_speaker_attribution_request_invalid", "Speaker attribution request is invalid")
        turn_spans = tuple(result["turn_spans"])
        if (start, end) not in turn_spans:
            raise AppError(422, "mdt_speaker_turn_invalid", "Select one current transcript turn")
    choices = _roster_choices(db, owner_user_id=owner.id, source_id=result["source_id"])
    valid_roster_ids = {str(row["roster_entry_id"]) for row in choices}
    if roster_entry_id is not None and str(roster_entry_id) not in valid_roster_ids:
        raise AppError(422, "mdt_speaker_roster_entry_invalid", "Attendee is not listed on this microphone")
    try:
        coordinate_map = coordinate_projection_for_result(
            result_id=result_id, source_id=result["source_id"], text=result["text"],
            original_length=result["original_length"], erased_ranges=result["erased_ranges"],
        )
        original_interval = None
        if action in {"set_turn_override", "clear_turn_override"}:
            original = live_to_original(coordinate_map, start, end)
            if len(original) != 1:
                raise ValueError("Turn crosses an erased gap")
            original_interval = original[0]
    except (TypeError, ValueError) as exc:
        raise AppError(500, "mdt_result_invalid", "Saved transcript coordinate map is invalid") from exc
    attribution_row = db.scalar(select(MDTResultSpeakerAttribution).where(
        MDTResultSpeakerAttribution.result_id == result_id,
    ).with_for_update().execution_options(populate_existing=True))
    attribution_revision, state = _read_encrypted_state(
        db, owner_user_id=owner.id, result_id=result_id, row=attribution_row,
    )
    if attribution_revision != expected_attribution_revision:
        raise AppError(409, "mdt_speaker_attribution_stale", "Speaker attribution changed. Reload the transcript part")
    mappings = {row["speaker_id"]: row["roster_entry_id"] for row in state["mappings"]}
    overrides = list(state["overrides"])
    if action == "map_speaker":
        mappings[speaker_id] = str(roster_entry_id)
    elif action == "clear_speaker":
        mappings.pop(speaker_id, None)
    elif action == "set_turn_override":
        overrides = _replace_interval(
            overrides, start=original_interval[0], end=original_interval[1],
            roster_entry_id=str(roster_entry_id),
        )
    else:
        overrides = _replace_interval(
            overrides, start=original_interval[0], end=original_interval[1], roster_entry_id=None,
        )
    next_state = _encode_state({
        "version": _STATE_VERSION,
        "mappings": [{"speaker_id": label, "roster_entry_id": target}
                     for label, target in mappings.items()],
        "overrides": overrides,
    })
    current = now or utcnow()
    if current.tzinfo is None or transcript_is_expired(root, now=current):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    # Revalidate controller immediately before the single-row state write.
    if not closed_owner:
        assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
    new_revision = attribution_revision + 1
    encrypted = encrypt_json_for_existing_owner(
        db, owner_user_id=owner.id, table="mdt_result_speaker_attributions",
        field="state_encrypted", record_id=result_id, plaintext=next_state,
    )
    if attribution_row is None:
        attribution_row = MDTResultSpeakerAttribution(
            result_id=result_id, revision=new_revision, state_encrypted=encrypted,
            created_at=current, updated_at=current,
        )
    else:
        attribution_row.revision = new_revision
        attribution_row.state_encrypted = encrypted
        attribution_row.updated_at = current
    db.add(attribution_row)
    db.flush()
    readback = read_mdt_result_assignments(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, result_id=result_id,
    )
    current = now or utcnow()
    if current.tzinfo is None or transcript_is_expired(root, now=current):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if closed_owner:
        _fresh_owner, fresh_root, fresh_meeting = _scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id,
        )
        if (fresh_meeting.status != "closed" or fresh_meeting.id != meeting_id
                or transcript_is_expired(fresh_root, now=now or utcnow())):
            raise AppError(409, "mdt_closed_owner_scope_stale", "Closed meeting access has expired or changed")
        assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    else:
        assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
    return readback

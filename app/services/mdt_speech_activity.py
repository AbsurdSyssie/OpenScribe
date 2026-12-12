"""Authorization-adjacent coordination for volatile MDT source activity.

The cache contains only a latest boolean. Routes must authorize each caller
before invoking this module; writes recheck the exact source connection both
before and after the cache operation while canonical lifecycle locks are held.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Transcript
from app.models_mdt_access import MDTRoomCredential, MDTWaitingEntry
from app.models_mdt_capture import MDTSource
from app.models_mdt_control import MDTControlState
from app.models_mdt_coverage import MDTCaptureWindow
from app.models_mdt_source_connection import MDTSourceConnection
from app.services.mdt_access import AuthorizedGuest
from app.services.mdt_control import enforce_mdt_room_liveness
from app.services.mdt_source_connections import assert_mdt_source_connection
from app.services.mdt_source_projection import _room, list_mdt_source_projection
from app.services.mdt_speech_activity_cache import MdtSpeechActivityCache, create_activity_cache

speech_activity_cache = create_activity_cache()
MAX_ACTIVITY_MS = 30 * 60 * 1000


def _utc(value: datetime | None = None) -> datetime:
    result = value if value is not None else datetime.now(timezone.utc)
    if result.tzinfo is None or result.utcoffset() is None:
        raise AppError(500, "mdt_activity_unavailable", "Speech activity is unavailable")
    return result.astimezone(timezone.utc)


def _ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def _live_source_owner_credential_expiry(
    db: Session, *, meeting_id: UUID, waiting_entry_id: UUID,
    team_id: UUID | None, root_expiry: datetime, now: datetime,
) -> datetime | None:
    """Return latest live approved owner credential expiry for a participant source."""
    return db.scalar(select(MDTRoomCredential.expires_at).join(
        MDTWaitingEntry,
        (MDTWaitingEntry.id == MDTRoomCredential.waiting_entry_id)
        & (MDTWaitingEntry.meeting_id == MDTRoomCredential.meeting_id),
    ).where(
        MDTRoomCredential.meeting_id == meeting_id,
        MDTRoomCredential.waiting_entry_id == waiting_entry_id,
        MDTRoomCredential.kind == "guest",
        MDTRoomCredential.revoked_at.is_(None),
        MDTRoomCredential.expires_at > now,
        MDTRoomCredential.expires_at <= root_expiry,
        MDTRoomCredential.team_id_at_issue == team_id,
        MDTWaitingEntry.status == "approved",
    ).order_by(MDTRoomCredential.expires_at.desc()).limit(1)
      .with_for_update().execution_options(populate_existing=True))


def _connection_context(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, source_generation_id: UUID, actor_user_id: UUID | None,
    controller_epoch: int | None, guest: AuthorizedGuest | None,
) -> tuple[datetime, datetime, datetime]:
    """Authorize exact source connection and return its hard expiry and now."""
    connection = assert_mdt_source_connection(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, generation_id=source_generation_id,
        actor_user_id=actor_user_id, controller_epoch=controller_epoch, guest=guest,
    )
    root_expiry = db.scalar(select(Transcript.retention_expires_at).where(
        Transcript.id == transcript_id,
    ))
    state = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    current = _utc()
    source_updated = db.scalar(select(MDTSource.updated_at).where(
        MDTSource.id == source_id, MDTSource.meeting_id == meeting_id,
    ).with_for_update())
    if source_updated is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    activated_at = _utc(connection.activated_at)
    if activated_at < _utc(source_updated):
        raise AppError(409, "mdt_source_generation_stale", "Capture source connection is no longer current")
    if (root_expiry is None or state is None or state.capture_state != "recording"
            or state.capture_epoch != capture_epoch or state.host_lease_expires_at is None
            or _utc(state.host_lease_expires_at) <= current):
        raise AppError(409, "mdt_capture_not_accepting", "MDT capture is not accepting activity")
    hard_expiry = min(_utc(root_expiry), _utc(state.host_lease_expires_at))
    if guest is not None:
        hard_expiry = min(hard_expiry, _utc(guest.expires_at))
    if hard_expiry <= current:
        raise AppError(409, "mdt_capture_not_accepting", "MDT capture is not accepting activity")
    return hard_expiry, current, activated_at


def begin_mdt_speech_activity_publisher(
    db: Session, *, cache: MdtSpeechActivityCache | None = None,
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, capture_epoch: int,
    source_generation_id: UUID, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
) -> dict[str, object]:
    hard_expiry, _current, _activated = _connection_context(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, source_generation_id=source_generation_id,
        actor_user_id=actor_user_id, controller_epoch=controller_epoch, guest=guest,
    )
    active_cache = cache or speech_activity_cache
    lease = active_cache.begin_publisher(
        meeting_id=meeting_id, source_id=source_id, capture_epoch=capture_epoch,
        source_generation=source_generation_id, source_expires_at_ms=_ms(hard_expiry),
    )
    # Keep locks until a final live generation/root/control check succeeds.
    _connection_context(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, source_generation_id=source_generation_id,
        actor_user_id=actor_user_id, controller_epoch=controller_epoch, guest=guest,
    )
    return {"status": "ready" if lease else "unavailable",
            "publisher_nonce": lease.publisher_nonce if lease else None,
            "valid_until_ms": lease.valid_until_ms if lease else None}


def publish_mdt_speech_activity(
    db: Session, *, cache: MdtSpeechActivityCache | None = None,
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, capture_epoch: int,
    source_generation_id: UUID, publisher_nonce: UUID, sequence: int, active: bool,
    actor_user_id: UUID | None = None, controller_epoch: int | None = None,
    guest: AuthorizedGuest | None = None,
) -> dict[str, str]:
    _connection_context(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, source_generation_id=source_generation_id,
        actor_user_id=actor_user_id, controller_epoch=controller_epoch, guest=guest,
    )
    status = (cache or speech_activity_cache).publish(
        meeting_id=meeting_id, source_id=source_id, capture_epoch=capture_epoch,
        source_generation=source_generation_id, publisher_nonce=str(publisher_nonce),
        sequence=sequence, active=active,
    )
    _connection_context(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, source_generation_id=source_generation_id,
        actor_user_id=actor_user_id, controller_epoch=controller_epoch, guest=guest,
    )
    return {"status": status}


def end_mdt_speech_activity_publisher(
    db: Session, *, cache: MdtSpeechActivityCache | None = None,
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, capture_epoch: int,
    source_generation_id: UUID, publisher_nonce: UUID, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
) -> dict[str, str]:
    _connection_context(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, source_generation_id=source_generation_id,
        actor_user_id=actor_user_id, controller_epoch=controller_epoch, guest=guest,
    )
    status = (cache or speech_activity_cache).end_publisher(
        meeting_id=meeting_id, source_id=source_id, capture_epoch=capture_epoch,
        source_generation=source_generation_id, publisher_nonce=str(publisher_nonce),
    )
    _connection_context(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, source_generation_id=source_generation_id,
        actor_user_id=actor_user_id, controller_epoch=controller_epoch, guest=guest,
    )
    return {"status": status}


def read_mdt_speech_activity_projection(
    db: Session, *, cache: MdtSpeechActivityCache | None = None,
    transcript_id: UUID, meeting_id: UUID, actor_user_id: UUID | None = None,
    guest: AuthorizedGuest | None = None,
) -> dict[str, object]:
    """Project at most sixteen source-level latest booleans for an authorized room viewer."""
    root_owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
    if root_owner_id is None or (actor_user_id is None) == (guest is None):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if actor_user_id is not None and root_owner_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if guest is not None and (guest.meeting_id != meeting_id or _utc(guest.expires_at) <= _utc()):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting, _now_locked = _room(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if guest is not None and db.scalar(select(MDTWaitingEntry.id).where(
        MDTWaitingEntry.id == guest.waiting_entry_id,
        MDTWaitingEntry.meeting_id == meeting.id,
        MDTWaitingEntry.status == "approved",
    ).with_for_update()) is None:
        raise AppError(404, "mdt_guest_credential_invalid", "Guest access is invalid or expired")
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    db.flush()
    state = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if state is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    active_cache = cache or speech_activity_cache
    if live.get("room_status") != "open":
        # Liveness may have just closed an abandoned room. Preserve that
        # transition for the route's commit without re-entering an open-room
        # projection that would raise and roll it back.
        return {"enabled": active_cache.enabled,
                "capture_epoch": int(live["capture_epoch"]),
                "capture_state": state.capture_state,
                "sources": []}
    if not active_cache.enabled:
        final_live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
        db.flush()
        final_state = db.scalar(select(MDTControlState).where(
            MDTControlState.meeting_id == meeting_id,
        ).with_for_update().execution_options(populate_existing=True))
        if guest is not None and _utc(guest.expires_at) <= _utc():
            raise AppError(404, "mdt_guest_credential_invalid", "Guest access is invalid or expired")
        return {"enabled": False,
                "capture_epoch": int(final_live["capture_epoch"]),
                "capture_state": final_state.capture_state if final_state else str(final_live["capture_state"]),
                "sources": []}
    # Only after canonical root/meeting/control locks and live checks do we
    # decrypt the bounded source labels and roster names.
    projection = list_mdt_source_projection(
        db, actor_user_id=root_owner_id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    now = _utc()
    active_window = (live.get("capture_state") == "recording" and live.get("host_connected") is True
                     and state.capture_state == "recording" and state.host_lease_expires_at is not None
                     and _utc(state.host_lease_expires_at) > now)
    eligible_rows = []
    connection_rows = {}
    for row in projection:
        source_id = row["source_id"]
        owner_waiting_id = row.get("owner_waiting_entry_id")
        owner_expiry = None
        if owner_waiting_id is not None:
            owner_expiry = _live_source_owner_credential_expiry(
                db, meeting_id=meeting_id, waiting_entry_id=owner_waiting_id,
                team_id=root.team_id, root_expiry=root.retention_expires_at, now=now,
            )
            if owner_expiry is None:
                continue
        connection = db.scalar(select(MDTSourceConnection).where(
            MDTSourceConnection.meeting_id == meeting_id,
            MDTSourceConnection.source_id == source_id,
        ).with_for_update().execution_options(populate_existing=True))
        is_muted = row["host_muted"] or row["participant_muted"]
        source_updated = db.scalar(select(MDTSource.updated_at).where(
            MDTSource.id == source_id, MDTSource.meeting_id == meeting_id,
        ).with_for_update())
        current_generation = bool(
            connection is not None and source_updated is not None
            and connection.capture_epoch == state.capture_epoch
            and _utc(connection.activated_at) >= _utc(source_updated)
        )
        if current_generation:
            connection_rows[source_id] = connection
        if (active_window and not is_muted and current_generation and connection is not None
                and connection.capture_epoch == state.capture_epoch):
            eligible_rows.append({
                "meeting_id": meeting_id, "source_id": source_id,
                "capture_epoch": connection.capture_epoch,
                "source_generation": connection.generation_id,
            })
    # Completion can end one source while the room remains recording. Load
    # at most the current sixteen windows without consulting activity history.
    # Existing window-less legacy connections retain their capture contract.
    if connection_rows:
        windows = {window.id: window for window in db.scalars(select(MDTCaptureWindow).where(
            MDTCaptureWindow.id.in_([connection.generation_id for connection in connection_rows.values()]),
        ).with_for_update().execution_options(populate_existing=True))}
        for source_id, connection in tuple(connection_rows.items()):
            window = windows.get(connection.generation_id)
            window_live = (
                meeting.capture_coverage_version is None if window is None else
                window.transcript_id == transcript_id and window.meeting_id == meeting_id
                and window.source_id == source_id and window.capture_epoch == connection.capture_epoch
                and window.ended_at is None and window.terminal_reason is None
                and not window.clock_regressed
            )
            if not window_live:
                del connection_rows[source_id]
        eligible_rows = [scope for scope in eligible_rows if scope["source_id"] in connection_rows]
    readings = active_cache.read_many(scopes=eligible_rows) if eligible_rows else []
    by_source = {scope["source_id"]: read for scope, read in zip(eligible_rows, readings)}
    final_now = _utc()
    if guest is not None and _utc(guest.expires_at) <= final_now:
        raise AppError(404, "mdt_guest_credential_invalid", "Guest access is invalid or expired")
    final_live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    db.flush()
    final_root_expiry = db.scalar(select(Transcript.retention_expires_at).where(
        Transcript.id == transcript_id,
    ))
    final_state = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    final_active_window = bool(
        final_live.get("capture_state") == "recording" and final_live.get("host_connected") is True
        and final_root_expiry is not None and _utc(final_root_expiry) > final_now
        and final_state is not None and final_state.capture_state == "recording"
        and final_state.capture_epoch == state.capture_epoch
        and final_state.host_lease_expires_at is not None
        and _utc(final_state.host_lease_expires_at) > final_now
    )
    response_sources = []
    for row in projection:
        source_id = row["source_id"]
        owner_waiting_id = row.get("owner_waiting_entry_id")
        current_owner_expiry = None
        if owner_waiting_id is not None:
            current_owner_expiry = _live_source_owner_credential_expiry(
                db, meeting_id=meeting_id, waiting_entry_id=owner_waiting_id,
                team_id=root.team_id, root_expiry=final_root_expiry, now=final_now,
            ) if final_root_expiry is not None else None
            if current_owner_expiry is None:
                continue
        is_muted = row["host_muted"] or row["participant_muted"]
        connection = connection_rows.get(source_id)
        read = by_source.get(source_id)
        valid = bool(final_active_window and not is_muted and connection and read and read.status == "fresh")
        remaining_ms = max(0, min(
            int((_utc(final_root_expiry) - final_now).total_seconds() * 1000) if final_root_expiry else 0,
            int((_utc(final_state.host_lease_expires_at) - final_now).total_seconds() * 1000)
            if final_state and final_state.host_lease_expires_at else 0,
            int((_utc(current_owner_expiry) - final_now).total_seconds() * 1000)
            if current_owner_expiry else MAX_ACTIVITY_MS,
            int((_utc(guest.expires_at) - final_now).total_seconds() * 1000) if guest else MAX_ACTIVITY_MS,
        ))
        response_sources.append({
            "source_id": source_id,
            "source_generation_id": connection.generation_id if connection else None,
            "source_label": row["label"],
            "roster_names": row["roster"],
            "host_muted": row["host_muted"],
            "participant_muted": row["participant_muted"],
            "status": "fresh" if valid else "unavailable",
            "active": read.active if valid and read else None,
            "valid_for_ms": min(read.valid_for_ms, remaining_ms) if valid and read else 0,
        })
    return {
        "enabled": active_cache.enabled,
        "capture_epoch": final_state.capture_epoch if final_state else state.capture_epoch,
        "capture_state": final_state.capture_state if final_state else state.capture_state,
        "sources": response_sources,
    }

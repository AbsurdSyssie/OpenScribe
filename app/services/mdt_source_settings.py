"""Host-controlled source preferences, changed outside a recording epoch."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Transcript
from app.models_mdt_capture import MDTSource
from app.services.mdt_control import assert_mdt_host_controller
from app.services.stt import resolve_selected_team_stt, stt_config_supports_diarization
from app.services.team_transfer import assert_owner_transfer_admission_open


def require_mdt_diarization_provider(db: Session, *, team_id: UUID) -> None:
    """Check eligibility without submitting work or changing provider selection."""
    _selection, config, _model, _language = resolve_selected_team_stt(db, team_id=team_id)
    if not stt_config_supports_diarization(config, connection_type="batch"):
        raise AppError(409, "mdt_diarization_unavailable", "Selected speech provider does not support source diarisation")


def set_mdt_source_diarization(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    source_id: UUID, controller_epoch: int, enabled: bool,
    now: datetime | None = None,
) -> dict[str, object]:
    """Change a preference under the same room locks as start/resume and intake.

    A recording epoch cannot change its setting. Pausing and explicitly resuming
    creates a new epoch; already accepted receipts keep their saved STT contract.
    """
    if type(enabled) is not bool:
        raise AppError(422, "mdt_source_invalid", "Source diarisation preference is invalid")
    try:
        control = assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
        assert_owner_transfer_admission_open(db, owner_user_id=actor_user_id)
        if control["capture_state"] == "recording":
            raise AppError(409, "mdt_source_settings_recording", "Pause recording before changing source diarisation")
        source = db.scalar(select(MDTSource).where(
            MDTSource.id == source_id, MDTSource.meeting_id == meeting_id,
        ).with_for_update().execution_options(populate_existing=True))
        if source is None:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        root = db.get(Transcript, transcript_id)
        if enabled:
            require_mdt_diarization_provider(db, team_id=root.team_id)
        if source.diarization_enabled != enabled:
            current = now or datetime.now(timezone.utc)
            if current.tzinfo is None or current.utcoffset() is None:
                raise ValueError("MDT source timestamps must be timezone-aware")
            if current < source.updated_at:
                raise AppError(409, "mdt_clock_regression", "Source preference clock moved backwards")
            source.diarization_enabled = enabled
            source.updated_at = current
        result = {"source_id": source.id, "diarization_enabled": source.diarization_enabled}
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise

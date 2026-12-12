"""A long deletion transaction cannot commit beyond its live root boundary."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import Transcript, utcnow
from app.models_mdt_control import MDTControlState
from app.models_mdt_deletion import MDTContributionDeletion
from app.models_mdt_snapshots import MDTPatientSnapshotSegment
from app.services import mdt_contribution_deletion as deletion
from app.services.mdt_results import read_mdt_transcription_result
from tests.test_mdt_deletion_generation import deletion_draft


@pytest.mark.real_db_connections
def test_expiry_during_deletion_rolls_back_erasure_warning_and_cancellation(
    db_session, deletion_draft, monkeypatch,
):
    document, room, _ = deletion_draft
    owner_id = document.owner_user_id
    result_id = db_session.scalar(select(MDTPatientSnapshotSegment.result_id).where(
        MDTPatientSnapshotSegment.snapshot_id == document.mdt_patient_source_snapshot_id,
    ))
    epoch = db_session.scalar(select(MDTControlState.controller_epoch).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    expiry = db_session.get(Transcript, room["transcript_id"]).retention_expires_at
    clock = [utcnow()]
    bump = deletion.bump_mdt_patient_source_revisions

    def expire_during_work(*args, **kwargs):
        result = bump(*args, **kwargs)
        clock[0] = expiry + timedelta(seconds=1)
        return result

    monkeypatch.setattr(deletion, "bump_mdt_patient_source_revisions", expire_during_work)
    monkeypatch.setattr(deletion, "utcnow", lambda: clock[0])
    request_id = uuid4()
    with pytest.raises(AppError):
        deletion.delete_mdt_contribution(
            db_session, actor_user_id=owner_id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch, request_id=request_id,
            selections=[{"result_id": result_id, "expected_revision": 1, "ranges": [(0, 9)]}],
        )
    db_session.rollback()
    assert db_session.scalar(select(MDTContributionDeletion.id).where(
        MDTContributionDeletion.request_id == request_id,
    )) is None
    assert read_mdt_transcription_result(
        db_session, actor_user_id=owner_id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result_id,
    )["text"] == "Synthetic Person attended."

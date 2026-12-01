from datetime import timedelta
from uuid import uuid4

import pytest

from app.errors import AppError
from app.models import CaptureActivityLease, User, utcnow
from app.schemas.transcripts import TranscriptStart
from app.services.capture_activity import (
    assert_no_active_capture,
    begin_capture_activity,
    release_capture_activity,
    renew_capture_activity,
)
from app.services.transcripts import start_transcript
from sqlalchemy import select


def test_active_browser_capture_lease_blocks_owner_transfer_or_deletion(db_session, make_team, make_user):
    team = make_team(name=f"Synthetic capture {uuid4()}")
    owner = make_user(email=f"capture-{uuid4()}@example.com", team=team)
    db_session.add(owner)
    db_session.commit()
    transcript = start_transcript(db_session, owner, TranscriptStart(title="Synthetic capture"))
    lease = CaptureActivityLease(
        id=uuid4(), owner_user_id=owner.id, transcript_id=transcript.id, source="vad",
        lease_expires_at=utcnow() + timedelta(seconds=30),
    )
    db_session.add(lease)
    db_session.commit()
    db_session.scalar(select(User).where(User.id == owner.id).with_for_update())
    with pytest.raises(AppError) as error:
        assert_no_active_capture(db_session, owner_user_id=owner.id)
    assert error.value.code == "active_capture"


def test_expired_browser_capture_lease_does_not_block_owner(db_session, make_team, make_user):
    team = make_team(name=f"Synthetic expired capture {uuid4()}")
    owner = make_user(email=f"expired-capture-{uuid4()}@example.com", team=team)
    db_session.add(owner)
    db_session.commit()
    transcript = start_transcript(db_session, owner, TranscriptStart(title="Synthetic expired capture"))
    db_session.add(CaptureActivityLease(
        id=uuid4(), owner_user_id=owner.id, transcript_id=transcript.id, source="dictation",
        lease_expires_at=utcnow() - timedelta(seconds=1),
    ))
    db_session.commit()
    db_session.scalar(select(User).where(User.id == owner.id).with_for_update())
    assert_no_active_capture(db_session, owner_user_id=owner.id)


def test_capture_lease_admission_renewal_and_release(db_session, make_team, make_user):
    team = make_team(name=f"Synthetic capture lifecycle {uuid4()}")
    owner = make_user(email=f"capture-lifecycle-{uuid4()}@example.com", team=team)
    db_session.add(owner)
    db_session.commit()
    transcript = start_transcript(db_session, owner, TranscriptStart(title="Synthetic capture lifecycle"))

    lease = begin_capture_activity(
        db_session, owner_user_id=owner.id, transcript_id=transcript.id, source="dictation",
    )
    assert lease.owner_user_id == owner.id
    with pytest.raises(AppError) as error:
        db_session.scalar(select(User).where(User.id == owner.id).with_for_update())
        assert_no_active_capture(db_session, owner_user_id=owner.id)
    assert error.value.code == "active_capture"

    renewed = renew_capture_activity(db_session, owner_user_id=owner.id, lease_id=lease.id)
    assert renewed.lease_expires_at > lease.created_at
    release_capture_activity(db_session, owner_user_id=owner.id, lease_id=lease.id)
    db_session.scalar(select(User).where(User.id == owner.id).with_for_update())
    assert_no_active_capture(db_session, owner_user_id=owner.id)


def test_browser_live_chunk_uses_capture_activity_api(client, db_session, make_user):
    owner = make_user(email="capture-api@example.com")
    transcript = start_transcript(db_session, owner, TranscriptStart(title="Synthetic live capture"))
    client.post("/login", data={"email": owner.email, "password": "password-1"}, follow_redirects=False)

    lease = client.post(
        "/api/v1/capture-activity",
        json={"transcript_id": str(transcript.id), "source": "live_chunk"},
    )
    assert lease.status_code == 201
    lease_url = f"/api/v1/capture-activity/{lease.json()['id']}"
    assert client.post(f"{lease_url}/renew").status_code == 200
    assert client.delete(lease_url).status_code == 204

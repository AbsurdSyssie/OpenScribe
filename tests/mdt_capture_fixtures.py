"""Synthetic setup helpers for explicit MDT recording selection in tests."""
from sqlalchemy import select

from app.models_mdt import MDTPatientAgendaEntry
from app.services.mdt_control import open_mdt_meeting
from app.services.mdt_rooms import add_mdt_patient
from app.services.mdt_timeline import select_mdt_patient


def open_room_with_selected_patient(db, *, owner, room, now=None, patient_id=None):
    """Open a synthetic meeting, select a real same-room patient, and return its controller."""
    patient_id = patient_id or db.scalar(select(MDTPatientAgendaEntry.id).where(
        MDTPatientAgendaEntry.meeting_id == room["meeting_id"],
    ).order_by(MDTPatientAgendaEntry.position).limit(1))
    if patient_id is None:
        patient_id = add_mdt_patient(
            db, owner, transcript_id=room["transcript_id"], patient_name="Synthetic capture patient",
        )["id"]
    opened = open_mdt_meeting(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    selected_at = opened["host_last_seen_at"]
    select_mdt_patient(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=opened["controller_epoch"],
        selected_patient_id=patient_id, now=selected_at,
    )
    # Selection is an explicit precondition for the first capture. Commit it
    # independently so a later negative-path rollback does not erase the setup.
    db.commit()
    return opened, patient_id

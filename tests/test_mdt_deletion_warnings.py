"""Deleted contribution warnings are exact, content-free and draft-preserving."""
from uuid import uuid4

from app.models import GeneratedDocument, utcnow
from app.models_mdt_deletion import MDTContributionDeletion, MDTContributionSnapshotWarning
from app.services.mdt_access import authorize_guest
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_draft_review import list_ready_mdt_patient_drafts, read_ready_mdt_patient_draft
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from tests.test_mdt_access import _admit_guest
from tests.test_mdt_draft_review import _draft


def test_deleted_contribution_marks_only_affected_draft_for_host_and_guest(db_session, make_user):
    owner = make_user()
    room = create_mdt_meeting(db_session, owner, name="Synthetic deletion warning", meeting_date=utcnow().date())
    scope = {name: room[name] for name in ("transcript_id", "meeting_id")}
    acquire_host_controller(db_session, actor_user_id=owner.id, **scope)
    patient = add_mdt_patient(db_session, owner, transcript_id=scope["transcript_id"],
                              patient_name="Synthetic patient")["id"]
    old = _draft(db_session, owner, room, patient, 1, "Synthetic affected draft")
    untouched = _draft(db_session, owner, room, patient, 2, "Synthetic unaffected draft")
    operation = MDTContributionDeletion(
        id=uuid4(), **scope, request_id=uuid4(), selection_digest="a" * 64,
    )
    db_session.add(operation)
    db_session.flush()
    snapshot_id = db_session.get(GeneratedDocument, old).mdt_patient_source_snapshot_id
    db_session.add(MDTContributionSnapshotWarning(operation_id=operation.id, snapshot_id=snapshot_id, **scope))
    _waiting, grant = _admit_guest(db_session, owner, room, display_name="Synthetic reviewer",
                                  browser="synthetic-deletion-review")
    db_session.commit()
    guest = authorize_guest(db_session, selector=grant.selector, token=grant.token,
                             browser_binding="synthetic-deletion-review", **scope)

    for principal in ({"owner": owner}, {"guest": guest}):
        page = list_ready_mdt_patient_drafts(db_session, patient_id=patient, **scope, **principal)
        listed = {item["id"]: item for item in page["items"]}
        assert listed[old]["contribution_deleted"] is True
        assert listed[old]["source_changed"] is True
        assert listed[untouched]["contribution_deleted"] is False
        detail = read_ready_mdt_patient_draft(db_session, patient_id=patient, draft_id=old, **scope, **principal)
        assert detail["contribution_deleted"] is True
        assert detail["text"] == "Synthetic affected draft"
        assert "selection_digest" not in detail and "snapshot_id" not in detail

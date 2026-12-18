from datetime import date, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import TeamRole, TemplateMode, TemplateScope, Transcript, utcnow
from app.models_mdt_generation_preferences import (
    MDTMeetingTemplatePreference, MDTPatientTemplatePreference,
)
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_generation_preferences import (
    read_mdt_generation_preferences,
    resolve_effective_mdt_template,
    set_mdt_meeting_default_template,
    set_mdt_patient_template_selection,
    set_mdt_preparation_default_template,
    set_mdt_preparation_patient_template_selection,
)
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_timeline import select_mdt_patient


def _room(db, owner):
    room = create_mdt_meeting(
        db, owner, name="Synthetic preference meeting", meeting_date=date(2026, 12, 11),
    )
    patient_a = add_mdt_patient(db, owner, transcript_id=room["transcript_id"], patient_name="Synthetic A")
    patient_b = add_mdt_patient(db, owner, transcript_id=room["transcript_id"], patient_name="Synthetic B")
    controller = acquire_host_controller(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )
    return room, patient_a["id"], patient_b["id"], controller["controller_epoch"]


def _template(make_template, owner, *, name):
    return make_template(
        scope=TemplateScope.user, owner=owner, actor=owner, name=name,
        prompt_text="Synthetic instruction.", mode=TemplateMode.freeform,
    )


def test_meeting_default_patient_override_and_explicit_inheritance(
    db_session, make_user, make_template,
):
    owner = make_user(email=f"mdt-template-owner-{uuid4()}@example.com")
    room, patient_a, patient_b, epoch = _room(db_session, owner)
    default = _template(make_template, owner, name="Synthetic meeting default")
    override = _template(make_template, owner, name="Synthetic patient override")

    projection = set_mdt_meeting_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=default.id,
    )
    assert projection["default_template_id"] == default.id
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_b, controller_epoch=epoch,
        selection_mode="selected", template_id=override.id,
    )
    projection = set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_a, controller_epoch=epoch,
        selection_mode="inherit",
    )
    projected = {row["patient_id"]: row for row in projection["patients"]}
    assert projected[patient_a]["selection_mode"] == "inherit"
    assert projected[patient_a]["effective_template_id"] == default.id
    assert projected[patient_b]["selection_mode"] == "selected"
    assert projected[patient_b]["effective_template_id"] == override.id

    inherited = resolve_effective_mdt_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_a,
    )
    selected = resolve_effective_mdt_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_b,
    )
    assert (inherited.template.id, inherited.version.id, inherited.selection_source) == (
        default.id, default.versions[-1].id, "meeting_default",
    )
    assert inherited.inherits_meeting_default is True
    assert (selected.template.id, selected.selection_source) == (override.id, "patient_override")

    set_mdt_meeting_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=None,
    )
    with pytest.raises(AppError) as no_default:
        resolve_effective_mdt_template(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=patient_a,
        )
    assert no_default.value.code == "mdt_template_required"
    assert resolve_effective_mdt_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_b,
    ).template.id == override.id


def test_preparation_template_changes_need_no_live_controller_and_lock_after_open(
    db_session, make_user, make_template,
):
    owner = make_user(email=f"mdt-template-preparation-{uuid4()}@example.com")
    room = create_mdt_meeting(
        db_session, owner, name="Synthetic preparation", meeting_date=date(2026, 12, 11),
        is_new_room=True,
    )
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"], patient_name=None)
    default = _template(make_template, owner, name="Synthetic preparation default")
    selected = _template(make_template, owner, name="Synthetic preparation override")

    projection = set_mdt_preparation_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], template_id=default.id,
    )
    projection = set_mdt_preparation_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient["id"],
        selection_mode="selected", template_id=selected.id,
    )
    assert projection["default_template_id"] == default.id
    assert projection["patients"][0]["effective_template_id"] == selected.id

    from app.services.mdt_control import open_mdt_meeting
    opened = open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )
    assert opened["phase"] == "open"
    with pytest.raises(AppError) as no_longer_preparing:
        set_mdt_preparation_default_template(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], template_id=None,
        )
    assert no_longer_preparing.value.code == "mdt_preparation_closed"


def test_recording_limits_patient_preference_mutations_to_active_patient_or_no_patient(
    db_session, make_user, make_template,
):
    owner = make_user(email=f"mdt-template-scope-{uuid4()}@example.com")
    room, patient_a, patient_b, epoch = _room(db_session, owner)
    template = _template(make_template, owner, name="Synthetic scoped template")
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, selected_patient_id=patient_a,
        now=utcnow(), expected_revision=0,
    )
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, action="start", now=utcnow(),
    )
    with pytest.raises(AppError) as another_patient:
        set_mdt_patient_template_selection(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=patient_b, controller_epoch=epoch,
            selection_mode="selected", template_id=template.id,
        )
    assert another_patient.value.code == "mdt_patient_scope_conflict"
    with pytest.raises(AppError) as default_change:
        set_mdt_meeting_default_template(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=template.id,
        )
    assert default_change.value.code == "mdt_patient_scope_conflict"
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_a, controller_epoch=epoch,
        selection_mode="selected", template_id=template.id,
    )

    selection = select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, selected_patient_id=None,
        now=utcnow(), expected_revision=1,
    )
    assert selection["selection_known"] is True
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_b, controller_epoch=epoch,
        selection_mode="selected", template_id=template.id,
    )
    set_mdt_meeting_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=template.id,
    )


def test_deleted_templates_remain_selected_and_never_fall_back(
    db_session, make_user, make_template,
):
    owner = make_user(email=f"mdt-template-delete-{uuid4()}@example.com")
    room, patient_a, patient_b, epoch = _room(db_session, owner)
    default = _template(make_template, owner, name="Synthetic retained default")
    override = _template(make_template, owner, name="Synthetic retained override")
    set_mdt_meeting_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=default.id,
    )
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_b, controller_epoch=epoch,
        selection_mode="selected", template_id=override.id,
    )
    override.is_active = False
    db_session.commit()
    with pytest.raises(AppError) as archived_override:
        resolve_effective_mdt_template(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=patient_b,
        )
    assert archived_override.value.code == "mdt_template_unavailable"
    override.is_active = True
    db_session.commit()
    db_session.delete(override)
    db_session.commit()

    projection = read_mdt_generation_preferences(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    patient_projection = {row["patient_id"]: row for row in projection["patients"]}
    assert patient_projection[patient_b]["selection_mode"] == "selected"
    assert patient_projection[patient_b]["effective_template_id"] == override.id
    with pytest.raises(AppError) as deleted_override:
        resolve_effective_mdt_template(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=patient_b,
        )
    assert deleted_override.value.code == "mdt_template_unavailable"

    db_session.delete(default)
    db_session.commit()
    with pytest.raises(AppError) as deleted_default:
        resolve_effective_mdt_template(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=patient_a,
        )
    assert deleted_default.value.code == "mdt_template_unavailable"


def test_template_preferences_are_host_owned_same_room_and_expiry_scoped(
    db_session, make_team, make_user, make_template,
):
    team = make_team(name=f"MDT preference team {uuid4()}")
    owner = make_user(email=f"mdt-preference-owner-{uuid4()}@example.com", team=team)
    other_owner = make_user(email=f"mdt-preference-other-{uuid4()}@example.com", team=team)
    admin = make_user(email=f"mdt-preference-admin-{uuid4()}@example.com", is_system_admin=True)
    room, patient_a, _patient_b, epoch = _room(db_session, owner)
    _other_room, other_patient, _other_patient_b, _other_epoch = _room(db_session, other_owner)
    template = _template(make_template, owner, name="Synthetic owner template")
    other_template = _template(make_template, other_owner, name="Synthetic other-owner template")

    with pytest.raises(AppError):
        set_mdt_meeting_default_template(
            db_session, actor_user_id=other_owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=template.id,
        )
    with pytest.raises(AppError):
        read_mdt_generation_preferences(
            db_session, actor_user_id=admin.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"],
        )
    with pytest.raises(AppError) as wrong_patient:
        set_mdt_patient_template_selection(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=other_patient, controller_epoch=epoch,
            selection_mode="selected", template_id=template.id,
        )
    assert wrong_patient.value.code == "mdt_patient_entry_not_found"
    with pytest.raises(AppError) as wrong_template:
        set_mdt_patient_template_selection(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=patient_a, controller_epoch=epoch,
            selection_mode="selected", template_id=other_template.id,
        )
    assert wrong_template.value.code == "mdt_template_unavailable"

    set_mdt_meeting_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=template.id,
    )
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_a, controller_epoch=epoch,
        selection_mode="selected", template_id=template.id,
    )
    row = db_session.get(MDTPatientTemplatePreference, (room["meeting_id"], patient_a))
    assert row is not None and row.template_id == template.id
    assert db_session.get(MDTMeetingTemplatePreference, room["meeting_id"]).template_id == template.id

    root = db_session.get(Transcript, room["transcript_id"])
    root.retention_expires_at = utcnow() - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(AppError):
        read_mdt_generation_preferences(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"],
        )

    root = db_session.get(Transcript, room["transcript_id"])
    db_session.delete(root)
    db_session.commit()
    assert db_session.get(MDTMeetingTemplatePreference, room["meeting_id"]) is None
    assert db_session.get(MDTPatientTemplatePreference, (room["meeting_id"], patient_a)) is None

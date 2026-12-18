"""Role labels have no bearing on permission or ownership."""
import json
from uuid import uuid4

from sqlalchemy import select

from app.errors import AppError
from app.models_mdt_capture import MDTSource, MDTSourceRosterEntry
from app.models_mdt_generation_preferences import MDTMeetingTemplatePreference
from app.models_mdt_roles import MDTLocalAttendee, MDTMeetingRole, MDTTeamRoles
from app.services.mdt_rooms import _decrypt, _encrypt
from app.models_mdt_control import MDTControlState
from app.models import Team, User
from app.services.mdt_rooms import _meeting_scope

DEFAULT_ROLES = ("GP", "Consultant", "Clinical Pharmacist", "Nurse", "Community Nurse",
                 "Occupational Therapist", "Physiotherapist", "Social Worker", "Care Coordinator",
                 "MDT Coordinator", "Other")
MAX_ROLE_COUNT = 32
MAX_ROLE_LABEL_LENGTH = 80


def _normalize_labels(labels):
    if not isinstance(labels, list) or not 1 <= len(labels) <= MAX_ROLE_COUNT:
        raise AppError(422, "mdt_roles_invalid", "Provide between 1 and 32 role labels")
    result = []
    seen = set()
    for label in labels:
        if not isinstance(label, str):
            raise AppError(422, "mdt_roles_invalid", "Role labels must be text")
        value = label.strip()
        if not value or len(value) > MAX_ROLE_LABEL_LENGTH or any(ord(c) < 32 for c in value):
            raise AppError(422, "mdt_roles_invalid", "Role labels must contain 1 to 80 plain-text characters")
        key = value.casefold()
        if key in seen:
            raise AppError(422, "mdt_roles_invalid", "Role labels must be unique")
        seen.add(key)
        result.append(value)
    return result


def team_library(db, team_id):
    row = db.get(MDTTeamRoles, team_id)
    return {"labels": json.loads(row.labels) if row else list(DEFAULT_ROLES),
            "revision": row.revision if row else 0}


def save_team_library(db, *, team_id, labels, expected_revision):
    normalized = _normalize_labels(labels)
    if type(expected_revision) is not int or expected_revision < 0:
        raise AppError(422, "mdt_roles_revision_invalid", "Role library revision is invalid")
    team = db.scalar(select(Team.id).where(Team.id == team_id)
                     .with_for_update())
    if team is None:
        raise AppError(404, "team_not_found", "Team was not found")
    row = db.scalar(select(MDTTeamRoles).where(MDTTeamRoles.team_id == team_id)
                    .with_for_update().execution_options(populate_existing=True))
    current = row.revision if row else 0
    if current != expected_revision:
        raise AppError(409, "mdt_roles_revision_conflict", "The role library changed. Reload and try again.")
    if row is None:
        row = MDTTeamRoles(team_id=team_id, labels=json.dumps(normalized, ensure_ascii=False), revision=1)
        db.add(row)
    else:
        row.labels = json.dumps(normalized, ensure_ascii=False)
        row.revision += 1
    db.flush()
    return {"labels": normalized, "revision": row.revision}


def add_role(db, owner_id, meeting_id, label):
    label = label.strip() if isinstance(label, str) else ""
    if not label or len(label) > MAX_ROLE_LABEL_LENGTH or any(ord(c) < 32 for c in label):
        raise AppError(422, "mdt_role_invalid", "Role label must contain 1 to 80 plain-text characters")
    if len(list_roles(db, owner_id=owner_id, meeting_id=meeting_id, include_disabled=True)) >= MAX_ROLE_COUNT:
        raise AppError(409, "mdt_role_limit", "This meeting already has the maximum number of roles")
    existing = list_roles(db, owner_id=owner_id, meeting_id=meeting_id, include_disabled=True)
    if any(row["label"].casefold() == label.casefold() for row in existing):
        raise AppError(409, "mdt_role_duplicate", "That meeting role already exists")
    role_id = uuid4()
    db.add(MDTMeetingRole(id=role_id, meeting_id=meeting_id, label_encrypted=_encrypt(
        db, owner_id=owner_id, table="mdt_meeting_roles", field="label_encrypted",
        record_id=role_id, plaintext=label)))
    db.flush()
    return {"id": role_id, "label": label, "enabled": True}


def _owner_meeting(db, *, owner_id, transcript_id, meeting_id=None):
    owner = db.get(User, owner_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    if (meeting_id is not None and meeting.id != meeting_id) or meeting.status != "open":
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return root, meeting


def add_meeting_role(db, *, owner_id, transcript_id, label):
    _root, meeting = _owner_meeting(db, owner_id=owner_id, transcript_id=transcript_id)
    return add_role(db, owner_id, meeting.id, label)


def set_meeting_role_enabled(db, *, owner_id, transcript_id, role_id, enabled):
    if type(enabled) is not bool:
        raise AppError(422, "mdt_role_invalid", "Role setting is invalid")
    _root, meeting = _owner_meeting(db, owner_id=owner_id, transcript_id=transcript_id)
    row = db.scalar(select(MDTMeetingRole).where(
        MDTMeetingRole.id == role_id, MDTMeetingRole.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise AppError(404, "mdt_role_not_found", "Meeting role was not found")
    row.enabled = enabled
    db.flush()
    label = _decrypt(db, owner_id=owner_id, table="mdt_meeting_roles",
                     field="label_encrypted", record_id=row.id, stored=row.label_encrypted)
    return {"id": row.id, "label": label, "enabled": row.enabled}


def set_attribution_style(db, *, owner_id, transcript_id, attribution_style):
    if attribution_style not in {"role", "role_name"}:
        raise AppError(422, "mdt_attribution_style_invalid", "Attribution style is invalid")
    _root, meeting = _owner_meeting(db, owner_id=owner_id, transcript_id=transcript_id)
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is not None and control.capture_state == "recording":
        raise AppError(409, "mdt_roles_locked", "Pause recording before changing attribution style")
    meeting.attribution_style = attribution_style
    meeting.revision += 1
    db.flush()
    return {"attribution_style": attribution_style, "revision": meeting.revision}


def setup_meeting(db, *, owner, meeting, default_template_id, attribution_style):
    meeting.attribution_style = attribution_style
    if default_template_id:
        from app.services.mdt_generation_preferences import resolve_mdt_template_version
        resolve_mdt_template_version(db, owner=owner, template_id=default_template_id)
        db.add(MDTMeetingTemplatePreference(meeting_id=meeting.id, template_id=default_template_id))
    for label in team_library(db, owner.team_id)["labels"]:
        add_role(db, owner.id, meeting.id, label)
    db.flush()


def list_roles(db, *, owner_id, meeting_id, include_disabled=False):
    roles = []
    for row in db.scalars(select(MDTMeetingRole).where(MDTMeetingRole.meeting_id == meeting_id)):
        if row.enabled or include_disabled:
            item = {"id": row.id, "label": _decrypt(db, owner_id=owner_id, table="mdt_meeting_roles",
                    field="label_encrypted", record_id=row.id, stored=row.label_encrypted)}
            if include_disabled:
                item["enabled"] = row.enabled
            roles.append(item)
    return sorted(roles, key=lambda item: item["label"].casefold())


def local_attendees(db, owner_id, meeting_id):
    roles = {row["id"]: row["label"] for row in list_roles(
        db, owner_id=owner_id, meeting_id=meeting_id, include_disabled=True)}
    return [{"id": row.id, "role_id": row.role_id, "role": roles[row.role_id],
             "name": _decrypt(db, owner_id=owner_id, table="mdt_local_attendees",
                              field="name_encrypted", record_id=row.id, stored=row.name_encrypted)}
            for row in db.scalars(select(MDTLocalAttendee).where(
                MDTLocalAttendee.meeting_id == meeting_id).order_by(MDTLocalAttendee.id))]


def bind_local_roster(db, owner_id, source):
    from app.services.mdt_capture import MDT_MAX_SOURCE_ROSTER
    db.flush()
    roster = list(db.scalars(select(MDTSourceRosterEntry).where(
        MDTSourceRosterEntry.source_id == source.id)))
    bound = {row.local_attendee_id for row in roster}
    position = max((row.position for row in roster), default=-1) + 1
    for member in local_attendees(db, owner_id, source.meeting_id):
        if member["id"] in bound:
            continue
        if position >= MDT_MAX_SOURCE_ROSTER:
            raise AppError(409, "mdt_source_roster_limit", "The microphone roster is full")
        label = " · ".join(filter(None, [member["role"], member["name"]]))
        rid = uuid4()
        db.add(MDTSourceRosterEntry(id=rid, meeting_id=source.meeting_id, source_id=source.id,
            local_attendee_id=member["id"], position=position, display_name_encrypted=_encrypt(
                db, owner_id=owner_id, table="mdt_source_roster_entries", field="display_name_encrypted",
                record_id=rid, plaintext=label)))
        position += 1


def add_local_attendee(db, owner_id, meeting_id, role_id, name=None):
    roles = list_roles(db, owner_id=owner_id, meeting_id=meeting_id)
    if not any(r["id"] == role_id for r in roles):
        raise AppError(422, "mdt_role_invalid", "Choose a meeting role")
    from app.services.mdt_capture import MDT_MAX_SOURCE_ROSTER
    if len(local_attendees(db, owner_id, meeting_id)) >= MDT_MAX_SOURCE_ROSTER:
        raise AppError(409, "mdt_source_roster_limit", "The microphone roster is full")
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is not None and control.capture_state == "recording":
        raise AppError(409, "mdt_roles_locked", "Pause recording before adding a local attendee")
    if db.scalar(select(MDTSource.id).where(
        MDTSource.meeting_id == meeting_id, MDTSource.source_kind == "host",
    ).limit(1)) is not None:
        raise AppError(409, "mdt_local_roster_locked", "Add local attendees before registering the host microphone")
    key = uuid4()
    name_value = name.strip() if isinstance(name, str) else ""
    if len(name_value) > 120 or any(ord(c) < 32 for c in name_value):
        raise AppError(422, "mdt_attendee_name_invalid", "Attendee name must be 120 characters or fewer")
    db.add(MDTLocalAttendee(id=key, meeting_id=meeting_id, role_id=role_id, name_encrypted=_encrypt(
        db, owner_id=owner_id, table="mdt_local_attendees", field="name_encrypted",
        record_id=key, plaintext=name_value)))
    db.flush()

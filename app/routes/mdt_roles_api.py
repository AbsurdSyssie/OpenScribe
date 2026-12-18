"""Team role defaults and owner-scoped MDT meeting role settings."""
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import AppError
from app.main import (
    AuthenticatedContext,
    error_responses,
    require_api_csrf,
    require_full_context,
    require_user_manager,
)
from app.schemas.mdt_roles import (
    MDTAttributionStyleUpdate,
    MDTLocalAttendeeCreate,
    MDTLocalAttendeeList,
    MDTLocalAttendeeProjection,
    MDTMeetingRoleCreate,
    MDTMeetingRoleEnabledUpdate,
    MDTMeetingRoleProjection,
    MDTMeetingRolesProjection,
    MDTTeamRoleLibrary,
    MDTTeamRoleLibraryUpdate,
)
from app.services.mdt_roles import (
    add_local_attendee,
    add_meeting_role,
    list_roles,
    local_attendees,
    save_team_library,
    set_attribution_style,
    set_meeting_role_enabled,
    team_library,
)
from app.services.mdt_rooms import read_mdt_meeting


router = APIRouter(prefix="/api/v1/mdt", dependencies=[Depends(require_api_csrf)])


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"


@router.get("/role-library", response_model=MDTTeamRoleLibrary, responses=error_responses)
def get_team_role_library(
    response: Response,
    context: AuthenticatedContext = Depends(require_user_manager),
    db: Session = Depends(get_db),
):
    _no_store(response)
    if context.user.team_id is None:
        raise AppError(403, "forbidden", "An active team is required to manage role labels")
    return MDTTeamRoleLibrary(**team_library(db, context.user.team_id))


@router.put("/role-library", response_model=MDTTeamRoleLibrary, responses=error_responses)
def update_team_role_library(
    payload: MDTTeamRoleLibraryUpdate,
    response: Response,
    context: AuthenticatedContext = Depends(require_user_manager),
    db: Session = Depends(get_db),
):
    _no_store(response)
    if context.user.team_id is None:
        raise AppError(403, "forbidden", "An active team is required to manage role labels")
    result = save_team_library(
        db, team_id=context.user.team_id, labels=payload.labels,
        expected_revision=payload.expected_revision,
    )
    db.commit()
    return MDTTeamRoleLibrary(**result)


@router.get("/meetings/{transcript_id}/roles", response_model=MDTMeetingRolesProjection, responses=error_responses)
def get_meeting_roles(
    transcript_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    roles = list_roles(db, owner_id=context.user.id, meeting_id=meeting["meeting_id"], include_disabled=True)
    return MDTMeetingRolesProjection(
        attribution_style=meeting.get("attribution_style", "role"),
        roles=[MDTMeetingRoleProjection(**item) for item in roles],
    )


@router.post("/meetings/{transcript_id}/roles", response_model=MDTMeetingRoleProjection,
            status_code=201, responses=error_responses)
def create_meeting_role(
    transcript_id: UUID,
    payload: MDTMeetingRoleCreate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    result = add_meeting_role(db, owner_id=context.user.id,
                              transcript_id=transcript_id, label=payload.label)
    db.commit()
    return MDTMeetingRoleProjection(**result)


@router.patch("/meetings/{transcript_id}/roles/{role_id}", response_model=MDTMeetingRoleProjection,
             responses=error_responses)
def update_meeting_role(
    transcript_id: UUID,
    role_id: UUID,
    payload: MDTMeetingRoleEnabledUpdate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = set_meeting_role_enabled(
        db, owner_id=context.user.id, transcript_id=transcript_id,
        role_id=role_id, enabled=payload.enabled,
    )
    db.commit()
    return MDTMeetingRoleProjection(**result)


@router.patch("/meetings/{transcript_id}/role-settings", responses=error_responses)
def update_meeting_attribution_style(
    transcript_id: UUID,
    payload: MDTAttributionStyleUpdate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = set_attribution_style(
        db, owner_id=context.user.id, transcript_id=transcript_id,
        attribution_style=payload.attribution_style,
    )
    db.commit()
    return result


@router.get("/meetings/{transcript_id}/local-attendees", response_model=MDTLocalAttendeeList,
            responses=error_responses)
def get_local_attendees(
    transcript_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    return MDTLocalAttendeeList(items=[MDTLocalAttendeeProjection(**item) for item in local_attendees(
        db, owner_id=context.user.id, meeting_id=meeting["meeting_id"],
    )])


@router.post("/meetings/{transcript_id}/local-attendees", response_model=MDTLocalAttendeeList,
            status_code=201, responses=error_responses)
def create_local_attendee(
    transcript_id: UUID,
    payload: MDTLocalAttendeeCreate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    add_local_attendee(
        db, owner_id=context.user.id, meeting_id=meeting["meeting_id"],
        role_id=payload.role_id, name=payload.name,
    )
    db.commit()
    return MDTLocalAttendeeList(items=[MDTLocalAttendeeProjection(**item) for item in local_attendees(
        db, owner_id=context.user.id, meeting_id=meeting["meeting_id"],
    )])

"""Host-only MDT meeting and agenda JSON API."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import AuthenticatedContext, error_responses, require_api_csrf, require_full_context
from app.schemas.mdt import (
    MDTMeetingCreate,
    MDTMeetingDetail,
    MDTMeetingList,
    MDTPatientAgendaEntryDetail,
    MDTPatientAgendaList,
    MDTPatientCreate,
    MDTPatientUpdate,
)
from app.services.mdt_rooms import (
    add_mdt_patient,
    create_mdt_meeting,
    delete_mdt_meeting,
    list_mdt_agenda,
    list_mdt_meetings,
    read_mdt_meeting,
    update_mdt_patient,
)


router = APIRouter(
    prefix="/api/v1/mdt",
    dependencies=[Depends(require_api_csrf)],
)


@router.post("/meetings", response_model=MDTMeetingDetail, status_code=201, responses=error_responses)
def create_meeting(
    payload: MDTMeetingCreate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    result = create_mdt_meeting(db, context.user, name=payload.name, meeting_date=payload.meeting_date)
    return MDTMeetingDetail(**result)


@router.get("/meetings", response_model=MDTMeetingList, responses=error_responses)
def list_meetings(
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return MDTMeetingList(items=[MDTMeetingDetail(**item) for item in list_mdt_meetings(db, context.user)])


@router.get("/meetings/{transcript_id}", response_model=MDTMeetingDetail, responses=error_responses)
def get_meeting(
    transcript_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return MDTMeetingDetail(**read_mdt_meeting(db, context.user, transcript_id=transcript_id))


@router.delete(
    "/meetings/{transcript_id}/{meeting_id}",
    status_code=204,
    responses=error_responses,
)
def delete_meeting(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    delete_mdt_meeting(db, context.user, transcript_id=transcript_id, meeting_id=meeting_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/meetings/{transcript_id}/patients", response_model=MDTPatientAgendaList, responses=error_responses)
def list_patients(
    transcript_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    items = [MDTPatientAgendaEntryDetail(**item) for item in list_mdt_agenda(db, context.user, transcript_id=transcript_id)]
    return MDTPatientAgendaList(items=items)


@router.post(
    "/meetings/{transcript_id}/patients",
    response_model=MDTPatientAgendaEntryDetail,
    status_code=201,
    responses=error_responses,
)
def create_patient(
    transcript_id: UUID,
    payload: MDTPatientCreate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    result = add_mdt_patient(
        db, context.user, transcript_id=transcript_id, patient_name=payload.patient_name,
        hospital_id=payload.hospital_id, nhs_number=payload.nhs_number, date_of_birth=payload.date_of_birth,
    )
    return MDTPatientAgendaEntryDetail(**result)


@router.patch(
    "/meetings/{transcript_id}/patients/{patient_id}",
    response_model=MDTPatientAgendaEntryDetail,
    responses=error_responses,
)
def update_patient(
    transcript_id: UUID,
    patient_id: UUID,
    payload: MDTPatientUpdate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    result = update_mdt_patient(
        db, context.user, transcript_id=transcript_id, patient_id=patient_id,
        patient_name=payload.patient_name, hospital_id=payload.hospital_id,
        nhs_number=payload.nhs_number, date_of_birth=payload.date_of_birth,
        fields_set=set(payload.model_fields_set),
    )
    return MDTPatientAgendaEntryDetail(**result)

"""Bounded, authorized PCM intake for one MDT microphone connection."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Header, Request, Response, UploadFile
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import AppError
from app.main import AuthenticatedContext, error_responses, limiter, require_api_csrf, require_full_context
from app.routes.mdt_access_api import _require_guest_csrf
from app.routes.mdt_capture_api import _guest_authorization
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH, _no_store
from app.services.mdt_capture import MDT_MAX_PART_SAMPLES, MDT_MAX_SAMPLE_OFFSET, MDT_MAX_SEQUENCE_NO, MDT_PCM_SAMPLE_RATE
from app.services.mdt_capture_anchors import acknowledge_mdt_clock_challenge, issue_mdt_clock_challenge
from app.services.mdt_ingestion import accept_mdt_audio_chunk
from app.services.mdt_capture_windows import complete_capture_window
from app.services.mdt_source_connections import open_mdt_source_connection
from app.services.telehealth_audio import MAX_SPANS_PER_PART, TelehealthSourceSpan


class CaptureEpochRequest(BaseModel):
    capture_epoch: int = Field(ge=1, le=MAX_CONTROLLER_EPOCH, strict=True)

    model_config = {"extra": "forbid"}


class SourceTransportRequest(CaptureEpochRequest):
    source_generation_id: UUID


class ClockAcknowledgementRequest(SourceTransportRequest):
    frame: int = Field(ge=0, le=MDT_MAX_SAMPLE_OFFSET, strict=True)


class SourceConnection(BaseModel):
    source_id: UUID
    meeting_id: UUID
    generation_id: UUID
    capture_epoch: int
    first_timeline_frame: int
    next_sequence_no: int
    next_sample_offset: int


class CaptureCompletionRequest(SourceTransportRequest):
    last_receipt_id: UUID
    sequence_no: int = Field(ge=0, le=MDT_MAX_SEQUENCE_NO, strict=True)
    source_sample_end: int = Field(ge=1, le=MDT_MAX_SAMPLE_OFFSET, strict=True)
    final_frame: int = Field(ge=1, le=MDT_MAX_SAMPLE_OFFSET, strict=True)

    model_config = {"extra": "forbid"}


class CaptureCompletionResponse(BaseModel):
    source_generation_id: UUID
    finalization_outcome: Literal["confirmed"]
    duplicate: bool


class ClockChallengeResponse(BaseModel):
    challenge_id: UUID


class AudioSpan(BaseModel):
    file_start_sample: int = Field(ge=0, le=MDT_MAX_PART_SAMPLES, strict=True)
    file_end_sample: int = Field(ge=1, le=MDT_MAX_PART_SAMPLES, strict=True)
    timeline_start_frame: int = Field(ge=0, le=MDT_MAX_SAMPLE_OFFSET, strict=True)
    timeline_end_frame: int = Field(ge=1, le=MDT_MAX_SAMPLE_OFFSET, strict=True)

    model_config = {"extra": "forbid"}


class AudioPartMetadata(SourceTransportRequest):
    sequence_no: int = Field(ge=0, le=MDT_MAX_SEQUENCE_NO, strict=True)
    first_sample_offset: int = Field(ge=0, le=MDT_MAX_SAMPLE_OFFSET, strict=True)
    spans: list[AudioSpan] = Field(min_length=1, max_length=MAX_SPANS_PER_PART)


class AudioReceipt(BaseModel):
    receipt_id: UUID
    capture_epoch: int
    sequence_no: int
    next_sample_offset: int
    duplicate: bool


ControllerEpoch = Annotated[int, Header(alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH)]
BoundedMetadata = Annotated[str, Form(min_length=1, max_length=32_768)]
PCMFile = Annotated[UploadFile, File()]

router = APIRouter(prefix="/api/v1/mdt", dependencies=[Depends(require_api_csrf)])
HOST_SOURCE = "/meetings/{transcript_id}/{meeting_id}/sources/{source_id}"
GUEST_SOURCE = "/access" + HOST_SOURCE


def _accept_part(db: Session, *, pcm: UploadFile, metadata: str, **scope) -> AudioReceipt:
    try:
        payload = AudioPartMetadata.model_validate_json(metadata)
    except ValidationError as exc:
        raise AppError(422, "mdt_capture_timing_invalid", "Audio part metadata is invalid") from exc
    if pcm.content_type != "application/octet-stream":
        raise AppError(415, "mdt_capture_audio_invalid", "Capture audio must be canonical PCM16")
    try:
        audio = pcm.file.read(MDT_MAX_PART_SAMPLES * 2 + 1)
    finally:
        pcm.file.close()
    if len(audio) > MDT_MAX_PART_SAMPLES * 2:
        raise AppError(413, "mdt_capture_part_too_large", "Capture audio part exceeds 30 seconds")
    spans = tuple(TelehealthSourceSpan(**span.model_dump()) for span in payload.spans)
    receipt, _job, duplicate = accept_mdt_audio_chunk(
        db, **scope, capture_epoch=payload.capture_epoch, source_generation_id=payload.source_generation_id,
        sequence_no=payload.sequence_no, first_sample_offset=payload.first_sample_offset,
        pcm16_bytes=audio, timeline_sample_rate=MDT_PCM_SAMPLE_RATE, spans=spans, require_verified_timing=True,
    )
    return AudioReceipt(receipt_id=receipt.id, capture_epoch=receipt.capture_epoch, sequence_no=receipt.sequence_no,
                        next_sample_offset=receipt.first_sample_offset + receipt.sample_count, duplicate=duplicate)


@router.post(HOST_SOURCE + "/connection", response_model=SourceConnection, responses=error_responses)
@limiter.limit("120/minute")
def host_open_source_connection(transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: CaptureEpochRequest,
                                request: Request, response: Response, controller_epoch: ControllerEpoch,
                                context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    _no_store(response)
    opened = open_mdt_source_connection(db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=payload.capture_epoch, actor_user_id=context.user.id, controller_epoch=controller_epoch)
    db.commit()
    return SourceConnection(**opened)


@router.post(GUEST_SOURCE + "/connection", response_model=SourceConnection, responses=error_responses)
@limiter.limit("120/minute")
def guest_open_source_connection(transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: CaptureEpochRequest,
                                 request: Request, response: Response,
                                 _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db)):
    _no_store(response)
    guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
    opened = open_mdt_source_connection(db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
                                        capture_epoch=payload.capture_epoch, guest=guest)
    db.commit()
    return SourceConnection(**opened)


@router.post(HOST_SOURCE + "/completion", response_model=CaptureCompletionResponse, responses=error_responses)
@limiter.limit("120/minute")
def host_complete_source(transcript_id: UUID, meeting_id: UUID, source_id: UUID,
                         payload: CaptureCompletionRequest, request: Request, response: Response,
                         controller_epoch: ControllerEpoch,
                         context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    _no_store(response)
    result = complete_capture_window(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=payload.capture_epoch, generation_id=payload.source_generation_id,
        last_receipt_id=payload.last_receipt_id, sequence_no=payload.sequence_no,
        source_sample_end=payload.source_sample_end, final_frame=payload.final_frame,
        actor_user_id=context.user.id, controller_epoch=controller_epoch,
    )
    db.commit()
    return CaptureCompletionResponse(**result)


@router.post(GUEST_SOURCE + "/completion", response_model=CaptureCompletionResponse, responses=error_responses)
@limiter.limit("120/minute")
def guest_complete_source(transcript_id: UUID, meeting_id: UUID, source_id: UUID,
                          payload: CaptureCompletionRequest, request: Request, response: Response,
                          _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db)):
    _no_store(response)
    guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
    result = complete_capture_window(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=payload.capture_epoch, generation_id=payload.source_generation_id,
        last_receipt_id=payload.last_receipt_id, sequence_no=payload.sequence_no,
        source_sample_end=payload.source_sample_end, final_frame=payload.final_frame,
        guest=guest,
    )
    db.commit()
    return CaptureCompletionResponse(**result)


@router.post(HOST_SOURCE + "/clock", response_model=ClockChallengeResponse, responses=error_responses)
@limiter.limit("240/minute")
def host_clock_challenge(transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: SourceTransportRequest,
                         request: Request, response: Response, controller_epoch: ControllerEpoch,
                         context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    _no_store(response)
    challenge_id = issue_mdt_clock_challenge(db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=payload.capture_epoch, source_generation_id=payload.source_generation_id,
        actor_user_id=context.user.id, controller_epoch=controller_epoch)
    db.commit()
    return ClockChallengeResponse(challenge_id=challenge_id)


@router.post(GUEST_SOURCE + "/clock", response_model=ClockChallengeResponse, responses=error_responses)
@limiter.limit("240/minute")
def guest_clock_challenge(transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: SourceTransportRequest,
                          request: Request, response: Response,
                          _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db)):
    _no_store(response)
    guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
    challenge_id = issue_mdt_clock_challenge(db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=payload.capture_epoch, source_generation_id=payload.source_generation_id, guest=guest)
    db.commit()
    return ClockChallengeResponse(challenge_id=challenge_id)


@router.post(HOST_SOURCE + "/clock/{challenge_id}/ack", status_code=204, responses=error_responses)
@limiter.limit("240/minute")
def host_acknowledge_clock(transcript_id: UUID, meeting_id: UUID, source_id: UUID, challenge_id: UUID,
                           payload: ClockAcknowledgementRequest, request: Request, response: Response, controller_epoch: ControllerEpoch,
                           context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    _no_store(response)
    acknowledge_mdt_clock_challenge(db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=payload.capture_epoch, source_generation_id=payload.source_generation_id, challenge_id=challenge_id,
        frame=payload.frame, actor_user_id=context.user.id, controller_epoch=controller_epoch)
    db.commit()


@router.post(GUEST_SOURCE + "/clock/{challenge_id}/ack", status_code=204, responses=error_responses)
@limiter.limit("240/minute")
def guest_acknowledge_clock(transcript_id: UUID, meeting_id: UUID, source_id: UUID, challenge_id: UUID,
                            payload: ClockAcknowledgementRequest, request: Request, response: Response,
                            _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db)):
    _no_store(response)
    guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
    acknowledge_mdt_clock_challenge(db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=payload.capture_epoch, source_generation_id=payload.source_generation_id, challenge_id=challenge_id,
        frame=payload.frame, guest=guest)
    db.commit()


@router.post(HOST_SOURCE + "/audio-parts", response_model=AudioReceipt, status_code=202, responses=error_responses)
@limiter.limit("480/minute")
def host_audio_part(transcript_id: UUID, meeting_id: UUID, source_id: UUID, request: Request, response: Response,
                    controller_epoch: ControllerEpoch, metadata: BoundedMetadata, pcm: PCMFile,
                    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    _no_store(response)
    return _accept_part(db, pcm=pcm, metadata=metadata, transcript_id=transcript_id, meeting_id=meeting_id,
                        source_id=source_id, actor_user_id=context.user.id, controller_epoch=controller_epoch)


@router.post(GUEST_SOURCE + "/audio-parts", response_model=AudioReceipt, status_code=202, responses=error_responses)
@limiter.limit("480/minute")
def guest_audio_part(transcript_id: UUID, meeting_id: UUID, source_id: UUID, request: Request, response: Response,
                     metadata: BoundedMetadata, pcm: PCMFile,
                     _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db)):
    _no_store(response)
    guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
    return _accept_part(db, pcm=pcm, metadata=metadata, transcript_id=transcript_id, meeting_id=meeting_id,
                        source_id=source_id, guest=guest)

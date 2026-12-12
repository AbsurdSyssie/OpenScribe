"""Owner-only MDT recording coverage projections."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import AuthenticatedContext, error_responses, limiter, require_api_csrf, require_full_context
from app.services.mdt_recording_coverage import host_recording_coverage

router = APIRouter(prefix="/api/v1/mdt", dependencies=[Depends(require_api_csrf)])


class CoverageWarning(BaseModel):
    evidence_id: UUID
    source_id: UUID
    source_label: str = Field(max_length=255)
    kind: Literal["recording_gap", "source_unavailable", "capture_unconfirmed", "unconfirmed_tail", "coverage_unknown"]
    interval_start: datetime | None
    interval_end: datetime | None
    confidence: Literal["certain", "unknown"]


class ProcessingSource(BaseModel):
    source_id: UUID
    source_label: str = Field(max_length=255)
    pending_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)


class RecordingCoverage(BaseModel):
    status_unknown: bool
    warnings: list[CoverageWarning] = Field(max_length=64)
    warnings_truncated: bool
    unknown_reasons: list[str] = Field(max_length=8)
    processing: list[ProcessingSource] = Field(max_length=64)
    processing_truncated: bool


@router.get("/meetings/{transcript_id}/{meeting_id}/recording-coverage",
            response_model=RecordingCoverage, responses=error_responses)
@limiter.limit("60/minute")
def get_recording_coverage(
    transcript_id: UUID, meeting_id: UUID, response: Response,
    request: Request, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    result = host_recording_coverage(
        db, owner=context.user, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    db.commit()
    return RecordingCoverage(**result)

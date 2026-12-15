"""Authenticated browser shell for the MDT host workspace."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import _page_context_or_redirect
from app.services.scribe_terms import required_scribe_terms_version
from app.web.workspace import WORKSPACE_MDT, render_workspace


router = APIRouter(include_in_schema=False)


def _host_page(request: Request, db: Session, *, transcript_id: UUID | None = None, meeting_id: UUID | None = None):
    context, response = _page_context_or_redirect(request, db, require_full=True)
    if response is not None:
        return response
    if context.user.is_system_admin:
        return RedirectResponse(url="/admin", status_code=status.HTTP_303_SEE_OTHER)
    if required_scribe_terms_version(db, user=context.user, session=context.session) is not None:
        return RedirectResponse(url="/workspace", status_code=status.HTTP_303_SEE_OTHER)
    page = render_workspace(
        request,
        db,
        current_user=context.user,
        active_section=WORKSPACE_MDT,
        section_context={
            "transcript_id": str(transcript_id) if transcript_id else "",
            "meeting_id": str(meeting_id) if meeting_id else "",
        },
    )
    page.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache", "Expires": "0"})
    return page


@router.get("/mdt", response_class=HTMLResponse)
def mdt_host_page(request: Request, db: Session = Depends(get_db)):
    return _host_page(request, db)


@router.get("/mdt/{transcript_id}/{meeting_id}", response_class=HTMLResponse)
def mdt_host_meeting_page(request: Request, transcript_id: UUID, meeting_id: UUID, db: Session = Depends(get_db)):
    return _host_page(request, db, transcript_id=transcript_id, meeting_id=meeting_id)

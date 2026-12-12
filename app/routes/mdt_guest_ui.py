"""Public browser shell for invited MDT guests."""
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.web.templates import templates


router = APIRouter(include_in_schema=False)


def _guest_page(request: Request, *, transcript_id: UUID | None = None, meeting_id: UUID | None = None):
    response = templates.TemplateResponse(
        request,
        "mdt_join.html",
        {
            "request": request,
            "transcript_id": str(transcript_id) if transcript_id else "",
            "meeting_id": str(meeting_id) if meeting_id else "",
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache", "Expires": "0"},
    )
    return response


@router.get("/mdt/join", response_class=HTMLResponse)
def mdt_guest_join_page(request: Request):
    return _guest_page(request)


@router.get("/mdt/room/{transcript_id}/{meeting_id}", response_class=HTMLResponse)
def mdt_guest_room_page(request: Request, transcript_id: UUID, meeting_id: UUID):
    return _guest_page(request, transcript_id=transcript_id, meeting_id=meeting_id)

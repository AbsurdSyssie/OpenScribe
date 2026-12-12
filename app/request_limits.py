"""Count request bytes before Starlette can spool multipart data to disk."""
from __future__ import annotations

import re

from starlette.formparsers import MultiPartException
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette._utils import get_route_path

from app.errors import error_response
from app.schemas.transcripts import MAX_TRANSCRIPT_TURN_CHARS

from app.services.audio import LIVE_CHUNK_MAX_UPLOAD_BYTES, WHOLE_FILE_MAX_UPLOAD_BYTES
from app.services.quick_action_io import QUICK_ACTION_BUNDLE_MAX_BYTES
from app.services.smart_phrase_io import SMART_PHRASE_BUNDLE_MAX_BYTES
from app.services.templates import TEMPLATE_BUNDLE_MAX_BYTES

# Reserve room for boundaries, filenames, and the supported metadata fields.
MULTIPART_OVERHEAD_BYTES = 1024 * 1024
DEFAULT_MULTIPART_MAX_BYTES = 2 * 1024 * 1024
# JSON can encode a single non-BMP character as two six-byte escapes.
TRANSCRIPT_DRAFT_MAX_BYTES = 12 * MAX_TRANSCRIPT_TURN_CHARS + 1024
# MDT JSON bounds include both the maximum content fields and JSON escaping:
# one non-BMP code point can expand to a 12-byte UTF-16 surrogate pair.
MDT_JSON_BODY_MAX_BYTES = 12 * (255 + 128) + 1024
MDT_SOURCE_JSON_BODY_MAX_BYTES = 65 * (12 * 120 + 128) + 1024
MDT_DRAFT_EDIT_MAX_CHARS = 2_000_000
MDT_DRAFT_EDIT_BODY_MAX_BYTES = 12 * MDT_DRAFT_EDIT_MAX_CHARS + 100 * (12 * 64 + 32) + 1024
# Keep canonical 30-second mono PCM and bounded metadata within the in-memory multipart threshold.
MDT_AUDIO_BODY_MAX_BYTES = 30 * 16_000 * 2 + 32_768 + 4096


def request_body_limit(path: str, method: str | None = None) -> int | None:
    path = path.rstrip("/")
    if method == "PATCH" and re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/[^/]+/patients/[^/]+/drafts/[^/]+/edit", path):
        return MDT_DRAFT_EDIT_BODY_MAX_BYTES
    if method == "PATCH" and re.fullmatch(
        r"/api/v1/mdt/meetings/[^/]+/[^/]+/(?:generation-preferences|patients/[^/]+/generation-preference)", path,
    ):
        return 1024
    if method == "POST" and re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/[^/]+/(?:patients/[^/]+/generate|generate-all)", path):
        return 1024
    if method == "POST" and re.fullmatch(r"/api/v1/mdt/(?:access/)?meetings/[^/]+/[^/]+/sources", path):
        return MDT_SOURCE_JSON_BODY_MAX_BYTES
    if method == "POST" and re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/[^/]+/capture", path):
        return 1024
    if method == "PATCH" and re.fullmatch(r"/api/v1/mdt/(?:access/)?meetings/[^/]+/[^/]+/sources/[^/]+/mute", path):
        return 1024
    if method == "POST" and re.fullmatch(
        r"/api/v1/mdt/(?:access/)?meetings/[^/]+/[^/]+/sources/[^/]+/(?:connection|clock(?:/[^/]+/ack)?|audio-parts)", path,
    ):
        return MDT_AUDIO_BODY_MAX_BYTES if path.endswith("/audio-parts") else 1024
    if path == "/api/v1/mdt/meetings":
        if method is None or method.upper() == "POST":
            return MDT_JSON_BODY_MAX_BYTES
    if method == "POST" and (
        re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/invitations", path)
        or re.fullmatch(r"/api/v1/mdt/access/meetings/[^/]+/[^/]+/join", path)
    ):
        return MDT_JSON_BODY_MAX_BYTES
    if re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/patients(?:/[^/]+)?", path):
        if method is None or method.upper() in {"POST", "PATCH"}:
            return MDT_JSON_BODY_MAX_BYTES
    if method == "PATCH" and re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/[^/]+/selection", path):
        return 1024
    if method == "PATCH" and re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/[^/]+/transcript-results/[^/]+/assignment", path):
        return 1024
    if method == "PATCH" and re.fullmatch(r"/api/v1/mdt/meetings/[^/]+/participants/[^/]+", path):
        return MDT_JSON_BODY_MAX_BYTES
    bundles = {
        "templates": TEMPLATE_BUNDLE_MAX_BYTES,
        "quick-actions": QUICK_ACTION_BUNDLE_MAX_BYTES,
        "smart-phrases": SMART_PHRASE_BUNDLE_MAX_BYTES,
    }
    for resource, limit in bundles.items():
        if path in {f"/api/v1/{resource}/import", f"/api/v1/{resource}/import/preflight"}:
            return limit + MULTIPART_OVERHEAD_BYTES
    if re.fullmatch(r"/api/v1/transcripts/[^/]+/draft", path):
        return TRANSCRIPT_DRAFT_MAX_BYTES
    if re.fullmatch(r"/api/v1/transcripts/[^/]+/redaction-preview", path):
        return 1024
    if path in {"/home/transcripts/upload", "/transcribe/upload", "/transcribe/dictation/upload"}:
        return WHOLE_FILE_MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES
    if re.fullmatch(r"/api/v1/transcripts/[^/]+/(?:audio-file|(?:post-consultation-dictation|quick-action-context)/(?:preview-audio-file|audio-file))", path):
        return WHOLE_FILE_MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES
    if re.fullmatch(r"/api/v1/transcripts/[^/]+/(?:audio-chunks|telehealth/captures/[^/]+/audio-parts|deepgram-stream/[^/]+/retry)", path):
        return LIVE_CHUNK_MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES
    return None


class RequestBodyTooLarge(MultiPartException):
    """A parser-recognized exception ensures partially spooled files close."""


class RequestSizeLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = request_body_limit(get_route_path(scope), scope.get("method"))
        if limit is None:
            is_multipart = any(
                name.lower() == b"content-type" and value.lower().split(b";", 1)[0].strip() == b"multipart/form-data"
                for name, value in scope.get("headers", [])
            )
            if not is_multipart:
                await self.app(scope, receive, send)
                return
            limit = DEFAULT_MULTIPART_MAX_BYTES
        response = error_response(413, "request_too_large", "Request body exceeds the permitted size")
        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    continue
                if declared > limit:
                    await response(scope, receive, send)
                    return
        total = 0
        exceeded = False
        replaced = False

        async def bounded_receive():
            nonlocal total, exceeded
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > limit:
                    exceeded = True
                    raise RequestBodyTooLarge("Request body exceeds the permitted size")
            return message

        async def bounded_send(message):
            nonlocal replaced
            # Request.form converts MultiPartException to HTTP 400. Preserve the
            # size response after the parser has closed all partial spool files.
            if exceeded:
                if message["type"] == "http.response.start" and not replaced:
                    replaced = True
                    await response(scope, receive, send)
                return
            await send(message)

        try:
            await self.app(scope, bounded_receive, bounded_send)
        except RequestBodyTooLarge:
            if not replaced:
                await response(scope, receive, send)

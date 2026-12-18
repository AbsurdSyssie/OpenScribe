from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from json import dumps
from typing import Any

from fastapi.routing import APIRoute

# APIRoute excludes WebSockets; both owner Deepgram stream endpoints are
# exercised separately for origin, session, Terms, ownership and CSRF.

from app.main import _is_scribe_clinical_api_path, app
from app.services.csrf import CSRF_COOKIE_NAME, session_csrf_token
from app.services.auth import SESSION_COOKIE_NAME


PLACEHOLDER_UUID = "11111111-1111-1111-1111-111111111111"
PLACEHOLDER_UUID_2 = "22222222-2222-2222-2222-222222222222"
MDT_HOST_SOURCE_PATH = f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/{PLACEHOLDER_UUID}"
MDT_GUEST_SOURCE_PATH = f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/{PLACEHOLDER_UUID}"
MDT_GENERATION_PATH = f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}"
MDT_GENERATION_PATIENT_PATH = MDT_GENERATION_PATH + f"/patients/{PLACEHOLDER_UUID}"
MDT_DRAFT_EDIT_PATH = MDT_GENERATION_PATIENT_PATH + f"/drafts/{PLACEHOLDER_UUID}/edit"
MDT_AUDIO_METADATA = dumps({
    "capture_epoch": 1, "source_generation_id": PLACEHOLDER_UUID, "sequence_no": 0,
    "first_sample_offset": 0, "spans": [{"file_start_sample": 0, "file_end_sample": 1,
                                         "timeline_start_frame": 0, "timeline_end_frame": 1}],
})


class AccessTier(str, Enum):
    public = "public"
    authenticated = "authenticated"
    full = "full"
    manager = "manager"
    system_admin = "system_admin"
    local_debug = "local_debug"
    mdt_guest = "mdt_guest"


@dataclass(frozen=True)
class AuditCase:
    method: str
    path: str
    access_tier: AccessTier
    json_body: dict[str, Any] | None = None
    query_params: dict[str, Any] | None = None
    form_data: dict[str, Any] | None = None
    files: dict[str, tuple[str, bytes, str]] | None = None
    anonymous_guest_expectation: AuditExpectation | None = None


@dataclass(frozen=True)
class AuditScenario:
    name: str
    session_cookie: str | None = None


@dataclass(frozen=True)
class AuditExpectation:
    status_code: int
    error_code: str


@dataclass(frozen=True)
class AuditObservation:
    scenario: str
    status_code: int
    error_code: str | None = None
    message: str | None = None
    ok: bool = True


@dataclass(frozen=True)
class AuditResult:
    case: AuditCase
    observations: list[AuditObservation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(observation.ok for observation in self.observations)


def _json(**values: Any) -> dict[str, Any]:
    return values


def _file(name: str = "sample.wav") -> dict[str, tuple[str, bytes, str]]:
    return {"audio": (name, b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav")}


ALL_AUDIT_CASES: tuple[AuditCase, ...] = (
    AuditCase("GET", MDT_GENERATION_PATH + "/recording-coverage", AccessTier.full),
    AuditCase("GET", MDT_GENERATION_PATH + "/generation-preferences", AccessTier.full),
    AuditCase("PATCH", MDT_GENERATION_PATH + "/generation-preferences", AccessTier.full,
              json_body=_json(template_id=None)),
    AuditCase("PATCH", MDT_GENERATION_PATH + "/generation-preferences/preparation/default", AccessTier.full,
              json_body=_json(template_id=None)),
    AuditCase("PATCH", MDT_GENERATION_PATIENT_PATH + "/generation-preference/preparation", AccessTier.full,
              json_body=_json(selection_mode="inherit", template_id=None)),
    AuditCase("PATCH", MDT_GENERATION_PATIENT_PATH + "/generation-preference", AccessTier.full,
              json_body=_json(selection_mode="inherit", template_id=None)),
    AuditCase("POST", MDT_GENERATION_PATIENT_PATH + "/generate", AccessTier.full, json_body={}),
    AuditCase("POST", MDT_GENERATION_PATIENT_PATH + "/generate-now", AccessTier.full, json_body=_json(expected_switch_revision=1)),
    AuditCase("POST", MDT_GENERATION_PATIENT_PATH + "/generate-incomplete", AccessTier.full, json_body=_json(expected_switch_revision=1, confirm_incomplete=True)),
    AuditCase("POST", MDT_GENERATION_PATH + "/transcription-jobs/" + PLACEHOLDER_UUID + "/retry", AccessTier.full),
    # Owner draft status includes a coarse failure category. Guest drafts use a separate route.
    AuditCase("GET", MDT_GENERATION_PATIENT_PATH + "/generations", AccessTier.full),
    AuditCase("POST", MDT_GENERATION_PATH + "/generate-all", AccessTier.full, json_body={}),
    AuditCase("GET", MDT_DRAFT_EDIT_PATH, AccessTier.full),
    AuditCase("PATCH", MDT_DRAFT_EDIT_PATH, AccessTier.full,
              json_body=_json(expected_updated_at="2026-01-01T00:00:00Z", edited_output_text="Synthetic draft")),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + "/connection", AccessTier.full, json_body=_json(capture_epoch=1)),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + "/connection", AccessTier.mdt_guest, json_body=_json(capture_epoch=1),
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + "/completion", AccessTier.full,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID,
                              last_receipt_id=PLACEHOLDER_UUID_2, sequence_no=0,
                              source_sample_end=1, final_frame=1)),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + "/completion", AccessTier.mdt_guest,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID,
                              last_receipt_id=PLACEHOLDER_UUID_2, sequence_no=0,
                              source_sample_end=1, final_frame=1),
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + "/clock", AccessTier.full,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID)),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + "/clock", AccessTier.mdt_guest,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID),
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + f"/clock/{PLACEHOLDER_UUID}/ack", AccessTier.full,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID, frame=0)),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + f"/clock/{PLACEHOLDER_UUID}/ack", AccessTier.mdt_guest,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID, frame=0),
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + "/audio-parts", AccessTier.full,
              form_data={"metadata": MDT_AUDIO_METADATA}, files={"pcm": ("test.pcm", b"\x00\x00", "application/octet-stream")}),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + "/audio-parts", AccessTier.mdt_guest,
              form_data={"metadata": MDT_AUDIO_METADATA}, files={"pcm": ("test.pcm", b"\x00\x00", "application/octet-stream")},
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + "/speech-activity/begin", AccessTier.full,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID)),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + "/speech-activity/publish", AccessTier.full,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID,
                              publisher_nonce=PLACEHOLDER_UUID, sequence=1, active=False)),
    AuditCase("POST", MDT_HOST_SOURCE_PATH + "/speech-activity/end", AccessTier.full,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID,
                              publisher_nonce=PLACEHOLDER_UUID)),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + "/speech-activity/begin", AccessTier.mdt_guest,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID),
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + "/speech-activity/publish", AccessTier.mdt_guest,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID,
                              publisher_nonce=PLACEHOLDER_UUID, sequence=1, active=False),
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("POST", MDT_GUEST_SOURCE_PATH + "/speech-activity/end", AccessTier.mdt_guest,
              json_body=_json(capture_epoch=1, source_generation_id=PLACEHOLDER_UUID,
                              publisher_nonce=PLACEHOLDER_UUID),
              anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("GET", MDT_GENERATION_PATH + "/speech-activity", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/speech-activity",
              AccessTier.mdt_guest,
              anonymous_guest_expectation=AuditExpectation(401, "mdt_guest_credential_invalid")),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/capture", AccessTier.full,
              json_body=_json(action="start")),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources", AccessTier.full,
              json_body=_json(source_label="Synthetic microphone")),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources", AccessTier.full),
    AuditCase(
        "POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/{PLACEHOLDER_UUID}/roster",
        AccessTier.full, json_body=_json(display_name="Synthetic attendee", waiting_entry_id=None),
    ),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/self/resume", AccessTier.full),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/{PLACEHOLDER_UUID}/mute",
              AccessTier.full, json_body=_json(host_muted=True)),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/{PLACEHOLDER_UUID}/diarization",
              AccessTier.full, json_body=_json(diarization_enabled=True)),
    AuditCase("POST", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources", AccessTier.mdt_guest,
              json_body=_json(source_label="Synthetic microphone"), anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("GET", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/self/resume",
              AccessTier.mdt_guest, anonymous_guest_expectation=AuditExpectation(401, "mdt_guest_credential_invalid")),
    AuditCase("PATCH", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/sources/self/mute",
              AccessTier.mdt_guest, json_body=_json(participant_muted=True), anonymous_guest_expectation=AuditExpectation(403, "forbidden")),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts/{PLACEHOLDER_UUID}/clipboard", AccessTier.full,
              query_params={"expected_content_revision": 1}),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts/{PLACEHOLDER_UUID}/reviewed", AccessTier.full,
              json_body=_json(expected_content_revision=1)),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts/{PLACEHOLDER_UUID}/copied", AccessTier.full,
              json_body=_json(expected_content_revision=1)),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/review-focus", AccessTier.full,
              json_body=_json(expected_revision=0, review_focus_patient_id=PLACEHOLDER_UUID)),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/review-summary", AccessTier.full),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts/{PLACEHOLDER_UUID}/closed-edit", AccessTier.full,
              json_body=_json(expected_updated_at="2026-01-01T00:00:00Z", edited_output_text="Updated")),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/closed-generate", AccessTier.full,
              json_body=_json()),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/transcript-results/{PLACEHOLDER_UUID}/closed-assignment", AccessTier.full,
              json_body=_json(expected_revision=0, start=0, end=1, status="needs_assignment", patient_id=None)),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/transcript-results/{PLACEHOLDER_UUID}/closed-speaker-attribution", AccessTier.full,
              json_body=_json(expected_attribution_revision=0, expected_assignment_revision=0, action="clear_speaker", speaker_id="speaker_1")),
    AuditCase("GET", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts",
              AccessTier.mdt_guest, anonymous_guest_expectation=AuditExpectation(401, "mdt_guest_credential_invalid")),
    AuditCase("GET", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/patients/{PLACEHOLDER_UUID}/drafts/{PLACEHOLDER_UUID}",
              AccessTier.mdt_guest, anonymous_guest_expectation=AuditExpectation(401, "mdt_guest_credential_invalid")),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/host-control", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/open", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/finish", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/resume-discussion", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/restore-guests", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/host-control/heartbeat", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/close", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/selection", AccessTier.full),
    AuditCase(
        "PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/selection", AccessTier.full,
        json_body=_json(selected_patient_id=None, expected_revision=0),
    ),
    AuditCase(
        "POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/selection/undo", AccessTier.full,
        json_body=_json(expected_revision=1),
    ),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/transcript-results", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/transcript-results/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase(
        "POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/contribution-deletions",
        AccessTier.full, json_body=_json(request_id=PLACEHOLDER_UUID, selections=[{
            "result_id": PLACEHOLDER_UUID, "expected_revision": 0, "ranges": [{"start": 0, "end": 1}],
        }]),
    ),
    AuditCase(
        "PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/transcript-results/{PLACEHOLDER_UUID}/assignment",
        AccessTier.full, json_body=_json(expected_revision=0, start=0, end=1, status="not_patient_related"),
    ),
    AuditCase(
        "PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/transcript-results/{PLACEHOLDER_UUID}/speaker-attribution",
        AccessTier.full, json_body=_json(expected_attribution_revision=0, expected_assignment_revision=0,
                                         action="clear_speaker", speaker_id="speaker-0"),
    ),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/invitations", AccessTier.full, json_body=_json()),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/invitations/active", AccessTier.full),
    AuditCase("GET", "/api/v1/mdt/role-library", AccessTier.manager),
    AuditCase("PUT", "/api/v1/mdt/role-library", AccessTier.manager,
              json_body=_json(labels=["GP", "Nurse"], expected_revision=0)),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/roles", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/roles", AccessTier.full,
              json_body=_json(label="Synthetic role")),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/roles/{PLACEHOLDER_UUID_2}", AccessTier.full,
              json_body=_json(enabled=False)),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/role-settings", AccessTier.full,
              json_body=_json(attribution_style="role_name")),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/local-attendees", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/local-attendees", AccessTier.full,
              json_body=_json(role_id=PLACEHOLDER_UUID, name="Synthetic attendee")),
    AuditCase("DELETE", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/invitations/{PLACEHOLDER_UUID_2}", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/waiting", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/waiting/{PLACEHOLDER_UUID_2}/approve", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/participants", AccessTier.full),
    AuditCase(
        "PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/participants/{PLACEHOLDER_UUID_2}", AccessTier.full,
        json_body=_json(display_name="Synthetic participant"),
    ),
    AuditCase("DELETE", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/participants/{PLACEHOLDER_UUID_2}", AccessTier.full),
    AuditCase("GET", "/api/v1/mdt/access/bootstrap", AccessTier.public),
    AuditCase(
        "POST", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/prejoin",
        AccessTier.mdt_guest, json_body=_json(pin="123456"),
        anonymous_guest_expectation=AuditExpectation(403, "forbidden"),
    ),
    AuditCase(
        "POST", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/join", AccessTier.mdt_guest,
        json_body=_json(display_name="Synthetic guest", role_id="00000000-0000-4000-8000-000000000001", pin="123456"),
        anonymous_guest_expectation=AuditExpectation(403, "forbidden"),
    ),
    AuditCase(
        "GET", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/waiting", AccessTier.mdt_guest,
        anonymous_guest_expectation=AuditExpectation(401, "mdt_waiting_credential_invalid"),
    ),
    AuditCase(
        "POST", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/redeem", AccessTier.mdt_guest,
        anonymous_guest_expectation=AuditExpectation(403, "forbidden"),
    ),
    AuditCase(
        "GET", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}", AccessTier.mdt_guest,
        anonymous_guest_expectation=AuditExpectation(401, "mdt_guest_credential_invalid"),
    ),
    AuditCase(
        "POST", f"/api/v1/mdt/access/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}/leave", AccessTier.mdt_guest,
        anonymous_guest_expectation=AuditExpectation(403, "forbidden"),
    ),
    AuditCase("POST", "/api/v1/mdt/meetings", AccessTier.full, json_body=_json(name="Synthetic MDT", meeting_date="2026-12-11")),
    AuditCase("GET", "/api/v1/mdt/meetings", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase("DELETE", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/{PLACEHOLDER_UUID_2}", AccessTier.full),
    AuditCase("GET", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/patients", AccessTier.full),
    AuditCase("POST", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/patients", AccessTier.full, json_body=_json()),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/patients/{PLACEHOLDER_UUID_2}", AccessTier.full, json_body=_json(patient_name="Synthetic Patient")),
    AuditCase("PUT", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/agenda", AccessTier.full, json_body=_json(patient_ids=[PLACEHOLDER_UUID], expected_revision=0)),
    AuditCase("PATCH", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/patients/{PLACEHOLDER_UUID_2}/deferred", AccessTier.full, json_body=_json(deferred=True, expected_revision=0)),
    AuditCase("DELETE", f"/api/v1/mdt/meetings/{PLACEHOLDER_UUID}/patients/{PLACEHOLDER_UUID_2}", AccessTier.full),
    AuditCase("POST", "/api/v1/capture-activity", AccessTier.full, json_body=_json(transcript_id=PLACEHOLDER_UUID, source="whole_file")),
    AuditCase("POST", f"/api/v1/capture-activity/{PLACEHOLDER_UUID}/renew", AccessTier.full),
    AuditCase("DELETE", f"/api/v1/capture-activity/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/generation-traces", AccessTier.full),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/generation-traces/{PLACEHOLDER_UUID_2}", AccessTier.full),
    AuditCase("DELETE", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/generation-traces", AccessTier.full),
    AuditCase("POST", "/api/v1/auth/login", AccessTier.public, json_body=_json(email="nobody@example.com", password="password-1")),
    AuditCase("POST", "/api/v1/auth/logout", AccessTier.public),
    AuditCase("POST", "/api/v1/auth/password-reset/request", AccessTier.public, json_body=_json(email="nobody@example.com")),
    AuditCase("POST", "/api/v1/auth/password-reset/confirm", AccessTier.public, json_body=_json(token="invalid-token-value", new_password="password-2")),
    AuditCase("POST", "/api/v1/auth/account-activation/confirm", AccessTier.public, json_body=_json(token="invalid-token-value", new_password="password-2")),
    AuditCase("POST", "/api/v1/auth/mfa/totp", AccessTier.authenticated, json_body=_json(code="123456", remember_device=False)),
    AuditCase("GET", "/api/v1/auth/me", AccessTier.authenticated),
    AuditCase("GET", "/api/v1/auth/trusted-device", AccessTier.authenticated),
    AuditCase(
        "POST",
        "/api/v1/account-requests",
        AccessTier.public,
        json_body=_json(
            requested_name="Security Audit Request",
            requested_email="audit.request@example.com",
            requested_team_name="Security Team",
            request_details="Route audit probe",
        ),
    ),
    AuditCase("GET", "/api/v1/account-requests", AccessTier.manager),
    AuditCase(
        "POST",
        f"/api/v1/account-requests/{PLACEHOLDER_UUID}/approve",
        AccessTier.manager,
        json_body=_json(team_role="user", temporary_password="password-1", review_notes="approved"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/account-requests/{PLACEHOLDER_UUID}/reject",
        AccessTier.manager,
        json_body=_json(review_notes="rejected"),
    ),
    AuditCase("POST", "/api/v1/onboarding/password", AccessTier.authenticated, json_body=_json(new_password="password-2")),
    AuditCase("POST", "/api/v1/onboarding/totp/start", AccessTier.authenticated),
    AuditCase("POST", "/api/v1/onboarding/totp/verify", AccessTier.authenticated, json_body=_json(code="123456")),
    AuditCase("POST", "/api/v1/onboarding/recovery-codes", AccessTier.authenticated),
    AuditCase("POST", "/api/v1/onboarding/skip-recovery-codes", AccessTier.authenticated),
    AuditCase("POST", "/api/v1/teams", AccessTier.system_admin, json_body=_json(name="Security Team", status="active", default_retention_days=30)),
    AuditCase("GET", "/api/v1/teams", AccessTier.system_admin),
    AuditCase(
        "POST",
        "/api/v1/users",
        AccessTier.manager,
        json_body=_json(
            email="new.user@example.com",
            temporary_password="password-1",
            team_id=PLACEHOLDER_UUID,
            team_role="user",
            is_system_admin=False,
            status="active",
            mfa_required=True,
        ),
    ),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/send-activation", AccessTier.manager),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/recover-password", AccessTier.manager),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/send-password-reset", AccessTier.manager, json_body=_json(reason="route audit")),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/reset-mfa", AccessTier.manager),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/recover-account", AccessTier.manager),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/send-account-recovery", AccessTier.manager, json_body=_json(reason="route audit")),
    AuditCase(
        "POST",
        f"/api/v1/users/{PLACEHOLDER_UUID}/break-glass-password-reset",
        AccessTier.manager,
        json_body=_json(mfa_code="123456", reason="route audit", confirm_email_unavailable=True),
    ),
    AuditCase(
        "POST",
        f"/api/v1/users/{PLACEHOLDER_UUID}/break-glass-account-recovery",
        AccessTier.manager,
        json_body=_json(mfa_code="123456", reason="route audit", confirm_email_unavailable=True),
    ),
    AuditCase("GET", "/api/v1/users", AccessTier.manager),
    AuditCase("GET", "/api/v1/stt-configs", AccessTier.system_admin),
    AuditCase("GET", f"/api/v1/stt-configs/{PLACEHOLDER_UUID}", AccessTier.system_admin),
    AuditCase(
        "POST",
        "/api/v1/stt-configs/inspect",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, adapter_kind="openai_compatible_rest", base_url="http://127.0.0.1:9000/v1"),
    ),
    AuditCase("POST", f"/api/v1/stt-configs/{PLACEHOLDER_UUID}/inspect", AccessTier.system_admin),
    AuditCase(
        "POST",
        "/api/v1/stt-configs/drafts",
        AccessTier.system_admin,
        json_body=_json(
            team_id=PLACEHOLDER_UUID,
            provider_preset="custom_openai_compatible",
            label="Audit STT Draft",
            base_url="http://127.0.0.1:9000/v1",
        ),
    ),
    AuditCase(
        "POST",
        f"/api/v1/stt-configs/{PLACEHOLDER_UUID}/finalize",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, label="Audit STT", model_name="test-stt-model", is_active=True),
    ),
    AuditCase(
        "POST",
        f"/api/v1/stt-configs/{PLACEHOLDER_UUID}/replace-credential",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, bearer_token="secret"),
    ),
    AuditCase(
        "POST",
        "/api/v1/stt-configs",
        AccessTier.system_admin,
        json_body=_json(
            team_id=PLACEHOLDER_UUID,
            label="Audit STT",
            adapter_kind="openai_compatible_rest",
            base_url="http://127.0.0.1:9000",
            bearer_token="secret",
            model_name="whisper-1",
            is_active=True,
        ),
    ),
    AuditCase("DELETE", f"/api/v1/stt-configs/{PLACEHOLDER_UUID}", AccessTier.system_admin),
    AuditCase("GET", "/api/v1/stt-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/stt-selection/options", AccessTier.manager),
    AuditCase("POST", "/api/v1/stt-selection", AccessTier.manager, json_body=_json(stt_config_id=PLACEHOLDER_UUID)),
    AuditCase("DELETE", "/api/v1/stt-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/llm-configs", AccessTier.system_admin),
    AuditCase("GET", f"/api/v1/llm-configs/{PLACEHOLDER_UUID}", AccessTier.system_admin),
    AuditCase("GET", f"/api/v1/llm-configs/{PLACEHOLDER_UUID}/model-policy", AccessTier.system_admin, query_params=_json(team_id=PLACEHOLDER_UUID)),
    AuditCase(
        "PUT",
        f"/api/v1/llm-configs/{PLACEHOLDER_UUID}/model-policy",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, enabled_models_json=[], default_model_name=None),
    ),
    AuditCase(
        "POST",
        "/api/v1/llm-configs/inspect",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, adapter_kind="ollama_chat", base_url="http://127.0.0.1:11434"),
    ),
    AuditCase("POST", f"/api/v1/llm-configs/{PLACEHOLDER_UUID}/inspect", AccessTier.system_admin),
    AuditCase(
        "POST",
        "/api/v1/llm-configs/drafts",
        AccessTier.system_admin,
        json_body=_json(
            team_id=PLACEHOLDER_UUID,
            provider_preset="openai",
            label="Audit LLM Draft",
            base_url="https://api.openai.com/v1",
            bearer_token="secret",
        ),
    ),
    AuditCase(
        "POST",
        f"/api/v1/llm-configs/{PLACEHOLDER_UUID}/finalize",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, config_id=PLACEHOLDER_UUID, label="Audit LLM", model_name="gpt-4o-mini", is_active=True),
    ),
    AuditCase(
        "POST",
        f"/api/v1/llm-configs/{PLACEHOLDER_UUID}/replace-credential",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, config_id=PLACEHOLDER_UUID, bearer_token="secret"),
    ),
    AuditCase(
        "POST",
        "/api/v1/llm-configs",
        AccessTier.system_admin,
        json_body=_json(
            team_id=PLACEHOLDER_UUID,
            label="Audit LLM",
            adapter_kind="ollama_chat",
            base_url="http://127.0.0.1:11434",
            model_name="llama3.2",
            is_active=True,
        ),
    ),
    AuditCase("DELETE", f"/api/v1/llm-configs/{PLACEHOLDER_UUID}", AccessTier.system_admin),
    AuditCase("GET", "/api/v1/llm-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/llm-selection/options", AccessTier.manager),
    AuditCase(
        "POST",
        "/api/v1/llm-selection",
        AccessTier.manager,
        json_body=_json(llm_config_id=PLACEHOLDER_UUID, allowed_models_json=["llama3.2"], model_name_override="llama3.2"),
    ),
    AuditCase("DELETE", "/api/v1/llm-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/hallucination-check-selection", AccessTier.system_admin),
    AuditCase(
        "POST",
        "/api/v1/hallucination-check-selection",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, llm_config_id=PLACEHOLDER_UUID, model_name_override="llama3.2"),
    ),
    AuditCase("DELETE", "/api/v1/hallucination-check-selection", AccessTier.system_admin),
    AuditCase("GET", "/api/v1/llm-preference", AccessTier.full),
    AuditCase("POST", "/api/v1/llm-preference", AccessTier.full, json_body=_json(preferred_model_name="gpt-4o-mini")),
    AuditCase("DELETE", "/api/v1/llm-preference", AccessTier.full),
    AuditCase("GET", "/api/v1/deidentification-providers", AccessTier.system_admin),
    AuditCase(
        "POST",
        "/api/v1/deidentification-providers",
        AccessTier.system_admin,
        json_body=_json(
            label="Audit De-id",
            adapter_kind="generic_rest",
            base_url="http://127.0.0.1:9300",
            detect_path="/detect",
            auth_mode="none",
        ),
    ),
    AuditCase(
        "POST",
        "/api/v1/deidentification-providers/inspect",
        AccessTier.system_admin,
        json_body=_json(
            label="Audit De-id Inspect",
            adapter_kind="generic_rest",
            base_url="http://127.0.0.1:9300",
            detect_path="/detect",
            auth_mode="none",
        ),
    ),
    AuditCase("DELETE", f"/api/v1/deidentification-providers/{PLACEHOLDER_UUID}", AccessTier.system_admin),
    AuditCase("GET", "/api/v1/deidentification-provider-assignments", AccessTier.system_admin, query_params=_json(team_id=PLACEHOLDER_UUID)),
    AuditCase(
        "POST",
        "/api/v1/deidentification-provider-assignments",
        AccessTier.system_admin,
        json_body=_json(team_id=PLACEHOLDER_UUID, provider_id=PLACEHOLDER_UUID_2),
    ),
    AuditCase(
        "DELETE",
        "/api/v1/deidentification-provider-assignments",
        AccessTier.system_admin,
        query_params=_json(team_id=PLACEHOLDER_UUID, provider_id=PLACEHOLDER_UUID_2),
    ),
    AuditCase("GET", "/api/v1/deidentification-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/deidentification-selection/options", AccessTier.manager),
    AuditCase("POST", "/api/v1/deidentification-selection", AccessTier.manager, json_body=_json(provider_id=PLACEHOLDER_UUID)),
    AuditCase("DELETE", "/api/v1/deidentification-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/clinical-nlp-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/clinical-nlp-selection/options", AccessTier.manager),
    AuditCase("POST", "/api/v1/clinical-nlp-selection", AccessTier.manager, json_body=_json(provider_id=PLACEHOLDER_UUID)),
    AuditCase("DELETE", "/api/v1/clinical-nlp-selection", AccessTier.manager),
    AuditCase("GET", "/api/v1/app-preferences", AccessTier.full),
    AuditCase("POST", "/api/v1/app-preferences", AccessTier.full, json_body=_json(preferred_transcribe_tab="output")),
    AuditCase("DELETE", "/api/v1/app-preferences", AccessTier.full),
    AuditCase("GET", "/api/v1/templates/available", AccessTier.full),
    AuditCase("GET", "/api/v1/templates/team", AccessTier.manager),
    AuditCase(
        "POST",
        "/api/v1/templates/team",
        AccessTier.manager,
        json_body=_json(scope="team", name="Team Template", prompt_text="Write a team note", mode="freeform", is_active=True),
    ),
    AuditCase("DELETE", f"/api/v1/templates/team/{PLACEHOLDER_UUID}", AccessTier.manager),
    AuditCase("GET", "/api/v1/templates/personal", AccessTier.full),
    AuditCase(
        "POST",
        "/api/v1/templates/personal",
        AccessTier.full,
        json_body=_json(scope="user", name="Personal Template", prompt_text="Write a personal note", mode="freeform", is_active=True),
    ),
    AuditCase("DELETE", f"/api/v1/templates/personal/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase(
        "POST",
        "/api/v1/templates/export",
        AccessTier.full,
        json_body=_json(template_ids=[PLACEHOLDER_UUID]),
    ),
    AuditCase(
        "POST",
        "/api/v1/templates/import/preflight",
        AccessTier.full,
        form_data=_json(destination="personal"),
        files={"bundle": ("templates.json", b'{"format":"openscribe-template-bundle","format_version":1,"templates":[]}', "application/json")},
    ),
    AuditCase(
        "POST",
        "/api/v1/templates/import",
        AccessTier.full,
        form_data=_json(destination="personal", selected_indexes="[0]"),
        files={"bundle": ("templates.json", b'{"format":"openscribe-template-bundle","format_version":1,"templates":[]}', "application/json")},
    ),
    AuditCase("GET", "/api/v1/quick-actions/available", AccessTier.full),
    AuditCase("GET", "/api/v1/quick-actions/team", AccessTier.manager),
    AuditCase(
        "POST",
        "/api/v1/quick-actions/team",
        AccessTier.manager,
        json_body=_json(scope="team", name="Team Quick Action", prompt_text="Create a team follow-up", is_active=True),
    ),
    AuditCase("DELETE", f"/api/v1/quick-actions/team/{PLACEHOLDER_UUID}", AccessTier.manager),
    AuditCase("GET", "/api/v1/quick-actions/personal", AccessTier.full),
    AuditCase(
        "POST",
        "/api/v1/quick-actions/personal",
        AccessTier.full,
        json_body=_json(scope="user", name="Personal Quick Action", prompt_text="Create a personal follow-up", is_active=True),
    ),
    AuditCase("DELETE", f"/api/v1/quick-actions/personal/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase(
        "POST",
        "/api/v1/quick-actions/export",
        AccessTier.full,
        json_body=_json(quick_action_ids=[PLACEHOLDER_UUID]),
    ),
    AuditCase(
        "POST",
        "/api/v1/quick-actions/import/preflight",
        AccessTier.full,
        form_data=_json(destination="personal"),
        files={"bundle": ("quick-actions.json", b'{"format":"openscribe-quick-action-bundle","format_version":1,"quick_actions":[]}', "application/json")},
    ),
    AuditCase(
        "POST",
        "/api/v1/quick-actions/import",
        AccessTier.full,
        form_data=_json(destination="personal", selected_indexes="[0]"),
        files={"bundle": ("quick-actions.json", b'{"format":"openscribe-quick-action-bundle","format_version":1,"quick_actions":[]}', "application/json")},
    ),
    AuditCase("GET", "/api/v1/smart-phrases/available", AccessTier.full),
    AuditCase("GET", "/api/v1/smart-phrases/personal", AccessTier.full),
    AuditCase(
        "POST",
        "/api/v1/smart-phrases/personal",
        AccessTier.full,
        json_body=_json(trigger="AUDIT", expansion_text="Audit expansion"),
    ),
    AuditCase(
        "PATCH",
        f"/api/v1/smart-phrases/personal/{PLACEHOLDER_UUID}",
        AccessTier.full,
        json_body=_json(description="Audit update"),
    ),
    AuditCase("DELETE", f"/api/v1/smart-phrases/personal/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase("POST", f"/api/v1/smart-phrases/personal/{PLACEHOLDER_UUID}/used", AccessTier.full),
    AuditCase(
        "POST",
        "/api/v1/smart-phrases/export",
        AccessTier.full,
        json_body=_json(smart_phrase_ids=[PLACEHOLDER_UUID]),
    ),
    AuditCase(
        "POST",
        "/api/v1/smart-phrases/import/preflight",
        AccessTier.full,
        files={"bundle": ("smart-phrases.json", b'{"format":"openscribe-smart-phrase-bundle","format_version":1,"smart_phrases":[]}', "application/json")},
    ),
    AuditCase(
        "POST",
        "/api/v1/smart-phrases/import",
        AccessTier.full,
        form_data=_json(selected_indexes="[0]"),
        files={"bundle": ("smart-phrases.json", b'{"format":"openscribe-smart-phrase-bundle","format_version":1,"smart_phrases":[]}', "application/json")},
    ),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/suspend", AccessTier.manager),
    AuditCase("POST", f"/api/v1/users/{PLACEHOLDER_UUID}/reactivate", AccessTier.manager),
    AuditCase("DELETE", f"/api/v1/users/{PLACEHOLDER_UUID}", AccessTier.manager),
    AuditCase(
        "POST",
        "/api/v1/transcripts",
        AccessTier.full,
        json_body=_json(owner_user_id=PLACEHOLDER_UUID, team_id=PLACEHOLDER_UUID_2, title="Audit Transcript"),
    ),
    AuditCase("POST", "/api/v1/transcripts/start", AccessTier.full, json_body=_json(title="Audit Transcript", operation_id=PLACEHOLDER_UUID)),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/commit", AccessTier.full, json_body=_json(text_encrypted="ciphertext")),
    AuditCase("PATCH", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/draft", AccessTier.full, json_body=_json(text="Synthetic transcript", expected_revision=0, operation_id=PLACEHOLDER_UUID_2)),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/redaction-preview", AccessTier.full, json_body=_json(expected_revision=0)),
    AuditCase("PATCH", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/turns/{PLACEHOLDER_UUID_2}", AccessTier.full, json_body=_json(expected_version_id=PLACEHOLDER_UUID_2, text="synthetic turn")),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/turns", AccessTier.full, json_body=_json(expected_version_id=PLACEHOLDER_UUID_2, text="synthetic turn")),
    AuditCase("DELETE", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/turns/{PLACEHOLDER_UUID_2}", AccessTier.full, json_body=_json(expected_version_id=PLACEHOLDER_UUID_2)),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/finalize-live-capture", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/deepgram-stream/{PLACEHOLDER_UUID_2}/retry", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/deepgram-stream/{PLACEHOLDER_UUID_2}/discard", AccessTier.full),
    AuditCase("PATCH", f"/api/v1/transcripts/{PLACEHOLDER_UUID}", AccessTier.full, json_body=_json(multiple_problems=True)),
    AuditCase("DELETE", f"/api/v1/transcripts/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/manual-pii",
        AccessTier.full,
        json_body=_json(entity_type="PERSON", value="Audit Patient", occurrence_count=1),
    ),
    AuditCase("DELETE", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/manual-pii/{PLACEHOLDER_UUID_2}", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/detected-pii/{PLACEHOLDER_UUID_2}/dismiss", AccessTier.full),
    AuditCase("DELETE", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/detected-pii/{PLACEHOLDER_UUID_2}/dismiss", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/pii-entities/reveal", AccessTier.full),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/audio-chunks",
        AccessTier.full,
        form_data={"chunk_sequence_no": "1", "declared_duration_seconds": "1.0"},
        files=_file("chunk.wav"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/audio-file",
        AccessTier.full,
        files=_file("audio.wav"),
    ),
    # Telehealth diagnostics are owner-scoped, feature-gated, and metadata only.
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/diagnostics",
        AccessTier.full,
        json_body=_json(
            diagnostic_id="0123456789abcdef0123456789abcdef",
            events=[{"event": "picker_requested", "surface": "browser"}],
        ),
    ),
    # All Telehealth endpoints are full-owner-only and feature-gated by default.
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures",
        AccessTier.full, json_body=_json(timeline_sample_rate=48000),
    ),
    AuditCase(
        "GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/unresolved",
        AccessTier.full,
    ),
    AuditCase(
        "GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/partial-captures",
        AccessTier.full,
        query_params={"offset": "0", "limit": "20"},
    ),
    AuditCase(
        "GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}",
        AccessTier.full,
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}/use-available",
        AccessTier.full,
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}/audio-parts",
        AccessTier.full,
        form_data=_json(
            channel="clinician", sequence_no="0",
            spans_json='[{"file_start_sample":0,"file_end_sample":1600,"timeline_start_frame":0,"timeline_end_frame":4800}]',
        ),
        files=_file(),
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}/stop",
        AccessTier.full, json_body=_json(),
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}/seal",
        AccessTier.full, json_body=_json(expected_clinician_parts=0, expected_patient_parts=0),
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}/acknowledge-incomplete",
        AccessTier.full,
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}/discard",
        AccessTier.full,
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/telehealth/captures/{PLACEHOLDER_UUID_2}/transcribe",
        AccessTier.full,
    ),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/capture-settings", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/retry-audio-file", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/retry-audio", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/ingestion-jobs/{PLACEHOLDER_UUID_2}/retry-audio", AccessTier.full),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/post-consultation-dictation", AccessTier.full),
    AuditCase(
        "PATCH",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/post-consultation-dictation",
        AccessTier.full,
        json_body=_json(combined_text="Edited dictation"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/post-consultation-dictation/audio-file",
        AccessTier.full,
        files=_file("dictation.wav"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/post-consultation-dictation/preview-audio-file",
        AccessTier.full,
        files=_file("dictation.wav"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/quick-action-context/preview-audio-file",
        AccessTier.full,
        files=_file("context.wav"),
    ),
    # REST/SSE include owner-only durable split-intent metadata and consultation
    # saved-content presence for deletion confirmation; projection is read-only.
    AuditCase("GET", "/api/v1/transcribe/workspace", AccessTier.full),
    AuditCase(
        "GET",
        "/api/v1/transcribe/workspace",
        AccessTier.full,
        query_params=_json(compact_documents=True, selected_note_document_id=PLACEHOLDER_UUID),
    ),
    AuditCase("POST", "/api/v1/transcribe/example-consultation", AccessTier.full),
    AuditCase("POST", "/api/v1/transcribe/stt-health/recheck", AccessTier.full),
    AuditCase("GET", "/api/v1/transcribe/workspace/stream", AccessTier.full),
    AuditCase(
        "GET",
        "/api/v1/transcribe/workspace/stream",
        AccessTier.full,
        query_params=_json(compact_documents=True, selected_followup_document_id=PLACEHOLDER_UUID),
    ),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-analysis", AccessTier.full),
    # Create and explicit manual suggestion/retry use the same full-session owner gate.
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-intents",
        AccessTier.full,
        json_body=_json(
            client_idempotency_key=PLACEHOLDER_UUID,
            selected_template_id=PLACEHOLDER_UUID_2,
            manual_review_requested=True,
            retry_failed_analysis=True,
        ),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-intents/{PLACEHOLDER_UUID_2}/continue-as-one-note",
        AccessTier.full,
    ),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-problem-plan", AccessTier.full),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-problem-suggestions", AccessTier.full,
        json_body=_json(client_idempotency_key=PLACEHOLDER_UUID, expected_revision=0, selected_template_id=PLACEHOLDER_UUID_2, retry_failed_analysis=False),
    ),
    AuditCase(
        "POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-note-batches", AccessTier.full,
        json_body=_json(client_idempotency_key=PLACEHOLDER_UUID, expected_revision=1),
    ),
    AuditCase(
        "PUT",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-problem-plan",
        AccessTier.full,
        json_body=_json(
            expected_revision=0,
            operation_id=PLACEHOLDER_UUID,
            tiles=[{"uuid": PLACEHOLDER_UUID_2, "is_primary": True}],
            problems=[],
        ),
    ),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-draft", AccessTier.full),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-draft", AccessTier.full),
    AuditCase(
        "PUT",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-draft",
        AccessTier.full,
        json_body=_json(expected_updated_at="2026-01-01T00:00:00Z", topics=[]),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-draft/confirm",
        AccessTier.full,
        json_body=_json(intent_id=PLACEHOLDER_UUID_2, expected_updated_at="2026-01-01T00:00:00Z"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-batches/{PLACEHOLDER_UUID_2}/regenerate",
        AccessTier.full,
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-batches/{PLACEHOLDER_UUID_2}/keep-available-notes",
        AccessTier.full,
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/consultation-split-batches/{PLACEHOLDER_UUID_2}/retry-missing-notes",
        AccessTier.full,
    ),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/working-note", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/copy-redacted", AccessTier.full),
    AuditCase(
        "PATCH",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/working-note",
        AccessTier.full,
        json_body=_json(
            mode="freeform",
            freeform_text="Working note",
            expected_revision=0,
            operation_id=PLACEHOLDER_UUID,
        ),
    ),
    AuditCase(
        "DELETE",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/working-note",
        AccessTier.full,
        json_body=_json(expected_revision=0, operation_id=PLACEHOLDER_UUID),
    ),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/generated-documents", AccessTier.full),
    AuditCase("POST", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/template-suggestion", AccessTier.full),
    AuditCase("GET", f"/api/v1/transcripts/{PLACEHOLDER_UUID}/template-suggestion", AccessTier.full),
    AuditCase("GET", f"/api/v1/generated-documents/{PLACEHOLDER_UUID}/redaction-debug", AccessTier.local_debug),
    AuditCase(
        "PATCH",
        f"/api/v1/generated-documents/{PLACEHOLDER_UUID}",
        AccessTier.full,
        json_body=_json(expected_updated_at="2026-01-01T00:00:00Z", edited_output_text="Updated"),
    ),
    AuditCase("DELETE", f"/api/v1/generated-documents/{PLACEHOLDER_UUID}", AccessTier.full),
    AuditCase(
        "POST",
        f"/api/v1/generated-documents/{PLACEHOLDER_UUID}/regenerate",
        AccessTier.full,
        json_body=_json(follow_up_prompt_text="Write a brief follow-up"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/generate-output",
        AccessTier.full,
        json_body=_json(template_id=PLACEHOLDER_UUID_2),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/generate-followup",
        AccessTier.full,
        json_body=_json(prompt_text="Generate a follow-up"),
    ),
    AuditCase(
        "POST",
        f"/api/v1/transcripts/{PLACEHOLDER_UUID}/run-quick-action",
        AccessTier.full,
        json_body=_json(quick_action_id=PLACEHOLDER_UUID_2),
    ),
    AuditCase("GET", "/api/v1/transcripts", AccessTier.full, query_params={"limit": 1}),
)


NEGATIVE_EXPECTATIONS: dict[AccessTier, dict[str, AuditExpectation]] = {
    AccessTier.public: {},
    AccessTier.mdt_guest: {},
    AccessTier.authenticated: {
        "anonymous": AuditExpectation(401, "unauthorized"),
        "invalid_cookie": AuditExpectation(401, "unauthorized"),
    },
    AccessTier.full: {
        "anonymous": AuditExpectation(401, "unauthorized"),
        "invalid_cookie": AuditExpectation(401, "unauthorized"),
        "onboarding": AuditExpectation(403, "onboarding_incomplete"),
        "pending_mfa": AuditExpectation(403, "mfa_required"),
    },
    AccessTier.manager: {
        "anonymous": AuditExpectation(401, "unauthorized"),
        "invalid_cookie": AuditExpectation(401, "unauthorized"),
        "onboarding": AuditExpectation(403, "onboarding_incomplete"),
        "pending_mfa": AuditExpectation(403, "mfa_required"),
        "full_user": AuditExpectation(403, "forbidden"),
    },
    AccessTier.system_admin: {
        "anonymous": AuditExpectation(401, "unauthorized"),
        "invalid_cookie": AuditExpectation(401, "unauthorized"),
        "onboarding": AuditExpectation(403, "onboarding_incomplete"),
        "pending_mfa": AuditExpectation(403, "mfa_required"),
        "full_user": AuditExpectation(403, "forbidden"),
        "leader": AuditExpectation(403, "forbidden"),
    },
    AccessTier.local_debug: {
        "anonymous": AuditExpectation(401, "unauthorized"),
        "invalid_cookie": AuditExpectation(401, "unauthorized"),
        "onboarding": AuditExpectation(403, "onboarding_incomplete"),
        "pending_mfa": AuditExpectation(403, "mfa_required"),
        "full_user": AuditExpectation(403, "forbidden"),
        "leader": AuditExpectation(403, "forbidden"),
    },
}


def route_inventory() -> set[tuple[str, str]]:
    inventory: set[tuple[str, str]] = set()
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/v1"):
            continue
        for method in route.methods:
            if method in {"HEAD", "OPTIONS"}:
                continue
            inventory.add((method, route.path))
    return inventory


def manifest_inventory() -> set[tuple[str, str]]:
    normalized_paths: set[tuple[str, str]] = set()
    for case in ALL_AUDIT_CASES:
        path = case.path.replace(PLACEHOLDER_UUID, "{id}").replace(PLACEHOLDER_UUID_2, "{id}")
        normalized_paths.add((case.method, path))
    return normalized_paths


def missing_route_specs() -> set[tuple[str, str]]:
    normalized_actual = {
        (
            method,
            path.replace("{request_id}", "{id}")
            .replace("{config_id}", "{id}")
            .replace("{provider_id}", "{id}")
            .replace("{template_id}", "{id}")
            .replace("{quick_action_id}", "{id}")
            .replace("{smart_phrase_id}", "{id}")
            .replace("{user_id}", "{id}")
            .replace("{transcript_id}", "{id}")
            .replace("{patient_id}", "{id}")
            .replace("{meeting_id}", "{id}")
            .replace("{participant_id}", "{id}")
            .replace("{result_id}", "{id}")
            .replace("{source_id}", "{id}")
            .replace("{draft_id}", "{id}")
            .replace("{challenge_id}", "{id}")
            .replace("{invitation_id}", "{id}")
            .replace("{waiting_entry_id}", "{id}")
            .replace("{capture_session_id}", "{id}")
            .replace("{lease_id}", "{id}")
            .replace("{entity_id}", "{id}")
            .replace("{generated_document_id}", "{id}"),
        )
        for method, path in route_inventory()
    }
    return normalized_actual - manifest_inventory()


def audit_cases() -> tuple[AuditCase, ...]:
    return ALL_AUDIT_CASES


def send_case(client: Any, case: AuditCase, scenario: AuditScenario):
    headers: dict[str, str] = {}
    cookies: dict[str, str] = {}
    if scenario.session_cookie is not None:
        cookies[SESSION_COOKIE_NAME] = scenario.session_cookie
        if case.method in {"POST", "PUT", "PATCH", "DELETE"}:
            csrf_token = session_csrf_token(scenario.session_cookie)
            cookies[CSRF_COOKIE_NAME] = csrf_token
            headers["X-CSRF-Token"] = csrf_token
            headers["Origin"] = "http://testserver"
    if cookies:
        headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())

    kwargs: dict[str, Any] = {"params": case.query_params, "headers": headers}
    if case.json_body is not None:
        kwargs["json"] = case.json_body
    if case.form_data is not None:
        kwargs["data"] = case.form_data
    if case.files is not None:
        kwargs["files"] = case.files
    return client.request(case.method, case.path, **kwargs)


def extract_error(response: Any) -> tuple[str | None, str | None]:
    try:
        payload = response.json()
    except Exception:
        return None, None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None, None
    return error.get("code"), error.get("message")


def run_negative_audit(client: Any, scenarios: dict[str, AuditScenario]) -> list[AuditResult]:
    results: list[AuditResult] = []
    for case in audit_cases():
        observations: list[AuditObservation] = []
        expectations = dict(NEGATIVE_EXPECTATIONS[case.access_tier])
        if case.anonymous_guest_expectation is not None:
            expectations["anonymous"] = case.anonymous_guest_expectation
        if _is_scribe_clinical_api_path(case.path):
            expectations["unaccepted_scribe_terms"] = AuditExpectation(403, "scribe_terms_required")
        for scenario_name, expectation in expectations.items():
            response = send_case(client, case, scenarios[scenario_name])
            error_code, message = extract_error(response)
            ok = response.status_code == expectation.status_code and error_code == expectation.error_code
            observations.append(
                AuditObservation(
                    scenario=scenario_name,
                    status_code=response.status_code,
                    error_code=error_code,
                    message=message,
                    ok=ok,
                )
            )
        results.append(AuditResult(case=case, observations=observations))
    return results

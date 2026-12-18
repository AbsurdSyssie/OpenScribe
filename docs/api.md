# JSON API Behavior

OpenScribe's canonical programmatic interface is versioned under `/api/v1`. The generated OpenAPI document at `/openapi.json` is the authoritative request/response schema for the running build; this document records access tiers, route groups, cross-cutting behavior, and lifecycle contracts that are easy to lose in generated schemas.

In production, `/docs`, `/redoc`, and `/openapi.json` default to full system-administrator authentication unless `PUBLIC_API_DOCS=true` is explicitly configured.

## Maintenance rule

Every new or removed `/api/v1` route must update:

- the FastAPI route/schema implementation;
- `app/api_route_audit.py`;
- focused authorization/behavior tests;
- this route-group index when the public surface changes;
- the relevant feature documentation and root README when user-facing entry points change.

Run:

```bash
./.venv/bin/python scripts/audit_api_auth.py
```

The audit compares the live FastAPI route inventory with its manifest and probes negative access scenarios. It exits non-zero for missing manifest entries or incorrect auth behavior.

## Error envelope

Non-2xx JSON responses use:

```json
{
  "error": {
    "code": "validation_error",
    "message": "Request validation failed",
    "details": {
      "issues": []
    }
  }
}
```

`details` is optional and must remain bounded and non-sensitive. Raw provider responses, credentials, cookies, transcript text, prompts, dictation, generated content, PII values, and uploaded audio do not belong in error payloads.

Common authorization responses:

- `401 unauthorized`: no valid session;
- `403 onboarding_incomplete`: onboarding session used on a full-access route;
- `403 mfa_required`: pending-MFA session used on a full-access route;
- `403 forbidden`: valid full session without the required role/scope;
- `404 not_found`: missing object and many cross-owner lookups where existence should not be disclosed.

Rate limiting uses `429 rate_limited`, `Too many requests`, and `Retry-After`. Provider quota denial is not a route-rate-limit condition: internal `quota_disabled`/`quota_exceeded` outcomes are returned to owners as the bounded public code `quota_exceeded` without allowance/usage/reset metadata and should not be automatically retried.

## Authentication and CSRF

Browser/API authentication uses the opaque `openscribe_session` cookie. The database stores only its hash and explicit auth/session state.

Access tiers used by the route audit:

- `public`: no session required;
- `authenticated`: any valid session, including onboarding or pending MFA where explicitly allowed;
- `full`: completed onboarding and MFA/trusted-device requirements;
- `manager`: full system administrator or own-team leader;
- `system_admin`: full system-administrator session;
- `local_debug`: localhost seeded development account plus owner restrictions.

Unsafe `/api/v1` requests carrying session or trusted-device cookies require:

- a session-bound `X-CSRF-Token`;
- a matching `Origin` or `Referer`;
- the normal authentication/authorization dependency.

Safe `GET`, `HEAD`, and `OPTIONS` requests do not require CSRF. Public unsafe auth/account-request endpoints remain callable without CSRF only when no cookie-backed authority is present.

See [auth.md](auth.md) and [security.md](security.md).

## Public and partial-session routes

### Public auth/account routes

- `POST /api/v1/auth/login`
- `POST /api/v1/auth/logout`
- `POST /api/v1/auth/password-reset/request`
- `POST /api/v1/auth/password-reset/confirm`
- `POST /api/v1/auth/account-activation/confirm`
- `POST /api/v1/account-requests`

Password-reset request is generic for existing/missing users when mail is enabled. When mail is disabled it returns `503 mail_transport_disabled` so clients can direct the user to manager-assisted recovery.

Public account requests are deduplicated by normalized email plus normalized requested-team name while pending, with a database partial unique index protecting concurrent submissions. A request for an existing normalized user email is not created. All three outcomes return `202 Accepted` with `{"message":"If the request is eligible, it has been submitted for review."}` so status and response content do not disclose account or request existence. This privacy change replaces the earlier `201 AccountRequestDetail` public response; clients must not depend on a public request ID or echo of submitted fields.

### Valid-session auth routes

- `POST /api/v1/auth/mfa/totp`
- `GET /api/v1/auth/me`
- `GET /api/v1/auth/trusted-device`

Pending-MFA sessions can use the TOTP/current-user/logout/trusted-device subset. Trusted devices never authenticate independently; they only allow a correct password login to skip TOTP while the server-side record remains valid and within the 24-hour MFA freshness window.

Authentication responses expose the next browser destination in `redirect_to`: onboarding sessions use `/onboarding`, pending-MFA sessions use `/mfa/challenge`, full system-administrator sessions use `/admin`, and full normal-user/team-leader sessions use `/workspace`.

### Onboarding routes

- `POST /api/v1/onboarding/password`
- `POST /api/v1/onboarding/totp/start`
- `POST /api/v1/onboarding/totp/verify`
- `POST /api/v1/onboarding/recovery-codes`
- `POST /api/v1/onboarding/skip-recovery-codes`

Onboarding sessions cannot use normal content/provider/management routes.

## Management routes

### Account-request review

Manager routes:

- `GET /api/v1/account-requests`
- `POST /api/v1/account-requests/{request_id}/approve`
- `POST /api/v1/account-requests/{request_id}/reject`

Leaders are restricted to matching requests for their own team. System administrators can review across teams.

### User management

Manager routes:

- `POST /api/v1/users`
- `GET /api/v1/users`
- `POST /api/v1/users/{user_id}/send-activation`
- `POST /api/v1/users/{user_id}/send-password-reset`
- `POST /api/v1/users/{user_id}/send-account-recovery`
- `POST /api/v1/users/{user_id}/break-glass-password-reset`
- `POST /api/v1/users/{user_id}/break-glass-account-recovery`
- `POST /api/v1/users/{user_id}/reset-mfa`
- `POST /api/v1/users/{user_id}/suspend`
- `POST /api/v1/users/{user_id}/reactivate`
- `DELETE /api/v1/users/{user_id}`

Deprecated `recover-password` and `recover-account` routes return `410 deprecated_recovery_endpoint`.

Leader scope:

- own team only;
- non-system-admin targets only;
- no manager self-suspend/reactivate/delete;
- current protected-account checks remain authoritative.

Suspension is reversible and blocks access. Reactivation currently forces password-change onboarding and re-establishment of MFA trust. Deletion is immediate hard delete with implemented cascades/cleanup and no undo path.

Break-glass routes require policy eligibility, the manager's current TOTP code, a reason, confirmation that email is unavailable, and metadata-only security audit recording. The returned temporary password is one-time display material and only its hash is persisted.

### Teams

System-admin-only:

- `POST /api/v1/teams`
- `GET /api/v1/teams`

`default_retention_days` is system-admin-managed policy constrained to `1..MAX_RETENTION_DAYS` (default maximum 90). Transcript creation snapshots server-owned team retention; transcript payloads cannot extend it.

Team create/detail responses also include four finite quota defaults: daily/monthly tokens and daily/monthly audio seconds. New team defaults are 100,000 tokens/day, 1,000,000 tokens/month, 28,800 audio seconds/day (8 hours), and 259,200 audio seconds/month (72 hours). All values are bounded by the existing user quota ceilings; zero disables that resource for that period. These are defaults for newly created normal team users, including users created by account-request approval. User creation snapshots the four values into the user's own limits. Later team-default edits do not alter existing users; system administrators can still set an individual user's quota, including Unlimited, through the browser quota panel.

Quota-default editing and individual quota administration are browser-only under CSRF-protected `/admin` forms. There is no JSON quota-management API under `/api/v1`. Quota policy/usage remains system-admin-only metadata.

## STT configuration and selection

System-admin provisioning:

- `GET /api/v1/stt-configs`
- `GET /api/v1/stt-configs/{config_id}`
- `POST /api/v1/stt-configs/inspect`
- `POST /api/v1/stt-configs/{config_id}/inspect`
- `POST /api/v1/stt-configs/drafts`
- `POST /api/v1/stt-configs/{config_id}/finalize`
- `POST /api/v1/stt-configs/{config_id}/replace-credential`
- `POST /api/v1/stt-configs`
- `DELETE /api/v1/stt-configs/{config_id}`

Manager selection:

- `GET /api/v1/stt-selection`
- `GET /api/v1/stt-selection/options`
- `POST /api/v1/stt-selection`
- `DELETE /api/v1/stt-selection`

Selection purpose supports at least `conversation` and `post_consultation_dictation`. Leaders can select/clear ready active options only for their own team and cannot provision/reveal/replace credentials.

Current adapter families include `openai_cloud`, `openai_compatible_rest`, `elevenlabs_speech_to_text`, and `generic_rest`, with provider-specific behavior described in [stt-config.md](stt-config.md).

Credential rules:

- raw credentials are written to Vault, not provider rows;
- responses expose bounded status/`has_secret`, never raw credentials or unrestricted Vault references;
- create/update supports explicit keep/replace/remove semantics subject to provider auth requirements;
- required-auth draft/revision inheritance copies the credential to a draft-owned versioned Vault path before the draft commit—it does not alias the active config's secret reference;
- replacement/removal/deletion/revision cleanup uses durable cleanup intents and live-reference guards;
- provider credential fingerprints are server-side non-reversible HMAC values used for duplicate warning, not authentication.

Queued ingestion snapshots the resolved provider/config/model/contract metadata so later team edits do not retarget existing jobs.

## LLM configuration, selection, and preferences

System-admin provisioning:

- `GET /api/v1/llm-configs`
- `GET /api/v1/llm-configs/{config_id}/model-policy?team_id=...`
- `PUT /api/v1/llm-configs/{config_id}/model-policy`
- `POST /api/v1/llm-configs/inspect`
- `POST /api/v1/llm-configs/{config_id}/inspect`
- `POST /api/v1/llm-configs/drafts`
- `POST /api/v1/llm-configs/{config_id}/finalize`
- `POST /api/v1/llm-configs/{config_id}/replace-credential`
- `POST /api/v1/llm-configs`
- `DELETE /api/v1/llm-configs/{config_id}`

Manager team policy:

- `GET /api/v1/llm-selection`
- `GET /api/v1/llm-selection/options`
- `POST /api/v1/llm-selection`
- `DELETE /api/v1/llm-selection`

The system-admin model-policy routes store each provider's enabled model IDs
and writing default independently. An empty enabled list means no models are
allowed; a non-empty list requires its default to be enabled. The team
selection POST changes only the active writing-provider pointer. Deprecated
allowance/default fields are accepted only when they exactly match that
provider's saved policy, so leaders cannot change the global allowance.

System-admin hallucination-check policy:

- `GET /api/v1/hallucination-check-selection`
- `POST /api/v1/hallucination-check-selection`
- `DELETE /api/v1/hallucination-check-selection`

Full-user preferences:

- `GET /api/v1/llm-preference`
- `POST /api/v1/llm-preference`
- `DELETE /api/v1/llm-preference`
- `GET /api/v1/app-preferences`
- `POST /api/v1/app-preferences`
- `DELETE /api/v1/app-preferences`

`template_suggestions_enabled` is an owner-scoped, persisted setting. It defaults to `true`; only an explicit `false` disables it. It controls whether the browser or API may create a template-suggestion job. See [template-suggestion-preference.md](template-suggestion-preference.md).

`split_consultations_into_separate_notes` is an owner-scoped preference for automatic problem suggestions on consultations without a saved manual plan. `CONSULTATION_SPLITTING_ENABLED` remains mandatory. Workspace REST/SSE reports `consultation_splitting_available` for eligible owners and `consultation_splitting_enabled` for the effective automatic new-work gate. Only the transcript owner can read or change transcript-derived plan, source, or generated note content; leadership and system-admin roles grant no such access.

The living owner plan routes are:

- `GET /api/v1/transcripts/{transcript_id}/consultation-problem-plan`
- `PUT /api/v1/transcripts/{transcript_id}/consultation-problem-plan`
- `POST /api/v1/transcripts/{transcript_id}/consultation-problem-suggestions`
- `POST /api/v1/transcripts/{transcript_id}/consultation-note-batches`

The plan `PUT` strictly accepts `expected_revision`, UUID `operation_id`, up to six note tiles, and up to six problems. A tile contains a UUID, `is_primary`, and optional template/version IDs. A problem contains its UUID, title, `origin`, `ignored`, `group_id`, and `restore_group_id`. The service enforces one Primary tile, distinct titles/identifiers, valid tile assignments, and nonempty secondary tiles. It encrypts plan content under the transcript owner's key; revision conflicts return `409`. The read route returns only the current owner's plan projection and safe suggestion state.

The suggestion route accepts UUID `client_idempotency_key`, `expected_revision`, `selected_template_id`, and optional `retry_failed_analysis` (default `false`). It creates or replays a durable suggestion intent using the existing analysis and redaction workflow. A ready suggestion updates the live plan only if the saved revision still matches the revision it started from; a manual edit during generation wins. Suggestion failure leaves the plan unchanged. The route is owner-only, CSRF/origin protected, no-store, and subject to both existing LLM generation transport limits.

The note-batches route accepts UUID `client_idempotency_key` and `expected_revision`. It creates one immutable generation batch from the latest saved plan and successfully prepared current sources. Its response contains only batch ID, `generation_queued`, note/topic counts, timestamps, and replay state. It is owner-only, CSRF/origin protected, no-store, and subject to the existing generation transport limits. A Primary-only plan creates one note even with no named problems. The confirmed plan is encrypted version 2 and records exact problem-plan ID/revision, output tile UUIDs/order/Primary, template snapshots, redacted problem scopes, and ignored exclusions. Each output tile has one durable topic and outcome; ignored problems do not create extra topics. The provider's strict output schema remains unchanged. All outputs remain clinician-review drafts.

The Primary output includes its named problems and source material not routed to secondary notes, excluding ignored problems. Each secondary output receives only source material relevant to its assigned problem titles. Ignored exclusions take precedence over overlapping or synonymous scopes; titles are routing labels, not source facts. Manual problem titles cross the established redaction boundary before provider submission. Providers receive only redacted source fields, clinical hints, and redacted routing titles, never the PHI mapping or source lineage metadata. See [consultation-splitting-preference.md](consultation-splitting-preference.md) for plan editing, Ignore/Delete, autosave, and recovery behavior.

The earlier `POST /api/v1/transcripts/{transcript_id}/consultation-split-analysis`, `/consultation-split-intents`, `/consultation-split-draft`, and `/consultation-split-draft/confirm` routes remain for untouched automatic-detection and already accepted legacy intent flows. Their exact accepted intents and version-1 batches keep their frozen source/analysis lineage and compatibility behavior. The one-note consumption route remains specific to an exact accepted legacy intent. New manual plans use `/consultation-note-batches` and do not require an analysis-backed draft.

The split-batch regeneration, retry-missing-notes, and keep-available-notes routes retain their existing behavior. Regeneration makes a new immutable batch from the source batch's frozen plan, source, template, PII, clinical, and note-option snapshots while resolving the current eligible provider. Retry missing notes requests only failed tile UUIDs with a fresh execution and current provider. Keep available notes materializes validated survivors without provider work. Submitted work without a durable provider response never auto-retries; existing recovery and optional verification behavior is documented in [consultation-splitting-preference.md](consultation-splitting-preference.md).

Current adapters include `openai_chat`, `ollama_chat`, `bedrock_chat`, and `gemini_enterprise`. Model discovery has no generic built-in LLM fallback list: a non-auth discovery failure can require a manually entered model, while definitive credential failures create neither draft nor secret. Provider-specific discovery/finalization behavior is in [llm-providers.md](llm-providers.md).

Required-token revisions copy inherited credentials to draft-owned versioned Vault paths. They do not share the active root reference. Credential removal/replacement and retired references use the durable cleanup path rather than relying on a delete-before-database-commit sequence.

Ready/active/default-model rules are enforced server-side. Team policy carries the allowed model subset/default; user preference is validated against that policy and falls back to the team default when stale/invalid.

Gemini Enterprise uses project/location/capacity plus ADC or Vault-backed service-account JSON. It rejects bearer-token/base-URL semantics and never exposes credential JSON/access tokens. See [gemini-enterprise-setup.md](gemini-enterprise-setup.md).

## De-identification and clinical NLP

System-admin provider/assignment routes:

- `GET /api/v1/deidentification-providers`
- `POST /api/v1/deidentification-providers`
- `POST /api/v1/deidentification-providers/inspect`
- `DELETE /api/v1/deidentification-providers/{provider_id}`
- `GET /api/v1/deidentification-provider-assignments`
- `POST /api/v1/deidentification-provider-assignments`
- `DELETE /api/v1/deidentification-provider-assignments`

Manager own-team selection:

- `GET /api/v1/deidentification-selection`
- `GET /api/v1/deidentification-selection/options`
- `POST /api/v1/deidentification-selection`
- `DELETE /api/v1/deidentification-selection`
- `GET /api/v1/clinical-nlp-selection`
- `GET /api/v1/clinical-nlp-selection/options`
- `POST /api/v1/clinical-nlp-selection`
- `DELETE /api/v1/clinical-nlp-selection`

The historical `deidentification` provider object can advertise PII-redaction, clinical-NLP, or both capabilities. Remote clinical endpoints receive redacted source by default; unredacted submission is restricted to explicitly configured local/private endpoint behavior. The built-in native Presidio path remains the PII-redaction fallback; clinical NLP has no built-in fallback.

Admin inspection uses synthetic caller-supplied test text and can return raw synthetic provider JSON for contract testing. Runtime patient-content provider responses are not exposed through admin routes or persisted raw.

## Templates, Quick Actions, and Smart Phrases

### Templates

- `GET /api/v1/templates/available`
- `GET /api/v1/templates/team`
- `POST /api/v1/templates/team`
- `DELETE /api/v1/templates/team/{template_id}`
- `GET /api/v1/templates/personal`
- `POST /api/v1/templates/personal`
- `DELETE /api/v1/templates/personal/{template_id}`
- `POST /api/v1/templates/export`
- `POST /api/v1/templates/import/preflight`
- `POST /api/v1/templates/import`

### Quick Actions

- `GET /api/v1/quick-actions/available`
- `GET /api/v1/quick-actions/team`
- `POST /api/v1/quick-actions/team`
- `DELETE /api/v1/quick-actions/team/{quick_action_id}`
- `GET /api/v1/quick-actions/personal`
- `POST /api/v1/quick-actions/personal`
- `DELETE /api/v1/quick-actions/personal/{quick_action_id}`
- `POST /api/v1/quick-actions/export`
- `POST /api/v1/quick-actions/import/preflight`
- `POST /api/v1/quick-actions/import`

### Smart Phrases

- `GET /api/v1/smart-phrases/available`
- `GET /api/v1/smart-phrases/personal`
- `POST /api/v1/smart-phrases/personal`
- `PATCH /api/v1/smart-phrases/personal/{smart_phrase_id}`
- `DELETE /api/v1/smart-phrases/personal/{smart_phrase_id}`
- `POST /api/v1/smart-phrases/personal/{smart_phrase_id}/used`
- `POST /api/v1/smart-phrases/export`
- `POST /api/v1/smart-phrases/import/preflight`
- `POST /api/v1/smart-phrases/import`

Scope:

- normal users manage caller-owned personal assets;
- leaders manage authorized team Templates/Quick Actions in their current team;
- Smart Phrases are personal only;
- system administrators do not own normal user/team generation assets.

Bundle contracts are published under `app/static/schemas/`. Bundles carry portable content, never ownership/team/creator/UUID/version/active/usage authority. Limits are 1 MiB and 100 entries. Preflight is read-only; commit reparses/re-authorizes/revalidates the original file and creates the selected subset atomically.

Structured EMIS templates use only: `problem`, `history`, `family_history`, `social_history`, `examination`, `comment`, `tasks`, `investigations`.

## Transcript, workspace, and generated-content routes

Clinical Scribe APIs require a full session and acceptance of the Terms version required for that session. The server returns `403 scribe_terms_required` when acceptance is pending. The same requirement applies to new workspace event streams and live audio connections. Users accept from the browser's Scribe page. See [Authentication and access control](auth.md#browser-destinations).

### MDT host room and agenda

The owner-only MDT API is mounted under `/api/v1/mdt`. It requires a full session, accepted Scribe Terms, and the normal API CSRF/origin protection for unsafe requests. Clinical responses use `Cache-Control: no-store`.

- `POST /api/v1/mdt/meetings` creates an owner-scoped meeting and its transcript retention root in one transaction. New rooms start in `preparing`, with a preparation deadline and reusable invitation; the invitation requires a six-digit PIN by default.
- `GET /api/v1/mdt/meetings` lists the caller's unexpired meetings, including closed meetings.
- `GET /api/v1/mdt/meetings/{transcript_id}` reads one meeting.
- The meeting create, list and read responses expose the transcript-root deadline as `retention_expires_at`. The server sets a preparation deadline at creation; the first explicit open snapshots the then-current owner-team retention policy and updates the root deadline. The resulting deadline is fixed for the rest of the room lifecycle.
- `DELETE /api/v1/mdt/meetings/{transcript_id}/{meeting_id}` deletes the owner’s matching meeting and its transcript root, revokes guest access and returns `204`. The root deletion removes the agenda, transcript and drafts and uses the durable audio cleanup path.
- `GET|POST /api/v1/mdt/meetings/{transcript_id}/patients` lists or adds agenda entries. All identifiers are optional. Posting `{}` creates an unnamed entry. For a missing or blank name, the host response returns `patient_name` as `Patient N` using the agenda position and sets `patient_name_is_fallback` to `true`.
- `PATCH /api/v1/mdt/meetings/{transcript_id}/patients/{patient_id}` updates supplied agenda fields; explicit `null` clears the name, another identifier or the date of birth.

The transcript root ID is used in meeting paths so owner authorization and expiry are checked at the retention boundary. Team leaders and system administrators cannot read another user's meeting. Meeting names, dates, patient names, hospital IDs, NHS numbers, and dates of birth are encrypted under the owner key. NHS numbers accept ten digits with optional spaces or hyphens and are checked locally for a valid check digit. Duplicate hospital ID or NHS number matches return agenda-entry warnings; entries are never merged automatically. MDT roots are omitted from ordinary transcript history and consultation APIs.

Meeting create, patient create, and patient update JSON bodies are capped at 5,620 bytes. The cap allows the maximum name and hospital-ID lengths even when non-BMP Unicode characters are JSON-escaped.

`POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/open` is the explicit first-open command. It acquires host control without starting capture. Under the owner, root and meeting locks, it requires the existing transcript root to be unexpired, snapshots the team's current default retention, updates the root's applied days and expiry together, and caps the invitation and dependent grants to that expiry. It does not accept a client-supplied lifetime or revive an expired root. Legacy meetings are treated as already opened without resetting retention. Starting or resuming capture before the explicit open returns `409 mdt_meeting_not_open`.

After opening, the host acquires or takes over room control with `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/host-control`. This endpoint returns `409 mdt_meeting_not_open` during preparation. Heartbeat and close requests use the returned `X-MDT-Controller-Epoch`; an explicit takeover invalidates the old epoch. `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/finish` drains capture into paused team review, and `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/resume-discussion` leaves review without starting capture. `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/restore-guests` restores remaining guests only after the returning host has reviewed access. Closing a room revokes guest access permanently. Guest requests also enforce the 30-minute host-absence deadline.

Agenda add, edit, removal, deferral and reorder operations are available during preparation and while capture is idle or paused. They return `409 mdt_agenda_locked` during recording, including general discussion with no patient selected. Reorder submits the exact same-room patient ID set with the expected agenda revision. Each patient has a permanent `patient_number` separate from its mutable `position`; removed numbers are not reused.

`PATCH /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/selection` records the initial patient selection and subsequent discussion changes with an expected revision. Capture `start` requires a current selected patient; a missing or explicit no-patient selection returns `409 mdt_patient_selection_required`. Once recording has started, a deliberate no-patient selection remains available for general discussion intervals.

`GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/selection` reads the current discussion selection. `PATCH` on that path uses the live controller epoch and requires `selected_patient_id` and `expected_revision`. An explicit `null` selects **No patient selected**. A stale revision returns `409` so the host refreshes before trying again. The server records changed selections against its own clock. The response includes the latest switch's `undo_until` and `undo_revision` when that switch remains undoable. `POST /selection/undo` requires the controller epoch and `{ "expected_revision": n }`; it appends a correction event and never deletes timeline history. Undo is available for 30 seconds for the latest uninterrupted switch, only before automatic generation is claimed or completed. A stale, expired, superseded or already-corrected switch returns a conflict.

Switching away from a patient records a content-free automatic-generation intent due after 30 seconds. Returning to that patient before claim cancels its pending intent. The host can request `POST /patients/{patient_id}/generate-now` with `{ "expected_switch_revision": n }` to make that intent due immediately; this changes only its due time and does not bypass source completeness or authorization checks. `GET /patients/{patient_id}/generations` includes bounded `automatic_work` entries with state, due time, coarse reason, draft ID, switch revision and (when available) a failed transcription `retry_job_id`. The owner projection also returns `incomplete_generation_available` and its exact `incomplete_switch_revision` only when current failed or unresolved patient transcription can support an explicit partial draft.

If required transcription has failed or remains unresolved, automatic generation is held. The host can retry a failed job with `POST /transcription-jobs/{job_id}/retry` under the room path and current controller epoch. After a successful retry the scheduler rechecks the relevant interval. `POST /patients/{patient_id}/generate-incomplete` requires the current controller epoch, `{ "expected_switch_revision": n, "confirm_incomplete": true }`, and a matching held incomplete intent. It creates a review draft with `generation_warning: "partial_transcription_confirmed"`; the warning remains visible on saved draft summaries and details. It is an explicit clinician decision and does not alter source coverage or transcription state. At discussion finish, due intents are brought forward for reconciliation; closing the room does not create new intents. An already-authorized intent can finish after closure while the transcript root remains available.

Meeting creation creates one reusable invitation, with a six-digit PIN required by default. The PIN is returned only in the owner-only creation response and can be explicitly redisplayed or rotated by the host. Rotation revokes the previous link immediately. The link secret stays in the URL fragment; pre-join verifies the fragment and PIN before returning only the meeting name, date and enabled role labels. Guests choose a required meeting role and optional name, then wait for individual host approval. They may wait during preparation, but the API rejects approval and guest credential redemption until the host explicitly opens the meeting. A waiting grant never gives agenda, draft or capture access. The invitation is not consumed by a join. New waiting and admitted grants are browser-bound and scoped to one meeting; legacy single-use links remain single-use. Guest reads are room-scoped and use no-store responses. Unsafe guest requests require the existing browser CSRF token and a permitted origin. Guest room responses include the patient agenda, room status and the discussion selection. The selection is an agenda entry ID or an explicit No patient selected state. Host lease loss suspends clinical guest endpoints, including drafts, activity, microphone and transport requests; reconnecting the host does not restore access until an explicit roster review and restore action.

Team leaders manage the seeded role library with `GET` and `PUT /api/v1/mdt/role-library`; updates use `expected_revision` and affect meetings created afterward. Owners can read meeting role snapshots with `GET /meetings/{transcript_id}/roles`, add meeting-only roles with `POST` on that path and enable or disable roles with `PATCH /meetings/{transcript_id}/roles/{role_id}`. `PATCH /meetings/{transcript_id}/role-settings` changes role-only or role-and-name attribution. `GET` and `POST /meetings/{transcript_id}/local-attendees` manage local attendees before the host microphone is registered. Meeting labels and optional names remain encrypted under the owner key.

The host reads the room roster with `GET /api/v1/mdt/meetings/{transcript_id}/participants`. Results are paginated with an opaque `after` cursor. A participant is admitted only while their guest credential is valid. With the active controller epoch, the host can rename a participant with `PATCH /api/v1/mdt/meetings/{transcript_id}/participants/{participant_id}` or remove them with `DELETE` on the same path. Removal revokes their access immediately. Display names stay under the host's content encryption key.

The owner lists available transcript results with `GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/transcript-results`. Pagination returns up to 50 items with result and source identifiers and the time the result became available; `limit` defaults to 25, and `after` is an opaque result UUID cursor. `source_id` filters the list to one microphone. A cursor must belong to the same meeting and source filter. `GET` on `/{result_id}` under this path reads the exact speech, canonical turn boundaries and its saved range revision. Apply one character-range revision with `PATCH /{result_id}/assignment` under the same path. Supply the active controller epoch, expected revision, and half-open Unicode code-point offsets. The host can assign a range to a patient, mark it as needing assignment, or exclude it as not patient-related. During active patient discussion, the workspace restricts edits to that patient. Guests have no access to these routes.

The host deletes selected speech with `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/contribution-deletions`. It requires the current `X-MDT-Controller-Epoch`, a full session, accepted Scribe Terms, and normal CSRF/origin protection. The strict JSON body contains a UUID `request_id`, up to 50 `selections`, optional `remove_waiting_entry_id`, and strict booleans `delete_exclusive_source` and `confirm_wider_audio` (both default `false`). Each selection contains `result_id`, `expected_revision`, and 1–100 half-open `ranges` with Unicode code-point `start` and `end` offsets from 0 through 8,388,608; a request can contain at most 1,000 ranges total. A selection is checked against its saved assignment revision; stale edits return `409 mdt_assignment_stale`. Replaying the same request ID and intent returns the prior operation result. Reusing that ID for different intent returns `409 mdt_deletion_request_conflict`.

Without `delete_exclusive_source`, at least one speech selection is required. If `remove_waiting_entry_id` is supplied with selections, the selected results must belong to that participant's same source; only selected speech is erased and that participant's room access is revoked. Exclusive microphone deletion requires `delete_exclusive_source: true`, an empty `selections` list, and `remove_waiting_entry_id` matching the participant source's `owner_waiting_entry_id`. It is rejected if any declared roster member is not that source owner. A source with another declared attendee must use selected speech ranges. When the roster does not list another attendee, the source list's `owner_waiting_entry_id` and `shared_microphone` still do not prove who actually spoke; the host must explicitly confirm that only the named participant used the microphone before deleting the whole source.

If an affected retained audio object is wider than the selected text, the first request returns `409 mdt_deletion_audio_confirmation_required` with bounded, content-free `affected_audio_parts` metadata (receipt/source IDs, capture epoch, sequence, sample count and rate). Review the listed whole parts, then retry the same request ID and selections with `confirm_wider_audio: true`. Because cleanup addresses a whole stored audio part, this can remove another voice in that part; other independently attributed transcript text remains preserved. The success response contains `operation_id`, `replayed`, `result_revisions`, `warning_count` and `cleanup_pending`. `cleanup_pending` reflects linked durable audio-cleanup work and may become false after that work finishes. In the deletion transaction, selected text is erased from both encrypted result representations, superseded encrypted assignment payloads are removed, and all private payload rows for each touched snapshot are deleted; surviving result text and turns remain. Vault audio deletion is durable and asynchronous. Ready drafts remain available with a `contribution_deleted` warning when their saved source included erased speech. An already admitted, valid generation response may finish within its existing execution deadline and retain the warning; deletion blocks new generation submissions from the affected snapshot.

Ready draft versions are available at `/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/drafts` for the host. The equivalent path under `/api/v1/mdt/access/meetings` requires live guest admission. Both list and detail requests return only ready draft content and permitted version metadata. A draft can flag that a removed participant's microphone contributed. The host's `/{draft_id}/clipboard` read binds the copied text to the requested draft and patient and includes the saved patient identifiers. During active discussion, host draft access is limited to the selected patient. Admitted guests can review every patient independently.

For a patient, the host can list ready draft versions at `GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/drafts` and open one saved version by appending its draft ID. The approved guest review uses the equivalent paths under `/api/v1/mdt/access/meetings` with the room's admitted browser credential. The room review can browse ready versions across the agenda. It receives the saved draft and version metadata without raw transcript, redaction data, or provider requests. Copying uses the host-only `GET` on the draft path with `/clipboard` appended. The server resolves the identity header and draft together from the same patient entry.

`GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/review-summary` returns only bounded workflow counts and the transcript-root retention deadline. The owner can mark a draft reviewed with `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/drafts/{draft_id}/reviewed` and confirm a successful browser copy with `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/drafts/{draft_id}/copied`; both require `{ "expected_content_revision": n }`. Copy acknowledgement is sent only after the browser clipboard write succeeds. `GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/drafts/{draft_id}/clipboard?expected_content_revision=n` binds the identity header and draft to that same revision, so stale copy requests conflict.

`PATCH /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/review-focus` requires the active controller epoch and expected focus revision. Admitted guests follow the host's review focus by default, with independent patient browsing and a return-to-host-focus action.

After closure, the owner can explicitly correct a saved draft with `PATCH .../patients/{patient_id}/drafts/{draft_id}/closed-edit`, regenerate from current saved assignment with an empty-body `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/closed-generate`, and correct transcript assignment or speaker attribution with `PATCH .../{result_id}/closed-assignment` or `PATCH .../{result_id}/closed-speaker-attribution`. If current transcription is failed or unresolved, the owner may instead submit `{ "expected_switch_revision": n, "confirm_incomplete": true }` to `closed-generate`. The server rechecks the exact patient switch and incomplete receipt state, then queues a draft carrying `generation_warning: "partial_transcription_confirmed"`. This owner-only recovery does not require a live controller epoch, does not reopen the room, and does not restore guest access. Expired roots, stale switches and incomplete-source requests without explicit confirmation remain unavailable. Generated results remain drafts for clinician review.

The host manages recording with `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/capture` and the current controller epoch. The accepted actions are `start`, `pause`, `resume` and `stop`. Each admitted browser can register and mute its own source using the guest room's `/sources` and `/sources/self/mute` paths. Host source reads and mute controls require the controller epoch. Each device opens a generation at `/sources/{source_id}/connection`, acknowledges server clock challenges and submits bounded 16 kHz mono PCM using multipart `/sources/{source_id}/audio-parts`. The receipt acknowledges durable intake. A revoked, paused, muted or superseded source cannot submit further audio. Capture responses are `no-store`.

`POST /sources/{source_id}/completion` under either existing host or guest room
prefix confirms an exact accepted audio tail. Its strict body contains
`capture_epoch`, `source_generation_id`, `last_receipt_id`, `sequence_no`,
`source_sample_end`, and `final_frame`; both end positions are exclusive.
The server compares them with the actual last accepted receipt and its source
window under the same lifecycle locks as intake. The response contains the
source generation, `finalization_outcome: confirmed`, and a `duplicate` flag.
An identical retry remains valid only while the same recording authorization
and generation are live. Another accepted receipt makes an earlier completion
stale. Completion fences later audio and clock requests from that generation;
previously accepted transcription work can still finish.

Completion requires the current host controller or the source's freshly
authorized guest browser and the existing CSRF protection. It does not admit
audio or completion after pause, stop, mute, revocation or expiry, and no
accepted audio means completion cannot be confirmed. A legacy live generation
without a window retains its earlier intake contract but cannot confirm a
tail. Each new connection creates a content-free window; at 4,096 windows per
meeting, admission returns `409 mdt_capture_window_limit` without deleting
history. Existing meetings retain unknown coverage history after reconnect.

The owner can read `GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/recording-coverage`
without acquiring the host controller, including for a closed room while its
root remains available. It returns bounded `warnings`, `status_unknown`,
`warnings_truncated`, and content-free `unknown_reasons`. Warning entries
contain `evidence_id`, `source_id`, `source_label`, `kind`, `interval_start`,
`interval_end` and `confidence`. Kinds distinguish `recording_gap`,
`source_unavailable`, `capture_unconfirmed`, `unconfirmed_tail`, and
`coverage_unknown`; confidence is `certain` or `unknown`. Unplaceable source
warnings do not assert a missing patient interval. Warning lists contain at
most 64 entries; their truncation flag reports omitted warnings.

Ready draft summary and detail responses add
`recording_coverage_status_unknown`, `recording_coverage_warnings`, and
`recording_coverage_warnings_truncated`. Host and admitted-guest draft routes
use the same bounded warning fields, but only patient discussion overlap
before the snapshot's immutable creation time can create a patient gap
warning. Legacy snapshots retain unknown history. Later evidence can reveal
an earlier gap without changing saved draft text or provider input.

The owner coverage endpoint's `processing` field reports bounded per-source
`pending_count` and `failed_count` alongside source IDs and labels;
`processing_truncated` indicates an incomplete list. These are current room
processing counts and are not attached to saved draft versions. They remain
separate from recording gaps and intentional contribution deletion. The list
contains at most 64 sources with pending or failed work. Responses are
`no-store`; they expose no audio, raw transcript, timing payloads, provider
errors or credentials. There is no standalone guest coverage endpoint.

Host source creation accepts the strict boolean `diarization_enabled` (default `false`). The host can change an existing source's preference with `PATCH /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/sources/{source_id}/diarization`, sending `diarization_enabled` and the active `X-MDT-Controller-Epoch`. This host-only change is rejected while recording; pause first. Enabling it, including during host source creation, requires the team's currently selected STT configuration to support batch diarisation. The preference is frozen for each capture epoch on its first accepted audio receipt. Changes while paused apply after an explicit resume starts a new epoch; accepted receipts and retries keep their original provider snapshot. Audio intake rechecks capability when freezing that contract.

When the source's frozen setting is enabled and the selected provider returns valid labels, `GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/transcript-results/{result_id}` includes anonymous `speaker_turns` alongside canonical text offsets and a `speaker_scope` identifying the source, receipt and capture epoch. These labels identify provider turns only. They do not resolve to roster members and continuity is limited to that receipt. Legacy receipts and their saved results are not relabelled or backfilled.

The same host detail includes `attribution_revision`, `attribution_scope`, `roster_choices`, and `speaker_mappings`. The attribution scope identifies the receipt even when provider diarisation was disabled. Each speaker turn retains its original `speaker_id` and separately reports an effective roster entry, display name, and `attribution_kind` (`unassigned`, `mapping`, or `override`). A mapping affects matching labels in that receipt; a turn override takes precedence. An obsolete roster entry is displayed as unmapped rather than matched to another person with the same name.

Use `PATCH /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/transcript-results/{result_id}/speaker-attribution` with the current controller epoch, `expected_attribution_revision`, and `expected_assignment_revision`. `map_speaker` requires `speaker_id` and `roster_entry_id`; `clear_speaker` requires only `speaker_id`. `set_turn_override` requires one exact current turn's Unicode `start` and `end` offsets plus `roster_entry_id`; `clear_turn_override` requires only those offsets. Clearing an override restores the label mapping, while clearing a mapping preserves individual overrides. Invalid action-field combinations are rejected. A stale attribution or assignment revision returns a conflict and requires a fresh detail read. The response is the updated host detail. These changes do not alter the canonical text, original provider labels, patient assignments, patient source revisions, or generation input.

The host can add a missing roster choice with `POST /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/sources/{source_id}/roster`, using the current controller epoch and a `display_name` of at most 120 Unicode code points. An optional `waiting_entry_id` must identify an approved participant in the same room. The source can have at most 64 roster entries. Appending preserves existing roster identities and mappings; a name alone never links an attendee to a voice. The response contains the new `roster_entry_id` and `display_name`.

Shared speech activity has a separate optional channel. Each source uses
`POST /sources/{source_id}/speech-activity/begin`, `/publish`, and `/end` under
the existing host or guest room prefix. Every body contains `capture_epoch`
and `source_generation_id`. Begin returns `status`, a nullable
`publisher_nonce`, and a nullable `valid_until_ms`; the nonce fences concurrent
publishers and grants no authority. Publish also requires the nonce, a strictly
increasing positive `sequence`, and a strict boolean `active`. End uses the
nonce to clear only that publisher. Host writes require the current controller
epoch; guest writes require the admitted browser credential and guest CSRF.
The server rechecks capture state, source ownership, both mute controls and the
current generation before touching the volatile cache.

`GET /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/speech-activity` and the
equivalent `/api/v1/mdt/access/meetings` path return the current room's bounded
source list to its owner or admitted guests. The allowlist contains microphone
labels and roster names, source and generation IDs, mute state, and latest
activity. `status: fresh` has an `active` boolean and a bounded `valid_for_ms`;
unavailable or stale state has `active: null` and zero validity. The response
also carries the deployment enablement flag and capture state/epoch. It exposes
no transcript, patient identifiers, publisher nonce or controller epoch.
All activity responses are `no-store`.

The activity store holds one current hash per room and microphone for at most
three seconds. Missing or evicted state cannot be recreated by a delayed
publish; a new authorized begin is required. Configuration or cache failures
make activity unavailable without changing audio acceptance. The browser
coalesces updates independently of audio uploads, renews quiet only while
frames arrive, and expires responses using their remaining validity. The local
`onActivity` callback remains available for transient activity and refresh
events without retaining audio or measured levels. Activity is never used as
recording coverage evidence.

The host reads or sets the room default at `GET|PATCH /api/v1/mdt/meetings/{transcript_id}/{meeting_id}/generation-preferences`. Use `PATCH /patients/{patient_id}/generation-preference` under the same room path to set an override or inherit the default. A template that becomes unavailable blocks generation until the host changes the affected choice. `POST /patients/{patient_id}/generate` uses the effective template and the patient's assigned speech at queue time. It returns `202` with the queued draft ID. Preference mutations and generation require the current host controller. During recording with a patient selected, host patient actions are limited to that patient, including agenda edits. To add a different patient or change the meeting default, pause or explicitly select **No patient selected**.

`GET /patients/{patient_id}/generations` under the same host room path shows the 25 most recent draft jobs and their queued, processing, ready, or failed status. It returns opaque IDs and creation time. Failed jobs include the same coarse failure category used by Scribe. Other jobs return a null category. The saved draft routes provide the note text when ready. Ready draft versions include `source_changed`, `patient_assignment_changed`, `contribution_deleted` and `source_status_unknown`. The deletion flag applies only to versions whose saved source included erased speech; saved draft content remains available. A legacy version without a recorded source revision can return `null` for `source_changed`.

`POST /generate-all` under the host room path queues separate drafts when capture is paused or stopped, or while recording with an explicit **No patient selected** state. Each queued draft has its own source snapshot and quota reservation. Patients without assigned speech or an available template are reported separately. The database commits the queued set together.

The host reads and saves the editable version using `GET|PATCH` on the saved draft path with `/edit` appended. A save requires the current controller epoch and the exact saved revision. Freeform drafts accept text. Structured drafts accept text for each saved section key and preserve the saved labels and order. Editing changes the draft only. The host source list includes each admitted source owner's display name and its independently controlled host and participant mute flags.

### Consultation transcripts

Diarised transcript details include an immutable `structured_revision_id`, ordered `structured_turns`, and a server-derived `structured_editable` capability. Turns carry text, scoped anonymous speaker identity, original millisecond intervals where available, edited state, and canonical text offsets. These fields remain transcript-owner content.

Structured source mutations use `POST /api/v1/transcripts/{id}/turns` to insert unattributed text and `PATCH`/`DELETE /api/v1/transcripts/{id}/turns/{turn_id}` to edit text or explicitly remove a turn. Every request supplies `expected_version_id`; stale revisions return a conflict rather than overwriting newer source. Clients cannot change speaker identity, recording scope, timing, or ownership through a text edit. Only stable, completed owner transcripts are editable. The flat-text commit endpoint cannot flatten a structured source.

Microphone batch capture starts with owner-authorized `POST /api/v1/transcripts/{id}/capture-settings`. Its server-created `capture_settings_id` is attached to the recording's whole-file upload parts, including rollovers, to preserve the diarisation choice from recording start. It is not a client-supplied permission flag. File uploads without a capture token freeze their choice at acceptance; the normal provider credential, authorization, quota, and dispatch checks still apply.

Before starting browser-local recording, the workspace calls `POST /api/v1/capture-activity` with the consultation ID and capture source. It renews the owner-bound lease with `POST /api/v1/capture-activity/{lease_id}/renew` and releases it with `DELETE /api/v1/capture-activity/{lease_id}`. Leases expire if the browser stops renewing them. The routes manage capture activity metadata and accept no audio or other clinical content.

Transcript history items expose two separate booleans. `has_transcript_content` reports non-blank transcript draft/version text and continues to drive transcription status and generation readiness. `has_saved_content` reports whether deletion confirmation is required; it includes that transcript text plus saved Working-note, post-consultation dictation, or ready generated-note records. The latter is a presence flag only: it does not disclose content, and derived-source checks use owner-scoped record/envelope metadata without decrypting those sources.

Full-user owner-scoped routes include:

- `POST /api/v1/transcripts`
- `POST /api/v1/transcripts/start`
- `GET /api/v1/transcripts`
- `GET /api/v1/transcripts/{transcript_id}`
- `PATCH /api/v1/transcripts/{transcript_id}`
- `DELETE /api/v1/transcripts/{transcript_id}`
- `POST /api/v1/transcripts/{transcript_id}/commit`
- `PATCH /api/v1/transcripts/{transcript_id}/draft`
- `POST /api/v1/transcripts/{transcript_id}/audio-chunks`
- `POST /api/v1/transcripts/{transcript_id}/finalize-live-capture`
- `POST /api/v1/transcripts/{transcript_id}/deepgram-stream/{session_id}/retry`
- `POST /api/v1/transcripts/{transcript_id}/deepgram-stream/{session_id}/discard`
- `POST /api/v1/transcripts/{transcript_id}/audio-file`
- `POST /api/v1/transcripts/{transcript_id}/telehealth/diagnostics` (feature-gated, owner-only, CSRF-protected, rate-limited; bounded metadata-only event batch)
- `POST /api/v1/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/use-available` (feature-gated, owner-only and CSRF-protected; explicitly accepts available results from a failed submitted capture)
- `GET /api/v1/transcripts/{transcript_id}/telehealth/partial-captures` (feature-gated and owner-only; paginated metadata for accepted partial captures)
- `POST /api/v1/transcripts/{transcript_id}/retry-audio-file`
- `POST /api/v1/transcripts/{transcript_id}/retry-audio`
- `POST /api/v1/transcripts/{transcript_id}/ingestion-jobs/{job_id}/retry-audio`
- `GET /api/v1/transcribe/workspace`
- `POST /api/v1/transcribe/example-consultation`
- `GET /api/v1/transcribe/workspace/stream`
- `POST /api/v1/transcribe/stt-health/recheck`

Transcript details expose `source_revision` and the saved `source_version_id` when one is available. To start a plain-text draft, send an `operation_id` UUID to `POST /api/v1/transcripts/start` to allocate an empty consultation. Retrying that allocation for the same owner returns the same consultation. Send text separately with `PATCH /api/v1/transcripts/{transcript_id}/draft`, which accepts `text`, `expected_revision`, and an `operation_id` UUID. It returns the acknowledged `revision`, `version_id`, and exact `text`. An empty string clears the current draft. A retry of the last accepted save with the same inputs returns its original acknowledgement. A stale revision or reused operation ID with different inputs returns `409`. Editing requires a completed, active, owner-owned plain-text transcript and is blocked during unresolved capture.

`POST /api/v1/transcripts/{transcript_id}/redaction-preview` accepts the source `expected_revision` and returns the checked `source_revision`. It previews the saved plain-text version without requiring the client to resend the text. A stale revision returns `409`. Draft and preview requests use the normal CSRF/origin protections and return no-store responses.

Template generation, follow-ups, Quick Actions, split intents, and problem-plan suggestions and note batches accept an optional `expected_source_revision`. When supplied, a mismatch returns `409` before the request binds the transcript source.

The workspace snapshot and event stream accept `compact_documents=true`. Compact responses include summaries for historical generated documents and full content for one note and one follow-up. Clients can select them with `selected_note_document_id` and `selected_followup_document_id`. Selection is scoped to the active consultation and document kind, with a default chosen from the available documents if a selection is absent or unavailable. In compact responses, `content_hydrated: false` marks a summary. Requests without compact mode continue to return full document content.

Consultation list items and details expose the nullable `first_content_at` timestamp. History pages, including the workspace history, sort by `first_content_at` when present and otherwise by `created_at`, with ID breaking ties. Pagination cursors are opaque. `created_at` and the retention deadline continue to reflect consultation creation.

The first-run example endpoint requires a full authenticated user session and CSRF protection. It creates the fictional owner-only consultation once, without provider calls, and returns `{ "id": "<transcript UUID>" }`; a repeat call or an account with prior consultation history returns `{ "id": null }`. Workspace projections expose `example_consultation_pending` and mark the active example with `active_transcript.is_example`.

Telehealth capture start accepts `requested_audio_scope` (`call`, `system`, or legacy `unknown`), stores it on the owner-scoped capture, and returns it in capture details. It is a user/browser request hint, **not** an assertion that only one application's audio was recorded. The system option requests sound from the computer while an application window is selected and requires a careful privacy review before clinical use. Telehealth `use-available` accepts no clinical payload and returns the capture's updated metadata. `can_use_available_transcript` identifies an available owner action; each part's `retry_available` reports whether its original source remains retryable. `included_in_transcript` distinguishes an applied result from a completed result still waiting for the transcript writer boundary. Capture detail and the owner unresolved-capture projection can return `partial`. The separate `partial-captures` projection keeps older accepted captures discoverable: it returns `items` and `next_offset`, accepts `offset` (default 0) and `limit` (default 20, maximum 100), and orders captures by creation time and ID. This outcome permits ordinary consultation work while preserving missing-window metadata and bounded retries; it is not a claim that all audio was recovered. No Vault reference, source text, or provider credential enters these projections. Later successful results automatically create a new source version; existing generated notes and saved generation snapshots remain unchanged. See [transcript capture](transcript-capture.md#using-available-results-after-a-source-failure).

Owner working-note/dictation/context routes:

- `GET|PATCH|DELETE /api/v1/transcripts/{transcript_id}/working-note`
- `GET|PATCH /api/v1/transcripts/{transcript_id}/post-consultation-dictation`
- `POST /api/v1/transcripts/{transcript_id}/post-consultation-dictation/preview-audio-file`
- `POST /api/v1/transcripts/{transcript_id}/post-consultation-dictation/audio-file`
- `POST /api/v1/transcripts/{transcript_id}/quick-action-context/preview-audio-file`

Owner PII/redaction routes:

- `POST /api/v1/transcripts/{transcript_id}/redaction-preview`
- `POST /api/v1/transcripts/{transcript_id}/manual-pii`
- `DELETE /api/v1/transcripts/{transcript_id}/manual-pii/{entity_id}`
- `POST /api/v1/transcripts/{transcript_id}/pii-entities/reveal`
- `POST /api/v1/transcripts/{transcript_id}/copy-redacted`
- `POST|DELETE /api/v1/transcripts/{transcript_id}/detected-pii/{entity_id}/dismiss`

Current, actionable detected PII entries in the owner workspace and reveal response include `start_index` and `end_index` as source-text character positions. Positions are null when the saved occurrence cannot be verified or the run is stale. The browser uses them to locate individual occurrences; they do not grant access to another owner's content.

Owner generation/document routes:

- `POST|GET /api/v1/transcripts/{transcript_id}/template-suggestion`
- `POST /api/v1/transcripts/{transcript_id}/generate-output`
- `POST /api/v1/transcripts/{transcript_id}/generate-followup`
- `POST /api/v1/transcripts/{transcript_id}/run-quick-action`
- `GET /api/v1/transcripts/{transcript_id}/generated-documents`
- `PATCH /api/v1/generated-documents/{generated_document_id}`
- `DELETE /api/v1/generated-documents/{generated_document_id}`
- `POST /api/v1/generated-documents/{generated_document_id}/regenerate`
- `GET /api/v1/generated-documents/{generated_document_id}/redaction-debug` (localhost seeded-development owner only)

Cross-cutting transcript rules:

- system administrators cannot own transcripts;
- owner/team are derived/validated server-side;
- only `whole_file` and `live_chunked` are persisted ingestion modes;
- team retention is snapshotted server-side;
- expired roots are unavailable before asynchronous physical cleanup;
- cross-owner access fails without content disclosure;
- transcript titles remain plaintext metadata; designated content fields are encrypted at rest;
- owner API responses return authorized plaintext fields and use `Cache-Control: no-store`;
- deletion is immediate and cascades through transcript-derived children/queued cleanup.

See [transcript-capture.md](transcript-capture.md), [live_stt.md](live_stt.md), and [workspace.md](workspace.md).

The owner-only dictation Deepgram WebSocket is `/api/v1/transcripts/{transcript_id}/post-consultation-dictation/deepgram-stream`; it uses the dictation provider selection and the same owner, origin, session, and CSRF checks. Its `dictation_preview` messages contain confirmed and provisional text, and each `window_committed` includes the finalized window text. The server stores no preview text or recovery audio; the existing dictation PATCH is the explicit save boundary. Failed dictation sessions are discarded and cannot use conversation retry or discard routes. Provider audio usage remains metered.

Telehealth browser diagnostics accept `{ diagnostic_id: <32 lowercase hex characters>, events: [<1..20 closed-schema event objects>] }`. Each event includes a predefined `event` name and optional allowlisted `channel`, `surface`, requested `audio_scope` (`call` or `system`), `state`, `code`, and bounded `part` index. Unknown fields, raw errors, URLs, clinical text and titles are rejected. The server timestamps events and responds with `{ accepted: N }` after sending them to the private rotating sink; `N=0` means diagnostic storage is unavailable. Events are best-effort and never change capture or clinical workflow. This endpoint requires the owner's full session and an active, unexpired transcript root; the default-off Telehealth feature flag remains enforced. See [transcript-capture.md](transcript-capture.md) and [environment.md](environment.md) for sink configuration.

The owner-only Deepgram WebSocket is `/api/v1/transcripts/{transcript_id}/deepgram-stream`. It checks the session cookie, same-origin `Origin`, and a session-bound CSRF token in the initial WebSocket message. Its `retry` and `discard` HTTP routes require a full session and use the normal API CSRF checks. These routes apply only to the Deepgram stream lifecycle; the chunk-upload routes above remain a separate live-capture path.

## Audio ingestion

Whole-file defaults:

- individual raw upload: 200 MiB;
- individual normalized duration: four hours;
- burst: one request per five seconds;
- daily: 100 uploads;
- hourly aggregate: 200 MiB and four hours.

Live-chunk uploads are limited to 24 MiB each. Whole-file, dictation, and live-chunk routes use bounded readers that reject the first byte over their applicable limit before queueing or transcription. These application limits do not stop a reverse proxy from accepting a large request body first; set matching request-body limits at the public proxy/CDN.

Live defaults:

- one chunk request per second;
- one hour aggregate duration per rolling hour;
- measured chunk maximum around 30 seconds.

The server measures/probes audio rather than trusting declared duration for enforcement/accounting. Accepted jobs snapshot STT execution metadata and create task-dispatch/quota metadata transactionally. Whole-file and live-chunk uploads accept an optional UUID `Idempotency-Key` header. Repeating the exact accepted submission with that key returns its original `202` job response. Reusing a key for a different ingestion kind, live sequence, or byte length returns `409 idempotency_conflict`.

Source audio required for asynchronous processing/retry is stored under a bounded Vault reference, not a new PostgreSQL audio blob. Its 24-hour expiry starts at the original Vault write and is preserved across automatic and manual retries. Successful processing and transcript deletion clear or durably queue cleanup sooner. At or after the deadline, transcript detail returns `latest_ingestion_retry_expired=true`, `latest_ingestion_retry_available=false`, and retry requires a fresh upload without exposing storage details. Retry requests return `409 ingestion_retry_expired` when that deadline has passed and `409 ingestion_retry_unavailable` when no retained failed source can be retried.

An unresolved Deepgram stream window can also retain matching recovery audio in Vault for up to 24 hours, bounded by transcript retention. The owner can explicitly retry that interval through the stream `retry` route or discard the gap. Successful stream windows retain finalized transcript text and metadata, not the PCM audio.

Provider timeout/connection failures and provider HTTP 429/5xx failures receive two durable automatic retries after the initial attempt, scheduled after five then ten seconds. Owner `retry-audio` retries the earliest retained failed live gap or failed file; the job-specific route retries that retained failed job. A live retry retains its original job and sequence number.

Workers normalize to 16 kHz mono PCM WAV, resolve the snapshotted credential, mark the provider attempt submitted only at dispatch, call the adapter under configured timeouts, encrypt result text, settle usage, and reconcile transcript/job state.

## Working note and dictation

Working note:

- one owner transcript note in `freeform` or `structured` mode;
- mode locks on first non-empty save and unlocks when cleared;
- owner GET, PATCH, and workspace projections include the monotonic `revision`, including for an empty note;
- new PATCH/DELETE clients send `expected_revision` and `operation_id` together. The revision must match the current note; an exact retry of the latest accepted operation is acknowledged without writing again;
- PATCH returns a snapshot of its acknowledged revision and content captured under the transcript lock, even if a later write commits before the response reaches the caller;
- only the latest operation UUID is retained. Reuse with a different operation type, base revision, or normalized payload conflicts, as does a retry superseded by a later save, clear, or structured-context write;
- older clients may continue using `expected_updated_at`; timestamps remain for display and compatibility, not ordering;
- DELETE remains `204 No Content` and returns the acknowledged revision in `X-Working-Note-Revision`;
- generation snapshots the saved note used for the request;
- source is redacted before LLM dispatch.

Save replay compares the normalized submitted note with the current owner-encrypted note. The server stores no note history, content hash, plaintext receipt, or request body for this protocol. Working-note content remains inside the owner's existing encryption boundary and transcript-root retention/deletion lifecycle.

Post-consultation dictation:

- preview audio returns editable text without persistence;
- saved audio adds immutable segments to a transcript-owned aggregate;
- edited combined text is the authoritative generation source when present;
- an intentionally empty edited value suppresses dictation fallback;
- quick-action context preview is transient and populates the ordinary context field rather than a separate stored dictation row.

## Generation lifecycle

Generation endpoints return `202 Accepted` with a queued `generated_documents` row. Creation commits:

- source/generated-document metadata;
- encrypted source/request snapshots as applicable;
- provider quota reservation;
- deterministic durable task-dispatch outbox row.

The worker claims the document/attempt, resolves the credential before marking submission, dispatches once, validates/parses provider output, reidentifies allowed placeholders after redaction, encrypts stored output, records safe metadata, and transitions to `ready` or `failed`.

Template, follow-up, and Quick Action requests are owner-only. Saved transcript, working note, and dictation sources are redacted before provider dispatch. Static reusable asset instructions are treated as configuration and must not contain patient content.

Generation limits default to `20/3 minutes` and `200/day` per authenticated owner bucket. Provider quotas are separate authoritative accounting controls.

Generated-document edits use optimistic concurrency (`expected_updated_at`). Deleting an originating Template/Quick Action does not invalidate already queued/generated work because required snapshots are retained and source references can be cleared.

Regenerating a template note creates a new immutable child revision. It uses the original document's frozen transcript, template, Working-note, and dictation snapshots, plus the latest saved clinician-edited note. It resolves the user's current LLM policy for the new attempt. Regenerating a split note uses its confirmed batch/topic snapshots, never the current transcript or dictation. A split topic may therefore have several generated-document revisions; each keeps the stored title `Consultation split note`, and the owner-only projection supplies the topic title. Only one queued or processing revision may exist per lineage. Optional `steering_text` is limited to 4,000 characters. `steering_preset` accepts `more_detail` or `less_detail`; the server converts it to its fixed instruction and encrypts the combined steering with the owner's content key.

Follow-up and Quick Action regeneration creates a separate draft using the latest saved transcript, Working note, and dictation. For a custom follow-up, optional `follow_up_prompt_text` replaces the saved request on the new draft. Omit it to reuse the saved request. Quick Action regeneration uses the saved action version and takes the new draft's optional context from `steering_text`. Owner-facing hydrated document details include the saved custom request as `follow_up_prompt_text` and any saved Quick Action context or custom regeneration instructions as `follow_up_context_text`. Compact workspace summaries omit both values until the document is selected and loaded.

Bundled split generation also returns one short title for the overall consultation. If the transcript still has the default `Untitled session` title, the owner-facing session title is filled from that overall result; an existing custom session title is preserved. The split documents retain their generic stored title and topic-title projection.

## Template-suggestion lifecycle

When the owner has not explicitly disabled suggestions and their transcript reaches 1,200 characters, `POST .../template-suggestion` atomically creates or returns its sole suggestion job. Disabled preferences return `not_eligible` without creating a job, redaction run, quota reservation, outbox row, or provider call. Turning the setting off cancels queued jobs, their pending dispatches, and reserved quota in the same transaction; a request already submitted to a provider cannot be recalled. The job stores the first eligible excerpt in an owner-encrypted field. It snapshots accessible template metadata and provider execution metadata, then commits its quota reservation, provider attempt, and deterministic outbox row together. The endpoint returns without waiting for the provider. `GET .../template-suggestion` returns `not_eligible`, `queued`, `processing`, `completed`, or `failed`; completed responses contain either one currently accessible template or no suggestion.

The worker applies the normal de-identification path and saved manual PII rules before provider dispatch. It validates the model response, rejects inaccessible or invented template IDs, and returns the current database template name. Low confidence and malformed or failed provider responses produce no suggestion. Accepting a suggestion only changes the existing browser template selection; it never starts note generation.

## Security and caching

- `/api` responses are no-store/no-cache.
- API cookies remain `HttpOnly`; browser JavaScript receives CSRF state only through server-rendered data.
- Provider credentials and Vault references are never returned through normal config/content APIs.
- Provider inspection and model discovery bound untrusted response bodies. OpenAPI inspection is limited to 2 MiB and model discovery to 1 MiB. Ollama generation streams are limited to 8 MiB and 10,000 fragments.
- Provider base URLs reject known cloud metadata hostnames and addresses. `localhost` and private/loopback provider addresses remain supported for local providers; see [security.md](security.md).
- Audit/usage/attempt/outbox rows contain metadata only.
- Sensitive values must not be added to validation details or support diagnostics.
- Browser invalid non-API routes redirect by current auth state; invalid `/api/*` routes remain JSON `404` and are never redirected to HTML.

## Related references

- [auth.md](auth.md)
- [security.md](security.md)
- [environment.md](environment.md)
- [stt-config.md](stt-config.md)
- [llm-providers.md](llm-providers.md)
- [transcript-capture.md](transcript-capture.md)
- [workspace.md](workspace.md)
- [testing.md](testing.md)


## Owner generation traces

`GET /api/v1/transcripts/{transcript_id}/generation-traces` lists unexpired trace metadata for the active owner; optional `generated_document_id` filters results. `GET /api/v1/transcripts/{transcript_id}/generation-traces/{event_id}` decrypts and returns the owner-authorized request snapshot and raw model text after owner and expiry checks. A JSON preview is syntactic only; malformed JSON, duplicate keys, and non-finite numbers (including exponent overflow) omit the preview while preserving the raw response. Its separate validation status records workflow validation. `DELETE /api/v1/transcripts/{transcript_id}/generation-traces` clears the owner's traces. Responses are no-store. An incomplete or missing trace does not prove a call was not made.

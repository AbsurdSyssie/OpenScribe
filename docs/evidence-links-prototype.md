# Evidence links — experimental design and integration checklist

Status: **experimental, default-off backend; not clinically validated**.
This branch includes default-off user preference persistence via the existing
app-preferences API. The backend includes owner-encrypted checkpoint jobs and a dedicated worker.
The consultation sidebar and browser checkpoint hooks are connected. Team policy and independent provider/model selection are
available through system-admin API endpoints and the provider-policy UI.
Users have a separate toggle in Workspace Preferences. The release gate defaults off. Do not deploy the
prototype as a clinical feature until the remaining work and safety gates
are complete.

## Scope and intended behaviour

Reference discovery for explicitly discussed consultation topics. Display
links to original NICE guidance, without summaries, recommendations, inferred
diagnoses, assessment of eligibility, management auditing or claims of
completeness. Use neutral labels such as "Topic references". No clinical
decision should be based on absence of a link. NICE content is not copied.

## Integration plan against the existing OpenScribe architecture

- Team policy and independent approved model selection are implemented in
  evidence_link_policy.py and /api/v1/evidence-link-policy (system admin
  only). Missing policy or an invalid/deleted provider fails closed; no
  fallback. The admin UI uses the existing provider-policy model controls.
  Jobs freeze their selected provider and recheck it under locks before submission. EVIDENCE_LINKS_ENABLED defaults off at deployment level.
- Owner preference persistence and API serialization are implemented in
  schemas/preferences.py, services/preferences.py and web/presentation.py.
  Omitted fields in older clients preserve an existing opt-in; explicit false
  clears it. The dedicated workspace settings form changes only this key.
  Both team and user must opt in; a release gate remains off until the
  clinical safety review is recorded.
- Transcript-owned checkpoint jobs have unique constraints on
  (transcript_id, checkpoint), encrypted snapshots, quota attempts, retention
  via transcript cascade, and a durable database queue. A best-effort immediate
  Celery task and a 10-second Beat drain recover broker publication failures.
  No provider quota is reserved until immediately before submission.
- Claim at active consultation elapsed time 60s, 300s and completion; if no
  persisted transcript or working notes meet the minimum, defer until
  content exists. Require at least 20 Unicode alphanumeric characters per
  source, independently, both before enqueue and after redaction; omit a
  short source even if the other source qualifies. No provider call when
  both are below threshold. This conservative initial threshold is tunable
  after evaluation of short clinical notes.
  Coalesce missed checkpoints rather than replaying identical requests.
  For whole-file recordings, use final transcript availability rather than
  assuming live text exists. Completion waits for final text/working notes
  saves. Deduplicate across reloads, tabs, retries and worker restarts.
- Recheck authorization and current policy at enqueue AND immediately before
  provider dispatch. Serialize toggles against dispatch, cancel queued jobs
  before any quota reservation when either opt-in is disabled. A request
  already marked submitted cannot be recalled; its usage is settled but its
  result is discarded. Suppress results from disabled or superseded sessions.
- Redact transcript AND working notes independently with the existing
  transient/manual PII and de-identification pipeline, using immutable
  snapshots. Fail closed if redaction or provider selection fails. Do not
  send patient-specific content to NICE, log prompts or store plaintext
  topics. Bound request length, timeout and output tokens; use established
  provider execution/credential/telemetry/quota handling.
- Owner-scoped GET/status endpoints and a collapsible right-hand panel
  are connected to the transcribe JS controller. Collapse is presentation only; opt-out stops processing.
  Show approved links and pending/failed/empty status. Treat model outcomes
  no_meaningful_content and no_matching_reference as successful empty results,
  not errors or reasons to retry immediately. Never imply that absence of
  references excludes disease. Also provide a general NICE search
  link. Render with DOM text APIs; external links use noopener noreferrer.
  No external request before clinician clicks. Use a responsive stacked
  treatment on narrow displays and preserve keyboard access.
- Replace the small starter catalogue with a verified, maintained title/code
  index. Keep URL generation deterministic; no model-generated URLs or
  automatic public searches using clinical text. Track withdrawals and
  supersession. NICE API/reuse permissions remain separate.

## Release tests

Test both preferences and provider selection at API and worker boundaries;
disable while queued and while dispatching; no provider calls when off;
redaction of both sources, owner/team isolation, quota settlement, stale
results, encrypted persistence, lifecycle retention, all three checkpoints,
no duplicate dispatch, responsive and keyboard-accessible UI, malformed
model output, no hallucinated links. Use synthetic consultations only.

Clinical Safety Officer review (DCB0129), deployment DCB0160/DPIA assessment,
MHRA intended-purpose/classification review and source licensing checks are
required before enabling this workflow. Existing SAFETY.md identifies
OpenScribe's current Class I registration; this proposed extension is not
assumed to be covered by the existing safety case. No patient-specific
evidence summary is within this prototype.

## Browser timing limitations

Timed checkpoints use the ordinary recording clock or elapsed active capture observed in the current tab for telehealth. Final capture completion waits for ready status and saved edits; explicit ordinary note generation also requests the completion checkpoint after saving. Notes-only sessions without recording use the explicit generation checkpoint, not minute timers. Existing ready consultations are not automatically reprocessed on opening. Browser timers can be delayed by tab suspension; server-side unique stages and a durable queue prevent duplicate submissions, but a tab closed before requesting a checkpoint does not guarantee that checkpoint. The starter index and clinical safety gates remain outstanding.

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
  In static mode no external request occurs before clinician clicks. The separately gated live search mode sends only canonical generic topic labels to NICE. Use a responsive stacked
  treatment on narrow displays and preserve keyboard access.
- Optional live lookup uses NICE's published guidance index, returning only NG/CG reference metadata. It requires EVIDENCE_LINKS_NICE_SEARCH_ENABLED=true in addition to the existing deployment/team/user gates. The model selects canonical generic terms from an approved vocabulary; never pass model-generated free text, patient context or IDs to NICE. Published-index search availability and permission must be verified before enabling. The default-off mode retains the small static catalogue.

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


## Shared public reference cache

The `nice_reference_search_cache` table is global to one OpenScribe database, shared across users, teams, processes and workers. No user/team/consultation IDs, usage counters, transcript excerpts, raw model output or patient-specific search strings are stored in it. Keys are reviewed public clinical topic labels, and values are public guideline codes and titles. Encrypted per-consultation results remain isolated. Successful lookups (including positively recognised empty results) expire after 24 hours. A database advisory lock and bounded five-second wait coalesce concurrent cache misses, and failure backoff prevents repeated requests when NICE is inaccessible. Expired entries are not served. Only canonical labels can be searched; extend the reviewed vocabulary independently of consultations. The initial vocabulary is not exhaustive. The resolver is deliberately conservative about result formats and filters to NICE and clinical guidelines (NG/CG). It does not claim that any link is clinically applicable.

Enable `EVIDENCE_LINKS_NICE_SEARCH_ENABLED=true` only following documented NICE access/reuse permission and information-governance review. No access-control circumvention, third-party search engine fallback, cookies or patient identifiers are used. Even generic condition lookups may reveal health-related interests to NICE through request timing or infrastructure IP; deployment approval is required. A 403/429 or unrecognised HTML is an unavailable search, not a successful empty result. Live index accessibility/HTML contract and full migrations/worker integration remain unverified.

The flags are passed into the application via docker-compose.yml and documented in .env.example; demo deployments keep both disabled. A timeout while waiting for another cache fill is reported as unavailable, not as an empty result. Results are snapshots for each checkpoint; the cache TTL governs subsequent searches, not already displayed consultation snapshots.

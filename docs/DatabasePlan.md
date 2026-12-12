# Persistence Architecture

## Status

The original database design mixed durable invariants with proposed table names and unimplemented watcher/generic-provider abstractions. It is retained here as a current persistence map instead.

Authoritative schema sources are:

- Alembic migrations;
- `app/models.py`;
- database/service constraints;
- [dbtesting.md](dbtesting.md);
- feature operational references in the [documentation index](README.md).

Do not implement a table/field merely because it appeared in an older version of this document.

## Durable invariants

### Ownership first

- Transcript-derived content belongs to exactly one normal user/team leader.
- `owner_user_id` represents the only content owner.
- `team_id` supplies policy/accounting context and never implies team visibility.
- System administrators manage metadata/configuration but do not own/read transcripts.
- Cross-owner content lookups generally use non-disclosing not-found behavior.

### Transcript root owns retention/deletion

The transcript root owns implemented children including:

- committed transcript versions;
- ingestion jobs/source-audio lifecycle;
- Working note;
- post-consultation dictation/segments;
- generated documents/sections/request-source snapshots;
- redaction runs/entities/manual PII;
- provider-attempt/task-dispatch/quota relationships as defined by current services.

The consultation-split schema has transcript-owned analysis, draft, draft-topic, batch, batch-topic, outcome, and execution rows. Transcript-root deletion cascades through their direct transcript links. Confirmation derives owner, team, and retention from the transcript or checked parent, then binds the confirmed batch to its intent and queues one bundled generation execution, quota reservation, and outbox row in one transaction. Each new batch binds an immutable materialization `TranscriptVersion`. For Working-note-only or dictation-only sources, confirmation creates an encrypted empty draft version after checking source freshness; the analysis keeps null transcript-version and redaction-run links because those sources were not analyzed as transcript text. Workers require the batch-bound version and never create one.

The provider-neutral runtime makes one adapter call from encrypted frozen snapshots. A valid mixed response can retain independently validated encrypted outcomes and trigger one automatic recovery with the original provider snapshot. Recovery parses only its failed-topic request set. Verification waits until recovery finishes and snapshots either the full set after successful recovery or the surviving topics after a definitive recovery failure. Submitted work without a durable response does not retry automatically. Keep Available is idempotent, blocked during recovery or verification, and leaves surviving topics as clinician-review drafts. Manual Retry and Keep enforce the default-off deployment and owner gate before transcript lookup; already accepted work may finish. See [consultation-splitting-preference.md](consultation-splitting-preference.md).

Team retention is snapshotted server-side onto the transcript root. Expired roots are denied by services before periodic physical cleanup. Manual transcript/user/team deletion is hard delete with current cascades and durable external cleanup; there is no undo grace period.

### MDT result and snapshot coordinates

MDT rooms, sources, received audio parts, transcription results, assignments,
patient snapshots and drafts share the host's transcript retention root. The
encrypted result text is canonical. Untouched results retain their version-1
turn payload. The version-2 payload used after erasure stores explicit live
Unicode spans for each surviving turn fragment and the original text length.
Content-free erased-range rows define the removed original offsets; the reader
rejects disagreement between those rows, the encrypted text and its spans.

Patient snapshot segments retain original result coordinates. New snapshots
split assigned text at every erased gap, even when the surviving characters
are adjacent. The reader maps surviving original intervals to the current
encrypted result, so an earlier unrelated erasure does not invalidate a saved
segment. Snapshot headers and provenance are separate from encrypted private
payloads. A contribution-deletion warning makes its exact snapshot unreadable
before private payload decryption; ready draft content remains independent.

MDT transient redaction commits a content-free admission marker on the queued
document before its provider call. Only IDs and admission/deadline timestamps
are saved. The call is bounded by 20 seconds, root expiry and reservation
validity; its output and restoration map remain in the worker's memory. A
second source check must succeed before generation can claim its separate
submitted provider attempt. Later HTTP requests within that attempt record a
fresh content-free admission after checking deletion warnings. New attempts,
repairs, backups and checks use the same warning boundary. Already admitted
responses can finish within the existing attempt deadline and root expiry,
without retaining a private source copy for a replacement worker.

Migration `mdt20261212r` links contribution-deletion operations to pending
`transcript_audio_cleanup_jobs` using UUIDs only. A repeated deletion request
therefore reports the actual pending cleanup state after live audio references
have been cleared, including older reference formats. Successful cleanup
deletes its link by cascade. Deleting the transcript root removes the operation
and links but leaves the independent external cleanup job intact. Downgrading
this migration is blocked while any such cleanup link remains.

Migration `mdt20261212s` adds one current speaker-attribution state per MDT
result. The result binds that state to its receipt and transcript retention
root. Speaker-label mappings and original-coordinate turn overrides are
owner-encrypted; roster names remain in their existing encrypted source rows.
Updates replace the private payload and advance its revision without retaining
payload history. Clearing the final mapping keeps an empty revision row to
reject stale edits. Contribution deletion clips overrides, removes mappings
for labels that no longer survive, and removes the state when its result is
fully erased. Root deletion cascades through the result. Downgrade is blocked
while attribution rows remain.

Migration `mdt20261212t` adds content-free capture windows beneath the meeting's
transcript root. Each source generation has one window recording its
authorization time, first and last accepted receipt positions, terminal
boundary, observation time and finalization outcome. Authorization precedes
microphone permission and calibration; it does not prove recording readiness.
A backward clock step preserves the actual timestamps and lifecycle reason
with `clock_regressed`, which cannot coexist with confirmed finalization.

New meetings use capture coverage version 1. Existing meetings keep a null
version, including after reconnect, and existing receipts keep nullable window
bindings. New browser receipts bind to the same window, source, room and
capture epoch through a composite foreign key. Windows are capped at 4,096 per
meeting; reaching the cap rejects another connection without evicting evidence
or closing the preceding window. Exact completion checks the actual last
receipt under the capture locks and fences further intake. It does not mark
transcription complete. Contribution erasure retains this capture evidence;
root deletion cascades it. Downgrade takes exclusive table locks and refuses
while windows, nonnull coverage markers or bound receipts remain.

Migration `mdt20261212u` adds a nullable recording-coverage version to patient
snapshot headers and content-free `mdt_patient_coverage_warnings`. Existing
snapshots remain unmarked and report unknown history. Each warning belongs to
one immutable snapshot and source in the same meeting/root scope. Its stable
evidence identity preserves distinct patient discussion overlaps and makes
reconciliation idempotent. Rows contain opaque identifiers, a warning kind,
conservative interval and confidence; source labels stay in the existing
owner-encrypted source record. Snapshot/root deletion cascades the warnings.
Downgrade refuses to discard populated coverage evidence.

The same migration adds nullable, content-free UTC selection hints to audio
receipts for the first captured boundary, last captured boundary and canonical
predecessor's last boundary. Verified intake computes them under the existing
capture locks. Partial indexes use those hints to select relevant candidates
before applying the evaluation budget. They are query aids, not timing proof:
warning evaluation still authenticates and recomputes the selected receipts'
sealed evidence. Old receipts without usable hints retain unknown history;
the migration does not infer complete coverage for existing data.

Each public coverage read shares a budget of 256 distinct receipt bodies and
8,192 spans, including a page of up to 50 draft versions. Candidate selection
uses each snapshot's capture-time cutoff before consuming that budget. A page
evaluates its oldest cutoff first and shares verified proof only within the
request. Exhausting a later evaluation does not change an earlier result.

Coverage reconciliation uses accepted receipt spans, authenticated timing
evidence and capture windows. It does not change snapshot source text,
fingerprints, patient assignments, provider inputs or quota/outbox state. The
snapshot's immutable creation time bounds patient relevance. Later evidence
may add a previously undiscovered warning within that prefix. Pending or
failed transcription is projected from current processing metadata and is not
stored as recording loss. Contribution erasure retains capture metadata while
its existing deletion warnings identify deliberate source removal separately.

### Configuration is not content

Reusable/configuration domains include:

- platform/team/personal Templates and immutable versions;
- platform/team/personal Quick Actions and immutable versions;
- personal Smart Phrases;
- provider configs, assignments, selections, preferences, and policy;
- quotas, attempts, usage, audit, and cleanup metadata.

Configuration visibility/management never grants owner-content access. Reusable assets must not contain patient/transcript data.

LLM model policy is stored per team/provider root in
`team_llm_provider_model_policies`, keyed by `llm_config_id`. The persisted
enabled IDs and writing default are independent of `team_llm_selections`, which
stores only the team's active writing-provider pointer (legacy model fields are
kept as a compatibility projection). Empty enabled lists mean no model. New
accepted work evaluates the current allowance; already accepted work retains
its encrypted provider/model snapshots. Checker snapshots use the owning user's
encryption boundary, with a config ID FK as safe lifecycle metadata; terminal
snapshot pairs are cleared before provider deletion.

The earlier proposed `template_watchers`, `quick_action_watchers`, generic `providers`, `team_provider_credentials`, and generic `team_provider_policies` are not the current schema contract.

## Sensitivity classes

### Encrypted owner/authentication content

Current services encrypt designated fields using versioned AES-GCM envelopes under per-user DEKs wrapped by Vault Transit. Categories include:

- transcript draft/version text;
- ingestion result text;
- Working-note and dictation content;
- generated-document request/source/output/edit fields and sections;
- redacted output/original detected/manual PII values;
- TOTP seed envelopes.

Titles, IDs, status, counts, timestamps, provider labels/snapshots, and other bounded metadata can remain plaintext where explicitly designed.

### Hashed credential/bearer material

Hash-only persistence includes:

- passwords (Argon2id);
- session tokens;
- trusted-device tokens;
- activation/reset/recovery email tokens;
- recovery codes;
- provider duplicate fingerprints/subject hashes where used as non-reversible metadata.

### Vault/deployment secrets

Raw provider credentials and selected platform secrets live in Vault or deployment identity. PostgreSQL stores only bounded metadata/reference/status. Cleanup uses durable exact-reference intents with retries/live-reference guards.

## Identity and tenancy

### Teams

Teams provide organizational/policy scope. Important behavior:

- normalized unique names;
- server-owned default retention constrained by `MAX_RETENTION_DAYS`;
- one-team normal users/leaders;
- team deletion blocker for attached system administrators;
- hard deletion of normal members/content/configuration and durable external secret/key cleanup according to service rules.

### Users

Current user state includes normalized email, password hash, team/role, system-admin flag, account status, onboarding/MFA state, and base quota limits.

Lifecycle semantics:

- `suspended`: reversible manager action;
- `locked`: temporary security/auth-abuse state where used;
- `disabled`: stronger security/platform state;
- manager suspension/reactivation/delete are explicit and scoped;
- reactivation currently forces password-change onboarding and clears prior MFA trust;
- hard delete removes owner content/personal assets/auth state/key metadata through current cascades/cleanup;
- system-admin accounts are protected by self/last-active-admin rules.

The earlier “planned account-administration clarification” is implemented and must not remain described as future work.

### Authentication support

Current tables/services cover:

- account requests, including partial uniqueness for one pending normalized email/team-name pair;
- opaque hashed sessions with auth level/lifecycle;
- trusted devices;
- encrypted TOTP methods;
- hashed recovery codes;
- hashed single-use activation/reset/recovery email tokens;
- user-owned OIDC identities, unique by issuer/subject and by user/provider slot;
- short-lived OIDC authorization requests containing a provider key, hashed state and PKCE-verifier values, plus link-only user/session bindings;
- security audit metadata.

OIDC access, refresh, ID tokens, and raw subject claims are not persisted. The subject lookup uses a versioned, issuer-bound HMAC-SHA-256 digest with a dedicated deployment secret. Expired authorization requests are removed when a new flow starts; a callback consumes its row once. User deletion cascades linked identities and outstanding link requests.

Exact names/columns are defined by current models/migrations, not this summary.

## Encryption metadata

Per-user key metadata stores wrapped DEK and key/version/status information. PostgreSQL never stores plaintext DEKs.

- Password/MFA/account recovery preserves the DEK.
- Content encryption uses owner/table/field/record-bound associated data.
- Vault/key failure fails closed.
- PostgreSQL and Vault form one recoverable set.
- User/content hard deletion removes or durably cleans key material according to service rules.

See [security.md](security.md) and [dek-kek-production-plan.md](dek-kek-production-plan.md).

## Transcript and ingestion persistence

The transcript root records owner/team/title/status/ingestion mode/retention/timestamps and encrypted current text.

Persisted ingestion modes:

- `whole_file`;
- `live_chunked`.

Ingestion jobs store metadata such as kind/status/sequence/config snapshot/source byte-duration/safe error/time fields and encrypted result text. Whole-file retry source audio is referenced through bounded Vault storage rather than a PostgreSQL audio blob. `source_audio_expires_at` records the fixed deadline set at the original write; `source_audio_expired_at` records enforcement. A database check requires every live source reference/blob to have a deadline.

Creation/retry uses transactional durable task-dispatch metadata. Provider-attempt/quota reservation, source-audio cleanup, job claim/idempotency, and transcript reconciliation are service-layer workflows backed by explicit rows/constraints.

## Working note and dictation

One living Working note per transcript stores mode and encrypted freeform/structured content. Its transcript root holds a non-negative monotonic revision and only the UUID of the latest accepted revision-aware operation. Existing timestamped notes are backfilled to revision 1; empty roots start at 0. Saves, clears, and legacy structured-context writes increment the revision under the existing source-writer lock; clears never reset it. The latest operation UUID is bounded replay metadata, not a content history or digest. Exact replay checks compare normalized request content with the current decrypted owner note; no plaintext receipt or content hash is stored. Mode locks after first non-empty save and unlocks when cleared. Both fields follow transcript-root retention/deletion, and note content remains within the owner's established encryption boundary.

Post-consultation dictation persists transcript-owned aggregate metadata, immutable segment sources, and encrypted combined/edited text. An intentionally empty edited combined value suppresses segment fallback.

Both remain distinct generation sources and follow transcript-root deletion/retention.

## Redaction and PII

Version-linked redaction runs store encrypted redacted output and encrypted entity originals. Manual PII uses owner-scoped keyed duplicate detection and encrypted original values.

Admin/leader metadata authority never grants reveal access. Owner reveal is an explicit protected action. Redaction/PII lifecycle follows the transcript root/version contracts.

## Generated documents

Generated documents persist owner/team/transcript/provider/template/action metadata, lifecycle status, encrypted request/source/output/edit/debug fields, usage/duration/error-safe metadata, and optional sections.

Template-note regeneration creates a new immutable generated-document child. `parent_generated_document_id`, `regeneration_lineage_id`, and positive `regeneration_revision_no` preserve its ancestry; a unique lineage/revision pair prevents duplicates and a partial unique lineage index permits one active revision only. The child retains encrypted copies of the latest clinician-edited output and new steering, while reusing the source document's frozen generation snapshots. Split topic membership is now many-to-one so a confirmed topic may retain several immutable revisions. Split revisions use only the confirmed batch/topic snapshots and retain the generic stored title `Consultation split note`; owner-only response projection may reveal the topic name.

The split schema uses nullable `consultation_split_batch_topic_id` and `consultation_split_topic_uuid` membership fields. Their composite foreign key proves that a split child belongs to its confirmed batch topic while retaining the stable topic UUID across batches. Deleting a generated child does not delete the batch or topic. Split topic titles, plans, source/template/PII snapshots, proposals, requests, responses, and recoverable outputs use encrypted text fields.

The persistence service derives each split row's owner, team, transcript, and retention deadline from the active transcript or a checked parent. It validates denormalized ancestry before decrypting. Split source fingerprints are canonical lowercase SHA-256 digests. A batch references its analysis with `RESTRICT`, so deleting an analysis cannot erase confirmed provenance; direct transcript foreign keys remain the deletion root.

`consultation_split_intents` is the owner-scoped root for one logical split Generate request. It stores owner/team/transcript identity, a UUID idempotency key unique per owner, the transcript retention deadline, and an owner-DEK encrypted JSON selected-template/version and ordinary-generation snapshot. It deliberately has no live template/version foreign key or plaintext source, prompt, template, or configuration field. The service-only atomic start commits a new intent with any new reusable analysis, execution, provider-attempt reservation, and deterministic outbox row in one transaction; it publishes only after that commit. The same transaction creates a second deterministic outbox dispatch for `openscribe.process_consultation_split_intent`, so accepted work progresses after the browser switches consultations or closes. Same-key replays reuse the original intent only while the retained transcript and linked analysis remain available with matching owner/team/transcript/retention ancestry; deliberate different keys may share the same current analysis and dispatch work. Its nullable analysis link uses `SET NULL`: an independently removed analysis does not erase the idempotency record or its selected-at-submit snapshot, while direct transcript cascade remains the deletion root.

The intent progress task waits and retries with bounded backoff while its analysis is queued or processing. At terminal analysis it idempotently consumes unmarked `not_required` intents through the existing one-note service, or initializes/reuses the exact intent-bound draft for `ready` and marked `not_required` results. Draft initialization creates no document or provider attempt. Duplicate delivery is safe through the existing source and intent locks, unique draft-per-analysis constraint, and consumed intent state. Failed or stale analyses and unsafe source/scope state terminalize the intent with only a bounded safe `error_code` and `completed_at`; exception text and content never enter task payloads or metadata. The worker rechecks owner eligibility, root retention, analysis ancestry, and source freshness, but does not reapply a later preference/deployment gate to work already accepted. Expired roots stop progress before physical deletion; transcript deletion removes the intent and its outbox metadata using existing cleanup. Publication failure uses the existing outbox retry and quota-lifecycle rearm path while the root remains valid. The worker has no new Beat schedule.

Where current preference/deployment gates permit split workspace state, its read projection exposes only the matching analysis's pending/failed intent ID, analysis ID, status, server-snapshotted manual-review flag, and safe error code. Existing gates still govern projection and explicit review/confirmation after a preference change; the accepted server task does not widen route access. Restoration does not create intents/drafts, save content, open review, or confirm work. Migration `a8b9c0d1e2f4` appends the dispatch enum labels and failed intent status, adds nullable `error_code` and `completed_at`, and constrains error-code length. PostgreSQL enum labels remain append-only on downgrade.

The one-note consume service locks the canonical owner, transcript, and intent scope, validates analysis and retention ancestry, and compares current clinical source state with the encrypted saved analysis state. Candidate-template metadata does not make that comparison stale. It decrypts and validates the submitted snapshot, requires the live template parent to remain active and accessible, and uses the saved version, prompt, structured sections, and options rather than a later revision. It flushes one ordinary document, quota reservation, provider attempt, and deterministic outbox row in one transaction, marks the intent `bypassed`, binds the document, commits, then tries publication. It does not resolve credentials or call a provider. A failed publish leaves the pending outbox for retry; a pre-commit failure rolls back all new rows. `bypassed` remains consumed if its child document is deleted.

Split-draft confirmation locks the owner, transcript, dictations, intent, analysis, and draft parent. It reads selected references under that parent lock, then locks the exact template parents and versions in UUID order before the draft topics. This matches template deletion and replacement while preventing a concurrent draft edit from changing selected references. Confirmation requires an active current draft with two to six separate-note topics, exactly one primary, and an eligible selected LLM config/model. After checking source freshness, it snapshots the current transcript draft with `allow_empty=True` and `mark_transcript_ready=False`, then binds that version to the immutable batch. Source-only work therefore has a materialization version without changing the analysis's null version/redaction links. Historical batches may have no materialization version for migration compatibility; queued materialization rejects a missing or wrong-root binding. The version link uses `SET NULL`, so deleting an individual transcript version cannot delete the split tree; deleting the transcript root still cascades through its direct transcript link.

Confirmation creates the immutable batch, topics, pending outcomes, encrypted canonical request, write-once provider snapshot, generation execution, reservation, and deterministic outbox row, then marks the draft and intent `confirmed` in the same transaction. Queue-construction failure rolls the transaction back. `consultation_split_batches.intent_id` is nullable for pre-confirmation data and unique when present. A same-intent replay returns the existing batch before timestamp or source checks. Validated outcomes link to their accepting execution through nullable `accepted_execution_id` (`SET NULL` on execution deletion), with an index for provenance queries. The `validated` PostgreSQL enum label is append-only; downgrade removes only the link schema. Automatic recovery runs at most once after a durable parsed response and reuses the initial provider snapshot. Explicit retry resolves the current provider and receives a new quota reservation and outbox execution. Keep Available is idempotent and database-only; the batch lock prevents concurrent recovery from creating duplicate children. Verification is implemented; only deployment-like rollout checks remain.

Historical Slice 3 foundation (superseded): every split analysis, generation, or verification execution received one reserved token attempt and one deterministic outbox row in the caller's transaction. Their source was the execution UUID; each retry created another UUID and attempt number under its parent. The attempt FK was unique and could not coexist with document or ingestion-job references. Usage events could link to an execution, but Slice 3 emitted none; a partial unique index permitted at most one completed usage event per execution. Dispatch delivery only validated queued metadata; it did not submit an attempt, change execution state, call a provider, or read encrypted content. Quota expiry, failed publishing, transcript expiry, and owner deletion terminalized attempts and removed split outbox metadata before the transcript cascade cleared nullable execution links. Team deletion retained the established provider-telemetry behaviour: it deleted its team-scoped attempt and usage rows. At that historical stage, partial recovery, clinician retry, verification, and rollout evidence had not yet been implemented; current behavior is described above and in [consultation-splitting-preference.md](consultation-splitting-preference.md).

Current bundled verification is an optional, separate split execution with its own provider attempt and deterministic outbox task. It is submitted once and never retried. Its recoverable provider response and any corrected structured output remain owner-encrypted; the accepted generation output is never replaced. The runtime rechecks the saved provider configuration identity, dispatch state, source retention, and attempt deadline before and after the provider call, so a late response cannot revive expired work. The batch stores only safe verification status, bounded reason, completion time, and correction count. Failure is fail-open after correct quota settlement: original validated outputs still materialize as clinician-review drafts.

The split-execution LLM-config reference is nullable only for passive rows created before production queueing was available. The production queue requires a real config in the transcript's team. A queued or processing execution blocks deletion of that config; a terminal execution does not. Config deletion clears the terminal FK but leaves its encrypted, non-secret provider snapshot. Split rows never hold a Vault reference or credential.

- Every generation creates a new row.
- Existing result remains after originating reusable asset deletion because required snapshots are retained and source FK can be cleared.
- Edits use optimistic concurrency.
- Structured output uses fixed EMIS keys.
- Follow-ups/Quick Actions are generated-document variants, not separate content-authority models.
- Checker metadata is non-content; debug content is encrypted owner-only/local-gated.

## Reusable assets

Current root/version patterns support platform defaults, team assets, and personal assets with normalized uniqueness and active-version invariants.

- Normal users own personal assets.
- Leaders manage Team Templates/Quick Actions in their own team.
- Smart Phrases are personal only.
- Import/export transfers portable latest-version content, not authority/version/history.
- Deletion is hard delete subject to generated-document snapshot/reference handling.

No watcher/sharing layer is implemented.

## Provider persistence

Current provider domains are explicit rather than one generic table:

- STT configs/drafts/selections;
- LLM configs/drafts/selections/user preferences/hallucination selection;
- de-identification providers/assignments/selections;
- clinical NLP selection;
- provider usage/attempt/quota metadata;
- durable retired-secret cleanup.

Provider rows store safe metadata/reference/fingerprint/status only. Draft credential inheritance copies to a draft-owned unique Vault path; it does not alias the active root reference.

Queued work snapshots execution metadata so later config/policy edits do not mutate existing work.

## Quotas, usage, outbox, and audit

### Quotas/attempts

User base limits plus grants/reservations/attempts provide authoritative token/audio accounting. `NULL` base means unlimited; `0` means no base allowance; positive grants can enable a zero-base window. Calendar windows and activation/reset semantics are enforced by current services. Explicit LLM timeouts and submitted LLM attempts still unresolved at their durable deadline settle with zero units under the `timeout_waived` basis; these attempts contribute no quota or reported token/cost usage, though failure and transport metadata remain for operations. Other unknown submitted failures remain conservative, successful primary/backup/checker attempts settle independently, and STT accounting is unchanged. Historical attempts are retro-waived only where a final timeout transport event or canonical timeout marker proves the outcome; unproven unknowns retain their original settlement.

### Durable task dispatch

Business row + deterministic task-dispatch outbox creation is transactional. Immediate broker publish is attempted after commit; Beat checks pending rows every 10 seconds for first delivery after a missed fast path, automatic future-due ingestion retries, or recovery after failed publication. An eligible row normally waits at most one sweep interval (previously 1 second); failed immediate publication retains its minimum 10-second backoff before the sweep can retry. Publication uses database-backed claims, deterministic task IDs, duplicate-delivery guards, bounded backoff, and terminal failure after `TASK_OUTBOX_MAX_ATTEMPTS`.

### Usage

Usage events/jobs/generated-document metadata provide aggregate reporting without storing content. Reporting telemetry is distinct from quota authority/reset windows. LLM timeout events remain visible as failures and transport-health observations but carry no reportable token or estimated-cost values. Historical timeout usage is removed only when an event itself has definitive timeout evidence; source-level timeout state alone does not establish which primary, backup, or checker event timed out.

### Security audit

`security_audit_events` stores bounded sanitized metadata. It excludes request bodies, credentials/tokens, transcript/prompt/note/dictation/PII/provider-response content. Login/reset subjects are HMAC digests where recorded.

Ordinary rows expire after six calendar months. `security_audit_event_holds` records a bounded system-administrator approval with owner, reason, review, expiry, renewal count and release metadata. One unreleased hold can exist per event; each approval is limited to 90 days. Active holds must retain an owner, and account deletion is blocked until an owned hold is released or transferred. Event deletion cascades its hold history.

### Operator legal content

`operator_legal_profiles` is a singleton, deployment-global and optional. Fixed-kind legal roots own draft, published and superseded versions containing validated structured JSON blocks. Constraints enforce positive revisions/version numbers, valid state timestamps and one current published version per root. Administrator references use `ON DELETE SET NULL`; legal history does not depend on an administrator account.

Published versions are immutable. Abandoned drafts become deletion candidates after 12 calendar months, superseded versions after six years, and active `legal_document_version_holds` exclude a version from deletion. Deleting an eligible version cascades its released hold history. Current published versions are not deletion candidates.

## External cleanup

Durable cleanup models/services handle:

- temporary transcript source audio;
- retired/orphan provider secrets;
- user/provider/team Vault material where applicable.

Cleanup retries, uses exact references and live-reference guards, and supports compensation when an external write succeeds but the database transaction rolls back.

## Database test requirements

Schema/service changes must test:

- constraints/normalization/uniqueness;
- owner/team/system-admin scope;
- retention and hard-delete cascades;
- encrypted/hashed persistence and fail-closed behavior;
- provider secret versioning/cleanup;
- outbox/attempt/quota concurrency/idempotency;
- migration upgrade/downgrade where supported;
- pure versus rollback-isolated versus real-connection test modes.

See [dbtesting.md](dbtesting.md).

## Change rule

For persistence changes:

1. define the current state and invariant impact;
2. add/modify migrations/models/services/constraints;
3. add focused database/security/lifecycle tests;
4. update the closest operational feature document and README/index when user-visible;
5. do not revive historical table proposals without an explicit new design.

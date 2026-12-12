# MDT mode implementation plan

The agreed workflow is in [CONTEXT.md](../CONTEXT.md#mdt-mode-design). See [the workspace guide](../docs/workspace.md#mdt-meetings) for the current workflow.

## Branch checkpoint

The branch contains host-owned agenda and room access, separate host and guest microphone capture, patient switching and exact text-range assignment, per-patient templates, single-patient and batch generation, draft version review and editing, and patient-bound clipboard text. Patient-source tracking covers late transcription and assignment edits. It marks older versions that used speech moved to a different patient. Older snapshots with no recorded revision report unknown history.

Hosts can now request speaker labels per source and change the preference outside recording. Enabling checks the selected batch provider's eligibility; each capture epoch retains the provider contract frozen at its first receipt. Valid anonymous labels survive result persistence and appear on the host's whole-turn review controls within one receipt's scope. Invalid attribution keeps the canonical text, and previous results are not relabelled. The host can add a source roster choice, map a label within one receipt, and override an individual turn while preserving its original label. These choices are encrypted separately from canonical speech and do not change patient assignment or provider input. Contribution deletion preserves attribution only on surviving original intervals.

The host and admitted guests can now see optional transient speech activity for each microphone, including one shared-source indicator beside its roster. Publishing remains independent of audio uploads. Quiet requires continuing frames; missing frames, stale responses, mute, pause and disconnect make activity unavailable. The activity cache is disabled by default and requires a separate nonpersistent Redis instance with a three-second key lifetime. It stores no activity history. Recording coverage uses separate durable evidence. The dedicated branch workflow runs the MDT, migration and authorization checks with isolated PostgreSQL and Redis services, including actual activity-cache Lua checks on a separate volatile Redis instance.

Capture generations now retain content-free window history and accepted receipt
positions. Lifecycle transitions close the affected windows; lease expiry
keeps its boundary separate from detection time, and backward clock steps stay
explicitly uncertain. Host Stop confirms the actual final accepted receipt
after bounded flush and drain. Completion rejects a stale tail and fences new
intake without stopping already accepted transcription work. Existing meetings
and window-less legacy generations retain unknown coverage history.

Recording-coverage evaluation now authenticates accepted timing evidence,
recomputes conservative boundary envelopes and preserves independent clocks
across reconnects. The host can see current source gaps, unconfirmed capture
and final audio, and pending or failed transcription separately. Each saved
draft exposes only gaps intersecting that patient's discussion before its
immutable snapshot cutoff. Late receipts may reveal an earlier gap; later
unrelated discussion cannot extend the old assessment. Host and admitted-guest
draft views show these warnings while keeping generation and copying available.
Source labels remain encrypted, warning provenance follows the retention root,
and legacy or incomplete evidence stays explicitly unknown.

Contribution deletion now removes exact Unicode selections from encrypted results and superseded assignment payloads, preserves surviving original-coordinate provenance, invalidates the exact private snapshots touched, and queues retained audio cleanup durably. Whole-microphone removal requires the host to affirm that only that participant used it; known additional roster members block that path. Shared or uncertain capture uses host-selected ranges. Whole retained audio parts need a separate scope confirmation. Host and guest drafts show an exact contribution-deletion warning while their saved text remains available.

Provider admission checks cover redaction, generation, internal HTTP retries, repairs, backups and checking; a previously admitted valid response can finish within its original bounds. Receipt fences prevent replay, unsubmitted STT calls and late transcription results from restoring deleted content. Opaque deletion-to-cleanup links keep repeated requests' cleanup status accurate until the existing cleanup worker succeeds. These automated paths still need the deployment and device release checks below.

The remaining release gate is end-to-end verification with two independent
browser sessions, real target devices and the intended Teams configurations.
Measure time to committed text and sample-to-patient boundary accuracy before
clinical use. The automated workflow does not establish those device or
provider measurements.

## Source-change warnings

Each agenda entry has a monotonic source-change counter. Freeze its value on each new snapshot while holding the room lock. Increase it for patients whose assigned text changes in an edit or in the first publication of verified speech. A repeated receipt or an edit that leaves assignments unchanged does not advance it. Preserve the separate version number used by draft review.

When speech moves to a different patient, compare the original half-open range with the saved segments. Mark only the earlier versions that used overlapping speech for another patient. Moving speech to unassigned or confirmed exclusion changes the source counter. Keep the assignment-change mark after a move back so reviewers of the earlier version see the historical correction. Guest lists and detail responses read warning metadata through their existing room authorization and do not decrypt transcript text for this check.

## Recording coverage evidence contract

Recording coverage uses durable capture evidence independently of transient
speech indicators. Keep one content-free window for each source
generation, bound to the same transcript, meeting, source and capture epoch.
Record authorization activation, accepted receipt positions, an authoritative
terminal boundary and its observation time, and explicit finalization outcome.
Activation precedes microphone permission and calibration; it is not evidence
that recording began. Cap windows at 4,096 per meeting and reject further
connection admission explicitly instead of deleting history. Existing meetings
and receipts without this evidence retain an unknown-history marker.

Create and close windows inside the existing canonical lifecycle transactions.
Reconnect replaces the previous generation. Pause, stop, host replacement,
lease expiry, mute, source-owner removal and room closure end availability.
Lease expiry keeps the lease boundary distinct from the later detection time.
Removing a roster member must not close somebody else's shared microphone.
Contribution erasure remains deliberate source removal, separate from recording
loss. All records follow the transcript root's retention and cascades.

After microphone flush and acknowledged chunk drain, the host can confirm the
exact last receipt, sequence, sample end and final frame within the existing
three-second finish deadline. A matching completion is idempotent and fences
later audio; a new receipt makes an older completion stale. Completion cannot
claim that accepted audio has already been transcribed. No accepted audio means
capture was not confirmed. A terminal window without successful completion
retains an unconfirmed-tail warning. The current guest stop path does not
establish clean completion, and this work does not admit uploads or completion
after the room's recording gate closes.

Derive known gaps from accepted receipt spans and their sealed timing evidence,
including discontinuities inside a receipt. A sequence skip alone has no known
duration. Across reconnects, compare independently verified boundary envelopes
without joining the device clocks. The certain uncovered interval starts at
the previous boundary's latest possible time and ends at the next boundary's
earliest possible time. Intersect only that interval with the patient timeline;
unplaceable or merely possible gaps remain host source warnings. Do not infer
a recording gap across an intentional pause, or subtract another microphone's
audio as proof that the missing source was covered. Report pending or failed
transcription separately from recording gaps.

Freeze each draft's coverage evaluation at its immutable snapshot creation
time. Store content-free warning provenance with a stable evidence identity and
an idempotent snapshot/evidence uniqueness boundary. Later evidence may warn an
older snapshot only when the revealed interval intersects that patient's
discussion before its cutoff. Later unrelated discussion must not change an
earlier draft's coverage. Do not turn a currently recording window's normal
unsent tail into a sticky warning. Preserve known historical warnings after a
recap; each regenerated draft receives a new evaluation. Legacy or bounded,
incomplete evaluation remains explicitly unknown. Generation stays available.

Host and admitted-guest draft responses may expose bounded source labels,
warning kinds and conservative interval/confidence metadata. Raw transcript,
audio, private timing payloads and owner diagnostics remain outside guest
responses. Automated checks cover overlap, reconnects, completion races,
uncertain clocks, A → B → A, no-patient intervals, lifecycle boundaries,
targeted late discovery, erasure separation and root cleanup. The device and
Teams release checks remain separate acceptance gates.

## 1. Meeting, agenda and room access

Add a host workspace with a meeting name and date, a patient agenda, participant admission and capture status. The host adds patients individually before or during the meeting. Give participants a separate read-only room view that follows the host's patient selection and lets them browse the agenda and ready drafts. Keep recording, editing, generation and transcript review under the host's account. Keep ordinary consultations and their entry points separate.

Create one host-owned transcript root before saving the agenda or accepting speech. Store room lifecycle, participant identity, capture source identity, agenda entries and patient switches beneath that root. A shared source can have several roster names. Use opaque IDs for relationships. Keep identifiers, labels and clinical content encrypted under the host's key. Store the patient name and optional hospital ID, NHS number and date of birth separately from existing plaintext transcript and document titles. Apply local NHS number format and check-digit validation. The root's server-set expiry and deletion cover room data, source data, assignments and drafts.

Use a high-entropy expiring invitation to enter the waiting room and a revocable, meeting-scoped participant credential after host approval. Show a notice beside Admit that approved guests can read identifiers and draft versions for every patient, including later additions. A separate confirmation is unnecessary. Check membership, expiry and host mute at the relevant server boundaries, including long-lived connections. A kicked guest needs fresh approval. An admitted participant can reconnect using the valid credential in the same browser. A different device must return to the waiting room and get fresh approval. A display name alone cannot restore an earlier admission. Closing the meeting immediately disconnects all participants and revokes their access. The server also closes the room after 30 minutes without a connected host. Closure is final for guest access in the MVP, whether triggered by the host or by timeout. The host retains access to the saved meeting until it expires. Transcript expiry revokes access regardless of room state. Return only the agenda, current patient and ready patient drafts through a dedicated room service. Existing owner-only APIs and permissions remain intact. Keep invitation secrets, identifiers and content out of operational metadata.

### Recovery after a host disconnect

The meeting state belongs to the server. Save agenda entries, patient switches and control changes as they are accepted. Keep received audio and committed transcript progress per source. A disconnected host can sign back in on another device and reopen the same meeting using the same account. Reacquire the host controls on the new connection and revoke the old control connection so there is only one active controller. Reopening the room preserves its existing transcript root and expiry. Assigning control to a different account would require a separate ownership and access design.

Distinguish an open idle room, recording, capture paused, an open room after recording stops, and a closed room. Track host connection separately from room state. Pause every capture source as soon as the server detects a host disconnect. Show everyone that recording is paused. Use a control heartbeat to detect silent connection failures. Keep agenda and read-only draft review available while the room is open. On reconnect, restore the room and each source's last acknowledged position. Synchronise rejoined sources against the meeting timeline before accepting new audio. The host explicitly resumes recording. Keep mute restrictions in force and exclude audio from the paused interval, including anything held in pre-roll buffers. The team can recap any relevant discussion after recording resumes.

Build on [the current live acknowledgement distinction](../docs/live_stt.md) between receipt and a committed transcript checkpoint. Recover whatever is already committed or safely recoverable on the server. A browser crash can lose audio that has not reached the server. Show missing audio and uncertain coverage. Test same-account reconnect, conflicting host tabs, stale control messages, host heartbeat expiry, capture resume, 30-minute automatic closure and immediate guest disconnection on manual closure, late audio and root expiry during recovery.

## 2. Capture, clocks and per-source diarisation

Prototype server-relayed streaming and short, independently acknowledged uploads against synthetic two-device recordings. The launch path must deliver final text while the meeting continues. [Telehealth staging](../app/services/telehealth_capture.py) provides bounded input validation and recovery patterns, but queues its capture at Stop. [Live streaming](../app/services/transcript_streaming.py) provides durable checkpoints, sample-based accounting and encrypted final text for a single source. Evaluate compatibility before choosing a transport. No remote audio relay or Teams media integration is needed for the MVP.

Use a server-owned meeting timeline with per-source sample positions and reconnect epochs. Measure device clock offset and drift and retain timing confidence. Use idempotent source sequence numbers and record gaps explicitly. Test reconnection and late final results so neither changes the original recording time or silently duplicates speech. Self-mute stops the local stream. Offer microphone on or off when joining, with no separate readiness step. Capture begins only after admission and while the host is recording, subject to the participant's choice and any host mute. Respect the local choice when starting, resuming or reconnecting. Host mute also blocks acceptance on the server. Clear muted buffers before the participant resumes.

Freeze the requested diarisation setting per source at capture start and check it against [provider eligibility](../docs/stt-config.md). Label shared-mic turns by room and optionally anonymous speaker within that source's continuity scope. A roster name does not establish who spoke. Let the host map an anonymous speaker to an attendee listed on that source. Apply the mapping to all matching turns in the same speaker identity scope, including earlier turns. Keep the original source and diarisation label available for provenance. Require a fresh mapping when the backend establishes a new scope. Allow a host-assigned speaker on an individual turn to take precedence over the mapping. Preserve the original diarisation label and leave the assignments of other turns unchanged. Keep basic source labelling available if diarisation is unsupported or unusable.

## 3. Patient assignment and generation

Use patient switches as timestamped events. Reopening a patient adds an interval for the same agenda entry. Record **No patient selected** as a deliberate live timeline state. Continue capture and keep speech from that interval out of patient generation unless the host later assigns it. Show this interval separately from turns with ambiguous timing, so intentional housekeeping does not inflate the needs-assignment count. Assign reliably timed turns provisionally. Use the active patient at the time the speech was captured, regardless of when transcription arrives or when the host generates a draft. Keep ambiguous, crossing and untimed turns in Needs assignment. The host can select up to whole turns or down to character ranges, move only the selected text, and see the result in the patient view. Tie range edits to a saved revision and reject stale offsets. Preserve source provenance and use the same canonical text through redaction. Let the host mark selected turns or exact text ranges as **Not patient-related** and undo that decision. Preserve the speech in the host transcript, exclude it from every patient generation snapshot, and flag affected drafts when their source changes. Keep confirmed exclusions visible separately from text still awaiting assignment.

While recording with a patient selected, keep the host's working view and patient actions on that patient. A change to another active patient is an explicit discussion switch. Allow the host to work across entries when recording is paused or stopped, or when **No patient selected** is active. Require one of those states for **Generate all**. Enforce patient-action eligibility on the server using the current room state. Jobs already queued retain their patient snapshots. Participants can still browse available drafts in their read-only review view.

Follow-up: the host can request **Suggest exclusions** for a selected patient discussion. The LLM flags candidate ranges for **Not patient-related**. Leave the current assignment in effect until the host accepts a suggestion. Send only the saved selection with fail-closed redaction and existing provider controls, and bind the suggestions to that source revision. Keep this request separate from patient-note generation. Manual exclusion remains available throughout review.

Generate each patient draft from a saved patient-only snapshot, even while other discussion continues. Snapshot the assigned text available when the host clicks Generate or Generate all. Continue processing pending speech separately. Flag a draft when late text changes its patient source. Exclude unassigned text, any other patient's text and agenda demographics from the provider payload. Reuse the existing generation worker, quota and outbox boundaries and validation. Show queued, failed and ready items independently. Generate all queues separate jobs for eligible patients. Let the host set an existing template as the meeting default and override it for any patient. Bind the effective choice when queuing each job, including Generate all. Ready outputs become visible to admitted participants automatically. Let participants browse the completed generation versions for each patient. Indicate which version is latest and show source and participant warnings on the versions they affect. Allow drafts from available speech when a source has a recording gap. Show known patient-relevant coverage gaps by source to the host and admitted reviewers. Changes to a patient's source, including a recap after reconnection, flag the draft. When the host moves speech that a draft used to another patient, show a **Patient assignment changed** warning to the host and room reviewers. Preserve draft visibility and the host's **Copy note** action. Regeneration remains explicit. Stop recording keeps the room open. Close meeting ends guest access while preserving host access until expiry.

Before implementing contribution deletion, design how to remove captured material from the meeting transcript and future generation inputs while preserving completed drafts with warnings. A draft already generating when the host deletes the contribution may still complete and appear with the warning. Define the allowed lifetime of any in-flight source snapshot, when cleanup completes, and how late results are prevented from restoring source material or making it available for a new job. Ordinary source edits preserve immutable snapshots and generated documents reference a saved transcript version. Validate that the chosen MDT provenance model can meet both requirements. For a roster member on a shared mic, let the host select the turns to delete. Speaker mapping can help locate turns, but deletion needs a host selection because diarisation and names can be wrong. If audio is retained and overlaps a selected turn, deletion removes the affected audio interval. Show each host a warning the first time this can also remove another person's voice from the audio. Preserve independently attributed transcript text outside the selected contribution.

Compose the clipboard text with the patient identity header from saved agenda fields and the draft text. Keep the identity header out of provider inputs. Test that the clipboard uses the active draft's agenda entry even after navigation, a patient switch or a stale response. For initial team review, use live discussion with edits made by the host. Flag likely duplicates by matching identifiers and leave the resolution to the host.

Show an explicit recording state and transient speech activity beside each participant's microphone source. Show shared-microphone activity once at source level alongside its roster. Clear stale indicators on mute, pause or disconnect. Keep activity out of stored clinical and operational records.

## 4. Implementation milestones

Run a Sol review after each bounded Luna implementation slice. Keep incomplete slices inaccessible from the consultation workspace. Apply schema changes through head-relative Alembic migrations; preserve existing records and the existing authorization defaults. Treat the checks listed below as milestone acceptance criteria.

### 1. Host-owned persistence

- Add the room and agenda schema alongside the transcript root and register its models with the normal metadata. Use a root discriminator that defaults to ordinary consultation for existing roots. Create the root, room and initial state atomically via the existing transcript creation and user-content encryption services.
- A room has exactly one root, and agenda rows belong to that room. Add the active-patient pointer and same-room constraint with the timeline milestone that first uses them. Apply owner and retention checks before reading encrypted fields. Exclude room roots from ordinary consultation reuse, lists and generic source-writing endpoints. Keep the root metadata free of patient data.
- Verify transactional rollback, same-owner access, cross-owner and system-admin denial, expired roots before physical cleanup, root cascade, encrypted patient fields, local NHS validation and unchanged consultation creation.

### 2. Admission and room control

- Use a separate MDT access service, router and browser surfaces. Keep host endpoints behind the established full-context and CSRF dependencies. Add a room-specific guest authorization contract and a field allowlist. Never serialize the ordinary generated-document response to guests.
- Exchange a short-lived invitation secret from the URL fragment in a POST. Store a keyed digest with an opaque lookup ID. Issue separate waiting and admitted browser credentials. Use scope-limited secure, HttpOnly, SameSite cookies with CSRF and origin checks; apply existing rate limits. Rotate credentials when a waiting browser redeems admission and revoke them on leave, kick, closure or expiry. An interruption preserves a valid same-browser admission. Revocation and expiry apply to every read or send and across server workers.
- Persist one active host-controller epoch and heartbeat lease. Fail closed once the lease expires, pause capture and exclude buffers from that interval. Enforce timeout closure on access even if cleanup runs late. A fresh host controller fences the old one. Derive authority from the canonical root, since an account move can change its team. Fence guest admission and recording against account removal and team transfer. Integrate active capture with the existing account-move guard and use the established authorization lifecycle for any room already open during a change.
- Verify invite expiry, wrong room or role, waiting-room isolation, cross-owner and cross-guest denial, CSRF, cookie isolation, same-browser reconnect, fresh device admission, cross-worker revocation, conflicting host tabs and closure. Update the API route manifest and authorization audit for any new versioned route, including the guest principal.

### 3. Transport and source processing

- Prototype server-relayed streaming and short independently acknowledged uploads using synthetic overlapping recordings across two clients. Measure first committed text during ongoing capture and capture-to-timeline accuracy before choosing a transport. Check provider eligibility and per-source diarisation; validate intended Teams, browser and device combinations before a clinical rollout.
- Introduce dedicated source and capture-epoch records. The ordinary stream blocker and open-stream uniqueness constraint are intentional. The existing live ingestion worker also writes into one ordinary root draft. Reuse the provider adapter, accounting, encrypted audio staging and durable dispatch services behind an MDT boundary that records source receipts and immutable completed turns separately.
- Bind audio acceptance and worker commit to room, source, epoch, mute and removal state. Permit previously accepted audio to finish under its capture-time interval; reject audio from the paused or muted interval and reject obsolete epochs. Keep transport receipts separate from committed text. Freeze provider choices, cap buffers and source concurrency, and detect duplicate/replayed or conflicting chunks. Derive patient timing only from a reliable mapping to the common meeting clock.
- Verify overlap without invented speaker identity, timing drift, duplicate and conflicting chunks, live text, gap reporting, reconnect, buffer hygiene, mute and pause races, removal, expiry and content-free operational events. Use synthetic input and mocked providers in automated checks.

### 4. Patient assignment and transcript review

- Store immutable canonical source turns and versioned non-overlapping ranges in a single coordinate system. Convert browser selections to canonical character boundaries and reject stale revisions or invalid Unicode boundaries. Serialize patient switches and use capture time for late arrivals. Validate the active patient against the room in both the service and a same-room database constraint. Distinguish assigned text, intentional no-patient intervals, ambiguous assignments and host-confirmed exclusions.
- Bind diarisation labels to a source continuity scope. A host mapping updates matching turns within that scope; a turn override takes precedence. Keep original source attribution for review and deletion.
- Track patient revisions and contributing range identities to drive targeted warnings. Enforce active-patient restrictions on the server; use the current room state to reject concurrent or stale actions. Verify A → B → A, cross-switch turns, manual movement, exclusion, undo, late results, independent patient revisions, Unicode selection, mapping overrides and conflicting updates.

### 5. Patient snapshots and draft generation

- Add a dedicated immutable patient snapshot. Keep content-free provenance separate from the owner-encrypted private source payload so a completed draft can survive source deletion. Audit all generated-document source lookups before allowing MDT documents. Enforce an exclusive ordinary transcript-version or MDT snapshot reference, with database constraints tying either reference to the document's own root. Keep ordinary workspace types and stream barriers intact.
- Resolve the active patient, exact saved source revision, selected template version and permitted control state atomically at click time. Bind the redaction result and substitution map to the exact patient snapshot. Verify the dispatched payload contains only the selected patient's text plus the established generation configuration. Omit agenda identities and other patients' material. Reuse durable quota reservations, task claims and validation downstream of the explicit source selection.
- Keep guest-visible version status and warnings separate from private requests, redaction/debug content and owner history. At copy time, build the patient identity header from the draft's agenda entry. Bind the copy operation to that draft and patient so a navigation race cannot substitute another patient's identity.
- Verify durable dispatch and duplicate delivery, snapshot and template stability, patient isolation at the provider boundary including retries, retention in flight, editable output, versioned review, copy identity, warning scopes and preservation of existing generation behaviors.

### 6. Contribution deletion

#### Transaction and provider admission contract

Use the existing submitted-attempt commit as the generation admission boundary.
Deletion takes the canonical owner, root and meeting locks and then the affected
source, result, snapshot, document and attempt locks. It must not acquire the
generation-preparation advisory lock, which spans provider I/O. Source erasure
must be able to commit while an admitted provider call is running.

Keep snapshot headers and original-coordinate segment provenance. Mark exactly
the snapshots intersecting the selected original ranges, remove their private
payloads, and preserve completed drafts. Cancel queued, unsubmitted work through
the existing quota and outbox services. A live submitted call keeps only its
existing worker-memory request and restoration data. It may publish a validated
draft with the warning; it cannot start a retry, repair, backup, or new checker
call after deletion. An already-submitted checker may finish. A newly skipped
check must remain visibly skipped. Worker replacement cannot reconstruct erased
input. Do not extend the existing 150-second attempt deadline or 90-second
execution bound; MDT execution is also bounded by root expiry.

Transient redaction has a separate content-free admission recorded on the
queued document under the same owner/root locks. The admitted preparation has
at most 20 seconds, bounded further by root expiry and reservation validity.
Deletion can cancel generation during that call; the post-redaction source
check must discard its result. No worker may reconstruct or resume input from
the admission marker. HTTP retries inside one submitted generation attempt
also require a fresh warning check and content-free admission commit under the
root lock. These markers contain only IDs, ordinals and timestamps. They grant
no extra attempt lifetime and are not source snapshots.

Erased results use an owner-encrypted version-2 turn payload with explicit live
Unicode spans and the original text length. The durable erased-range rows remain
the source of truth for original coordinates. Preserve version-1 reads for
untouched results. New snapshots split at every erased gap and store original
coordinates. Reading an unaffected snapshot resolves its original interval to
the surviving live text, so deleting earlier text does not invalidate it.
Warned snapshots become unreadable before any private payload is decrypted.

- Design this before finalizing the capture and draft schema. Serialize the deletion boundary with audio acceptance, dispatch and result publication. Fence future generation from removed source, including retries that would reconstruct it. Keep completed drafts and allow already-running generation to publish with the agreed warning. Define the dispatch boundary for this exception, the maximum lifetime and scope of private copies needed to complete an in-flight attempt, and behavior after worker failure before coding the flow.
- Account for retained audio and recovery copies, immutable source and assignment history, patient snapshots, redaction maps, request/debug payloads and opt-in traces. Either make optional trace capture deletion-aware for MDT or exclude it from the initial MDT path. Use durable cleanup for external audio references after the owning database mutation commits. Preserve other speakers' independently attributed text when overlapping retained audio is deleted.
- Verify partial and shared-source deletion, warnings on affected versions, result replays, cancellation and quota settlement at the dispatch boundary, worker crashes, retry fences, durable external cleanup, and root expiry during deletion. Document exactly what the action removes and the states in which cleanup is pending.

Implement contribution deletion in this order.

1. Store an idempotent deletion operation, source or receipt fences, original-coordinate erased ranges and draft warning markers under the meeting root. Keep-only removal revokes entry without a transcript mutation. Whole-source deletion applies to an exclusive microphone. For someone sharing a microphone, require host-selected turns or ranges and warn about overlapping audio before confirmation.
2. Remove selected speech from both encrypted result representations and from any touched private snapshot or superseded assignment payload. Preserve original half-open coordinates for surviving spans and historical provenance. Use current result revisions for edits and translate surviving ranges to the current visible text. Derive warning scope by intersecting each selected range with the saved snapshot's original segments before erasure. Keep completed drafts unchanged and make affected versions show the warning.
3. Serialize deletion against intake, worker claim and result publication. Cancel attempts that have yet to submit through existing quota and dispatch services. Allow an outbound call admitted before deletion to publish its validated draft with a warning before the existing attempt and root deadlines. Erase the private inputs at deletion commit. Prevent replay, repair, backup, checking and other new provider calls from using erased input. Keep any response and restoration data needed for that attempt only in its running worker.
4. Make erased speech unavailable at commit and hand external audio cleanup to the durable cleanup worker. When retained audio overlaps independently spoken turns on a shared source, show the actual affected interval. If the requested range has uncertain timing, require explicit confirmation of a wider retained part before erasing its audio. Preserve independently attributed text outside the selected contribution.

Verify competing capture and provider transactions with separate committed sessions. Cover removal without deletion, partial shared-source deletion, exact per-version warnings, replay rejection, worker death, and durable external cleanup. Backup copies and provider-side copies follow their existing lifecycle.

### 7. End-to-end integration and release verification

- Complete the host and room interface, including agenda focus, capture and mute states, labelled sources, live draft history, clipboard identity and explicit meeting closure. Test two independent browser sessions with synthetic audio and providers through admission, recording, switching, generation, reconnect, deletion and closure.
- Update maintained documentation for API, capture, provider configuration, privacy, operations and testing with each applicable change. Run focused tests in the project virtual environment with the required test settings. Run the authorization audit separately from pytest because it shares PostgreSQL and Redis. Validate migrations, operational docs and existing consultation paths before enabling access.
- Resolve recording acknowledgement for a shared physical room, including late arrivals, and verify the target devices and provider combinations before using clinical audio. Any later feature that sends a selected excerpt for exclusion suggestions gets its own patient-scope, redaction and no-automatic-change checks.

## Post-MVP feature backlog

- [ ] Bulk patient agenda import with a preview and per-row validation. Decide supported formats when this feature is planned.
- [ ] Customised sections for MDT drafts. Define the editing workflow and reconcile it with existing template and structured-output contracts before implementation.
- [ ] Reopen a closed MDT room for guest review. Require an explicit host action, a fresh invitation and new guest admission.

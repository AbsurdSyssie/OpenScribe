# OpenScribe Context

This file provides compact domain context for contributors. Operational contracts live in [`docs/README.md`](docs/README.md), especially [`docs/transcript-capture.md`](docs/transcript-capture.md), [`docs/api.md`](docs/api.md), and [`docs/security.md`](docs/security.md).

## Core content boundary

Transcript, working-note, post-consultation dictation, generated-document, redaction, and PII content belongs to one normal user and remains owner-only. Team-leader or system-administrator metadata/configuration authority never grants content readability. System-administrator accounts do not own transcripts.

The transcript root owns retention and deletion. Team retention is snapshotted from server-owned policy, and expired roots are unavailable before asynchronous cleanup.

Designated owner content is encrypted before PostgreSQL persistence under the owner's DEK; Vault Transit wraps DEKs under the deployment KEK.

## MDT mode design

**MDT meeting** is the session in which a multidisciplinary team discusses one or more patients.

All patient material in OpenScribe, including the meeting transcript and patient-specific drafts, follows the meeting transcript root's retention and deletion lifecycle. Clinicians copy reviewed notes into the patient record. Patient material has no separate retention clock in OpenScribe.

An **MDT participant** is someone the host admits to contribute microphone audio to a meeting. A participant may join without an OpenScribe account. Joining requires a high-entropy reusable invitation, a six-digit PIN by default, a meeting role and explicit host admission after the meeting is opened. Before opening, guests can prepare their microphone and wait but receive no agenda, drafts or capture authorization. Invitation links are revocable and browser-bound participant credentials are issued only after approval. The host can rename the optional participant name and remove their room access. Removal immediately revokes upload and reconnect access; returning requires fresh host approval. A role label describes attendance and grants no authority. Team role libraries are snapshotted into each meeting; meeting-only roles and local host-microphone attendees keep stable meeting identities. Team changes do not rename past meeting roles or speakers. Admitted participants can read the full meeting agenda, including patient identifiers entered by the host, and see which patient is currently being discussed. The admission view shows the host that the guest will be able to see identifiers and draft versions for all agenda patients, including later additions. Host lease loss suspends guest clinical access until the returning host reviews the roster and explicitly restores it. Agenda access ends when the participant leaves, is removed, or the meeting closes.

The host can remove an MDT participant while keeping their accepted contribution, or remove them and request deletion of their contribution. Participant removal always revokes access. Deletion covers the participant's recorded contribution. On a shared microphone, the host selects the turns to delete. The first time a host deletes a turn with retained overlapping audio, warn that the audio clip may also contain another voice. Preserve the other person's independently attributed transcript text. Speech picked up by another microphone may require separate review.

### MDT note attribution

Patient source snapshots freeze speaker-role spans, optional names, and each contributing audio part's attribution revision with the exact assigned text coordinates. Resolve an identity only through the roster for that source and part; shared microphones and repeated anonymous labels never imply identity across sources. **Role only** is the default generation style; **Role and name** is an explicit meeting choice. Unknown spans stay unidentified and do not block generation. Generation redacts the frozen role/name text with the patient source and keeps identifiers out of provider metadata. Attribution warnings attach to affected drafts and appear before host copy. Correcting attribution leaves older drafts unchanged; a new draft uses the corrected snapshot. The note prompt treats roles and speech as data, distinguishes statements, proposals, collective decisions and explicit action owners, and does not infer responsibility or deadlines. Existing free-form and structured output contracts remain unchanged.

If a removed participant contributed to a patient draft, the draft remains available with a warning, including when the host deletes the contribution. A draft already generating can still appear with that warning. The warning leaves the draft text intact.

The meeting has a name and date and contains its patient agenda. A new meeting starts in **Preparing**. The host can add the agenda and prepare invitations before choosing **Open meeting**. Only this explicit first open starts the meeting and snapshots the current server-owned team retention policy; ordinary page loading and reconnect do not open it or change the deadline. The preparation root must still be unexpired. After opening, the host acquires control deliberately and starts capture only after explicitly selecting a patient.

A **patient agenda entry** is a patient the host intends to discuss in an MDT meeting. The host can preload entries and return to the same entry multiple times while recording. A patient name is sufficient to add an entry, but it is optional; hospital ID, NHS number, and date of birth are also optional. Each entry receives a permanent patient number separate from its reorderable agenda position. These fields are encrypted under the host's key and are readable in the meeting by the host and admitted participants. Where supplied, the NHS number is checked for format and check digit. The agenda is editable during preparation and while capture is idle or paused; active recording locks agenda edits even during general discussion.

A **patient assignment** links meeting transcript text to an agenda entry. The active entry gives clearly timed turns a provisional assignment. Use the patient selected when speech was recorded, even if transcription arrives after a switch. The host can select **No patient selected** during recording. Speech from that interval remains in the meeting transcript and stays out of patient drafts unless the host later assigns it. While recording a patient discussion, the host's patient workspace stays on the patient being discussed. The host can work on other patient entries when recording is paused or stopped, or when **No patient selected** is active. Turns that cross a switch or lack reliable timing need manual assignment and stay out of patient drafts until assigned. After recording, the host can reassign whole turns or exact selections within a turn, down to individual characters. Text outside the selection keeps its assignment. The host can mark selected turns or text as **Not patient-related**. This is a confirmed assignment decision. The text stays in the host's meeting transcript and is excluded from every patient draft until the host assigns it to a patient.

The host can generate patient drafts as the meeting progresses and revisit assignments or drafts at the end. The host can also generate all eligible patient drafts together. The host can set a default template for the meeting and override it for any patient. Each request uses the current saved patient assignment without a separate confirmation step. Generate uses the patient's assigned text saved at the moment the host clicks, without waiting for audio still being transcribed. Unassigned text remains outside the draft source. When a patient's source text changes after generation, the existing draft remains visible and shows that its source has changed. The host decides whether to regenerate. When speech used in a draft is moved to another patient, show a **Patient assignment changed** warning to the host and room reviewers. The draft stays available and the host can still copy it. If one source drops out, the host can generate from available speech. Everyone reviewing the draft can see which source had a recording gap. Per-patient confirmation may be offered later.

**MDT team review** is the discussion in which admitted participants can browse generated outputs by patient and raise issues with the host. Completed patient drafts appear automatically as they become available, including during recording. Admitted participants can browse earlier generated draft versions for each patient while the meeting remains open. The host edits the drafts, and participants have read-only access. The meeting transcript stays host-only. **Finish discussion and review** drains capture and enters review with capture paused; the host can later resume discussion, then explicitly resume recording. When the host closes the meeting, all participants are immediately disconnected and lose room access. The meeting also closes to participants automatically after 30 minutes without a connected host. After closure, the host can still review and copy drafts until the meeting expires. In the initial MDT workflow, a closed meeting cannot be reopened to participants. Room access to drafts is an MDT-specific exception to the owner-only rule for generated documents.

Use one capture device for each shared physical room, and separate devices for remote participants. The meeting roster can list multiple people on one shared microphone. The host can enable diarisation for each source supported by the transcription provider. Shared-microphone turns use the source label and, when available, anonymous speaker labels. The host can map a diarisation label to a roster member on the same source. The mapping applies only within that source's speaker identity scope. The host can override the speaker on an individual turn without changing the source-wide mapping. An admitted participant can mute their own microphone. Participants choose microphone on or off when joining. The room respects that choice when the host starts or resumes recording and when a participant joins an active recording. The host can mute any participant's capture source and can allow it to resume, but only the participant controlling that microphone can unmute it. Muted audio is excluded from capture and cannot be sent on resume.

If the host disconnects during recording, capture pauses across the meeting as soon as the server detects the disconnect. The host returns under the same account to the existing meeting. Participants can rejoin and synchronise their microphones before the host explicitly resumes capture. A participant with valid admission can reconnect from the same browser. A different device goes through the waiting room for fresh host admission. OpenScribe does not backfill audio from the pause.

While recording, participants see that capture is in progress and which unmuted microphone sources show speech activity. On a shared microphone the activity belongs to the room source as a whole.

The host's **Copy note** action puts the patient identity and draft in the clipboard together. The identity header uses the patient's name and available date of birth, hospital ID and NHS number.

## Consultation problem planning language

Use **Problem title** for the short name identifying a problem for a split note. Avoid **Description** as an alias: no separate clinical description is implied.

## Consultation working note

The user-facing label is **Working note**. It is clinician-authored source content used as context for generation and is separate from:

- consultation transcript/STT draft;
- post-consultation dictation;
- generated note output and later generated-note edits.

There is one living working note per transcript.

### Mode and storage

- Mode is `freeform` or `structured` and is nullable until first non-empty save.
- First non-empty save locks the mode.
- Clearing the note immediately removes its living content and unlocks the mode.
- Clearing does not delete transcript text or existing generated documents/snapshots.
- Structured working notes use the EMIS profile and allowed section keys.
- Hidden structured sections persist even when the selected output template displays a narrower set.
- Freeform and structured content are encrypted under the transcript owner's key.
- Working-note state follows transcript-root retention/deletion and has no separate retention clock.

### API and concurrency

Owner-only routes:

- `GET /api/v1/transcripts/{transcript_id}/working-note`
- `PATCH /api/v1/transcripts/{transcript_id}/working-note`
- `DELETE /api/v1/transcripts/{transcript_id}/working-note`

Owner GET/PATCH/workspace projections include a monotonic revision, including for empty notes. Revision-aware PATCH/DELETE requests pair `expected_revision` with a unique `operation_id`; an exact retry of the latest accepted operation is acknowledged once without a second write. Reusing that ID with a changed base, operation type, or normalized content conflicts, and retries superseded by later changes conflict. Legacy clients may continue using `expected_updated_at`, which remains display/compatibility metadata rather than a last-write-wins clock. DELETE stays `204` and returns its acknowledged revision in `X-Working-Note-Revision`. Revision and latest-operation UUID live on the transcript root; no content history, plaintext receipt, or content hash is stored. Empty content is cleared through `DELETE`, not a whitespace-only `PATCH`.

### Generation behavior

Template generation, follow-ups, and Quick Actions all use the saved working note automatically when it is one of the available consultation sources.

- Dirty working-note edits are saved before enqueue.
- Generation may proceed when at least one saved source exists: transcript text, working note, or saved dictation.
- Generation blocks when all saved consultation sources are empty.
- Transcript, working note, and dictation are labelled as distinct sources.
- Working note is redacted before provider dispatch; redaction failure fails closed.
- Quick Actions/follow-ups do not require an existing generated note.
- Generated-note edits never feed back into the working note automatically.

Each generated document stores an encrypted snapshot of the working-note input and mode used for that request. The living working note can change later without altering older snapshots. Normal generated-document detail does not need to expose snapshots unless an explicit owner-only provenance/debug feature does so safely.

### Editor behavior

- The workspace renders Working note as a virtual editor target alongside generated notes.
- Freeform and structured editors use the same save/conflict machinery as generated-note editing but a separate endpoint/payload.
- Generation waits for a successful working-note save.
- Unsaved/failed-save state blocks generation and is protected during target/template changes.
- Each browser attempt freezes its UUID, base revision, request payload, and local edit number in page memory. Uncertain outcomes receive one immediate exact replay; later edits use a fresh UUID after acknowledgement. A true conflict preserves the draft and blocks generation/navigation. Clear resets the editor only after its own acknowledgement.
- After generation, the newest generated note may take focus; Working note remains available.
- Default clinical copy/export actions use generated output, not Working note.
- Freeform Working note supports personal Smart Phrases through the shared editor behavior.

### Privacy

Working-note text must not appear in logs, audit/usage metadata, task payloads, error details, provider diagnostics, or manager/admin views. Safe metadata can include IDs, mode, status, counts, durations, and bounded error codes.

## Post-consultation dictation

Post-consultation dictation is a separate transcript-owned clinician source.

- Preview transcription is transient until explicitly saved.
- Saved audio creates immutable segments plus an editable combined text.
- Edited combined text is authoritative; an intentionally empty edit suppresses dictation influence.
- Dictation is redacted before generation and snapshotted separately from transcript/working note.

## Generated documents

Every generation creates a new owner-only generated document. Queued creation uses a durable task-dispatch outbox and provider quota reservation. The worker resolves credentials before marking the attempt submitted, sends redacted sources, parses/validates output, reidentifies allowed placeholders, encrypts persistence fields, and records only safe metadata.

Generated documents remain drafts requiring clinician review. Existing outputs remain until explicit deletion or transcript-root deletion/retention cleanup.

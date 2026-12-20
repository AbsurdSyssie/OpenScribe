# Multidisciplinary team meetings

In a multidisciplinary team (MDT) meeting, a host records a discussion across several patients and microphones. OpenScribe keeps one host-owned transcript root for the meeting and prepares a separate draft for each patient from the speech assigned to them. A clinician must check each draft against the discussion before using it in a patient record.

For browser instructions, see [Host a meeting](tutorials/mdt-host.md) and [Join as a guest](tutorials/mdt-guest.md). This guide follows the server decisions behind those screens. The [MDT API reference](api.md#mdt-host-room-and-agenda) lists requests, responses and conflicts.

## Room ownership and control

The [host page](../app/static/js/mdt-host.js) opens at `/mdt`. The [host](../app/routes/mdt_host_ui.py) needs a full signed-in session, an active account on an active team and acceptance of the current Scribe Terms. System administrators cannot own meetings. [Room creation](../app/services/mdt_rooms.py) saves the transcript root, meeting and initial invitation together. The transcript ID identifies the ownership and retention boundary. The meeting ID identifies the room within it. Neither ID grants access.

The host's content key protects meeting details, agenda identifiers and clinical content. Team leaders can manage the team role library. Each meeting keeps its own copy. A meeting role describes an attendee and grants no permissions. Team membership and administrative authority give no right to read another owner's meeting.

[Room control](../app/services/mdt_control.py) tracks the meeting phase separately from recording. For example, an open meeting can have permanently stopped recording.

| Host action | Server effect |
| --- | --- |
| Create or view a meeting | A new room starts in preparation with a team-based deadline. Viewing a row leaves the phase unchanged. |
| Open meeting | The first explicit open snapshots the current team retention policy, fixes the root deadline and gives the host control. Capture stays idle. |
| Start recording | The host must acknowledge the current patient selection revision. A successful start creates a capture epoch, the interval of recording until the next pause or stop. |
| Pause and resume | Pause ends active capture windows. Resume starts a new epoch. The host can edit the agenda during preparation and idle or paused discussion. |
| Finish discussion and review | The room stays open for team review. The host can change review focus. Agenda changes and recording require a return to discussion. Resuming discussion leaves recording off. |
| Stop recording | Capture ends permanently. The host can still close the meeting. |
| Close meeting | Guest access ends. Until expiry the owner can review, edit and copy drafts, correct assignments and attribution, and regenerate from saved speech. |

The controlling host tab renews a 45-second lease. Its **controller epoch** identifies the current controller, so a superseded tab cannot keep issuing commands. On lease expiry the server pauses live recording, ends capture windows and suspends guest access. The returning host must regain control, review the roster and restore guests. Recording requires a separate resume. A liveness check closes an open room after 30 minutes of disconnection.

## Guest access

The [guest browser](../app/static/js/mdt-guest.js) and [access service](../app/services/mdt_access.py) exchange three kinds of authority.

1. The reusable invitation carries its secret in the URL fragment. The browser submits it over a same-origin, CSRF-protected request. By default the guest also needs a separate six-digit PIN. The service rate-limits failed PIN attempts and stores keyed verification digests plus owner-encrypted values for host redisplay. Rotation invalidates the old link.
2. A guest can choose a role, give an optional name and wait during preparation. The browser-bound waiting grant permits neither clinical reads nor audio uploads.
3. Once the room opens, the host admits each guest. The same browser redeems approval for a room credential. Meeting-scoped HttpOnly cookies carry the grants and browser binding. Clinical requests recheck the owner, team, root expiry, room and suspension state.

An admitted guest can read the agenda and saved drafts, follow the host or browse other saved versions locally. The host alone reviews transcript text and changes patient assignment. Guests can opt into microphone capture during recording. The host can mute a source but cannot override a guest's own mute. Leaving, removal, closure, deletion or team transfer ends access. See [guest security](security.md#mdt-guest-room-access) for the access boundary.

## From microphone to transcript

A **source** represents a microphone with a roster of possible speakers. A **connection generation** identifies one connection to that microphone. It has its own capture window, the period when the server can accept audio from that connection. Reconnecting preserves accepted progress and starts a new generation. Draft generation is a separate process that writes a patient note. Several microphones can record at once.

1. The [capture client](../app/static/js/mdt-capture-client.js) opens an authorized connection. [Clock calibration](../app/services/mdt_capture_clock.py) uses single-use challenges to relate 16 kHz sample positions to server time. The server rejects frame resets within an epoch and audio that could precede recording or a mute boundary.
2. The [transport routes](../app/routes/mdt_transport_api.py) accept size-limited parts of uncompressed audio in pulse-code modulation (PCM) format. [Intake](../app/services/mdt_ingestion.py) stages audio in Vault, the secure store for temporary audio. In one database transaction it saves a receipt, ingestion job, quota reservation and outbox entry. The outbox records work to send to a worker so dispatch can retry after a queue outage. The receipt binds the part to its connection, timing evidence and patient selection history. Acknowledgement confirms intake. Transcription may still be pending.
3. The [ingestion worker](../app/services/mdt_ingestion_worker.py) checks the receipt and Vault reference before speech-to-text (STT) dispatch. A definite credential failure before dispatch consumes no provider quota. The worker records the provider outcome and stores the MDT result under the same root. Verified silence yields a result with no turns.

On stop, the host browser has three seconds in total to flush, drain uploads and confirm the exact last accepted part. Failure leaves an unconfirmed tail. Guest teardown gives no equivalent guarantee. Pause or loss of authority discards unsent buffers. Accepted work can finish later.

[Recording coverage](../app/services/mdt_recording_coverage.py) compares accepted spans and timing uncertainty per source. A skipped sequence number alone cannot prove a gap. Across reconnects the server checks each clock separately. Another microphone's audio cannot clear a gap. A saved draft can gain a warning when later evidence reveals an earlier gap in that patient's discussion. Missing history stays unknown. See [capture and storage](transcript-capture.md#mdt-meeting-storage).

## From speech to a patient

The [selection timeline](../app/services/mdt_timeline.py) records ordered patient switches with revision checks. Opening a note changes the viewer. Only a confirmed discussion switch changes where speech belongs.

For example, a host switches from Patient 1 to Patient 2 while a part is in the transcription queue. When the result arrives, the [assignment service](../app/services/mdt_assignments.py) uses the saved timing and switch evidence. A turn wholly within Patient 1's verified interval belongs to Patient 1. A turn spanning the switch or a gap needs manual review. Deliberate general discussion with **No patient selected**, unresolved speech and text the host excluded have distinct states.

The host can assign exact character ranges without rewriting the encrypted result. Undoing a switch corrects the timeline for late results and preserves manual choices. [Speaker attribution](../app/services/mdt_speaker_attributions.py) is independent. Anonymous labels apply to one source and audio part. The host can map a label to a roster member or override a single turn. A shared microphone never proves who spoke.

## From patient assignment to a draft

Switching away creates a generation intent, a request to check whether the departed patient's source is ready. The host has 30 seconds to undo the latest switch before it becomes due. A later switch or a generation claim can end undo eligibility sooner. Returning to a patient cancels pending or waiting work for that patient. **Generate now** brings the check forward. Finishing discussion makes pending intents due. Closing the room schedules no new work.

[Reconciliation](../app/services/mdt_generation_automation.py) checks receipt coverage through the switch and the corresponding transcription results. Verified progress can establish completeness while a microphone remains active. Failed transcription or uncertain evidence can hold the intent. Retry failed transcription from the patient status panel. If the owner confirms generation from unresolved or failed transcription, the draft includes only assigned speech and carries an incomplete-source warning.

The host interface offers manual generation per patient. The [batch API](../app/routes/mdt_generation_api.py) also supports `generate-all` and reports which patients it skipped because they lack assigned speech, a template or complete transcription. The current host page has no control that opens the meeting-wide generation panel.

[Draft queueing](../app/services/mdt_generation.py) binds one encrypted [patient snapshot](../app/services/mdt_snapshots.py) to a template version, provider selection, quota reservation, document and durable dispatch. The snapshot freezes assigned segments and attribution, with roles alone by default. It excludes agenda identifiers, other patients' assignments and unresolved or excluded speech.

[Preparation](../app/services/mdt_generation_preparation.py) checks segment fingerprints, redacts the saved source including role and name context, then rechecks the source and reservation before dispatch. Missing segments or failed required redaction prevent dispatch. For structured notes, the worker checks that the response has the required format and uses the permitted sections before saving a draft. A clinician still needs to check the facts and patient attribution. Retries and configured backup generation follow Scribe's provider rules.

Assignment and attribution changes can flag an older version for review. Regenerate to use the corrected source. [Review and copy](../app/services/mdt_draft_review.py) acknowledgements apply to a specific content revision. The host copy path adds patient identity from the agenda. The browser records a copy only after the clipboard write succeeds. Editing the draft leaves its sources intact.

## Removal, erasure and expiry

Removing a participant revokes access and keeps saved speech. [Contribution deletion](../app/services/mdt_contribution_deletion.py) erases selected text and affected private source data. Whole-source removal requires an explicit exclusive-use confirmation and fails if the roster lists another attendee. A wider retained audio part requires separate confirmation because cleanup can erase other voices. The same request ID and selection allow safe replay after an uncertain response.

Deletion blocks new provider calls using erased input. An already admitted response can finish within its deadline. Completed drafts remain available with a `contribution_deleted` warning where affected. Review those drafts separately. The [database guide](DatabasePlan.md#mdt-result-and-snapshot-coordinates) explains surviving text coordinates and snapshot checks.

Deleting the meeting removes the transcript root and dependent records. Expiry blocks access before physical cleanup. Durable jobs handle external audio cleanup. Neither closure nor later edits extend retention.

## Operations and verification

- Configure **Conversation transcription** in [team STT settings](stt-config.md). Optional anonymous speaker labels require batch diarisation, where the provider separates speakers within an uploaded audio part. The first accepted receipt freezes the choice per source and epoch. Pause, change the setting and resume to apply a new choice.
- For delayed drafts, check the patient intent reason, transcription status and template availability before inspecting worker health. [Celery Beat](../app/celery_app.py), the background task scheduler, queues reconciliation every five seconds on the generation queue. The outbox sweep retries pending dispatch every ten seconds. Keep diagnostics to permitted status metadata. Exclude clinical text, audio, credentials, invitation material and request bodies.
- Shared speech indicators default off. Enabling `MDT_ACTIVITY_ENABLED` requires a dedicated volatile `MDT_ACTIVITY_REDIS_URL`. See [environment requirements](environment.md) and the [Compose profile](docker.md#optional-mdt-speech-indicators). The latest signal expires within three seconds. Recording can continue if the indicator fails. Use receipts and coverage to investigate missing audio.
- Follow [MDT verification](testing.md#mdt-branch-verification) and [database isolation](dbtesting.md). The [workflow](../.github/workflows/mdt-tests.yml) runs MDT and adjacent provider tests, migration checks and the API authorization audit sequentially. For a synthetic browser check, use separate host and guest browser contexts. Verify waiting-room isolation, admission, a switch during capture, lease loss, explicit restoration and denial after closure. Check the owner's saved draft and warnings before deleting the test meeting.

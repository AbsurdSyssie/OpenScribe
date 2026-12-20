# Permanent User Workspace

OpenScribe exposes a server-rendered user workspace at `/workspace`. Scribe, Account, Preferences, Library, and leader-only Team pages render through one shared shell. System administration remains separate at `/admin`.

Successful full-session login for normal users and team leaders lands directly on this workspace. New navigation, documentation, and successful workspace form redirects use the canonical routes below.

## Canonical routes

- `/workspace`
- `/workspace/account`
- `/workspace/preferences`
- `/workspace/help`
- `/workspace/library/templates`
- `/workspace/library/quick-actions`
- `/workspace/library/smart-phrases`
- `/workspace/team/ai-services`
- `/workspace/team/members`
- `/workspace/team/account-requests`

Only the Scribe section loads owner-filtered consultation history. Non-Scribe routes do not query or decrypt transcript history through shell context. Scribe continues to use the owner-authorized workspace resolver for transcript-derived content. Team routes enforce leader access on the server; hiding sidebar links is not an authorization control.

When the session requires Terms acceptance, opening the Scribe shows the Terms before loading any consultation data. **I’ve read and accept these terms** saves acceptance for the displayed version and opens the Scribe. **I don’t accept** opens Preferences. Selecting **Scribe** again reopens the Terms. Account, Preferences, Library, Help, and Team retain their normal access rules.

The sidebar links to **Help** from every workspace section. `/workspace/help` renders the user reference in the authenticated workspace shell without loading transcript history. It covers the workspace, capture and source review, preferences, generation, review, copying, privacy, and troubleshooting. Help provides a skip link to main content and a topic list whose activation moves keyboard focus to the selected heading. Its long article keeps the desktop sidebar available while scrolling. The desktop sidebar width can be adjusted by dragging its divider, using the **Make sidebar narrower/wider** buttons, or collapsing and expanding it. In Scribe, the divider also supports arrow keys, Home/End, and the narrower/wider buttons. On mobile, the shared navigation drawer contains keyboard focus, makes background content inert, and returns focus to its opener when dismissed; desktop resizing controls are hidden because they do not resize the mobile drawer. The Scribe sidebar also keeps the **Guide** button, which opens a manually requested ten-step workflow guide. It does not autostart, change consultation content, or save a completion marker. The guide restores the selected workspace tab and opener focus when it closes; it is blocked while capture or another dialog is active.

Deleting selected consultations prompts for confirmation when any selected transcript root contains saved transcript text, a Working note, retained post-consultation dictation, or a ready generated note. The workspace exposes a separate `has_saved_content` presence flag for this prompt; `has_transcript_content` keeps its transcript-only meaning for status and generation readiness. Derived-source checks use owner-scoped record/envelope metadata and do not decrypt those sources for the prompt. Content remains owner-only and is removed through the transcript root's established deletion lifecycle.

System-admin accounts are redirected to `/admin` rather than receiving the user workspace.

Recent consultation transcript-content checks use nullable metadata on current drafts and immutable transcript versions. Writers set flags from trimmed plaintext; blank edits clear the draft flag but nonblank historical versions still count, and deleting a version removes its contribution. Legacy NULL flags retain the existing owner-only decryption fallback. After migration `06f7a8b9c0d1`, run `python -m scripts.backfill_transcript_content_presence` once in the usual key-enabled app environment to populate old flags in bounded transactions. This backfill can be rerun and logs row counts only. Until it finishes, legacy history checks may still decrypt content.

Migration `7ca9e231d4b0` adds owner-keyed, transcript-scoped digests to new transcript versions for PII freshness checks. Flat digest-bearing versions are matched without reading saved transcript plaintext; structured versions also validate the encrypted canonical projection and turns. Versions created before that migration retain the earlier owner-only exact-match fallback, including when a user returns to an older reviewed revision; they can therefore require legacy snapshot decryption until a normal writer replaces or reuses them.

## MDT meetings

Hosts can open **Guide** from the meetings list or the meeting header. Guests have their own **Guide** at the top of the invitation and room screens. Expand a topic, then choose **Close guide** or press Escape to return. Opening a guide leaves recording and microphone settings unchanged.

See the [host tutorial](tutorials/mdt-host.md), [guest tutorial](tutorials/mdt-guest.md) and [technical guide](mdt.md).

Saved drafts show when their patient source changes. **Patient assignment changed** identifies versions that used speech later assigned to another patient.

**MDT meetings** in the workspace sidebar opens `/mdt` for an eligible signed-in host who has accepted Scribe Terms. The meetings table shows each meeting’s date, status and **Deletes on** deadline; **Open** in the table means the room is not closed. Select its name to view the room, or choose **New meeting** in the table header to enter a name and date. A new meeting starts in **Preparing**. Add its agenda and then choose **Open meeting** when ready. The first explicit open snapshots the current team retention policy and acquires host control; opening a row only views it. Within a meeting, the confirmed discussion patient and recording controls stay available across **Agenda**, **Clinical notes**, **Transcript** and **People**. Use **Switch patient**, **Next patient** or an agenda row's **Discuss** action to change the discussion. Opening a draft leaves the discussion selection in place.

After closure, the owner can continue reviewing and editing saved drafts until the transcript root expires. If the owner-only status check confirms a failed or unresolved patient transcription, the draft panel offers **Generate incomplete draft**. The owner must confirm that it uses assigned speech only; the new draft carries a visible incomplete-source warning. This does not reopen the meeting or restore guest access.

**People** contains the reusable invitation, waiting room, meeting roles and participant roster. A six-digit PIN is required by default and is shared separately from the link. The invitation stays in its URL fragment, remains reusable until revoked or expired, and rotation immediately invalidates the previous link. Use **Show current link** to redisplay the active link and PIN after reopening the page. Guests can verify the link and PIN, choose a required meeting role, optionally enter a name, prepare their microphone and wait while the meeting is preparing. After the host opens the meeting, each participant still needs individual host admission before seeing the agenda or drafts or uploading audio. A guest microphone stays off until they enable it during recording.

Team leaders can edit the seeded team role library for future meetings. Each meeting keeps its own role snapshot; add or disable meeting roles without renaming past participants or speakers. Add local attendees before registering the host microphone so each is bound to a stable source roster identity. Speaker attribution can show role only or role and name. A role is descriptive and grants no access. The connected host can rename a participant or remove their room access. Closing a room ends guest access. If host control is lost, guest patient and draft access is suspended until the returning host reviews the roster and restores access. The host can open the saved meeting until its retention deadline.

**Deletes on** shows the preparation deadline based on the host team’s retention policy. The first **Open meeting** snapshots the current policy and updates the deadline; it then stays fixed through closure. To remove a meeting sooner, choose the bin icon in its row and confirm. This removes the meeting, agenda, transcript and saved notes from OpenScribe and revokes participant access. Copy any notes you need into the patient record before deleting.

Admitted participants use a separate read-only room. During discussion it follows the host's current patient; during team review it follows the host's review focus. Selecting a patient or using the previous or next button changes only the local note viewer. **Return to host review** resumes following the host's current focus. Participants can collapse the agenda and browse saved draft versions independently. Leaving, removal, room closure and meeting deletion clear patient content from the guest page.

Choose **Add patient** to open a row at the end of the agenda. Name, hospital ID, NHS number and date of birth are all optional. Choose **Add to agenda** to save or **Cancel** to discard the row. An unnamed patient appears as **Patient 1**, **Patient 2** and so on, using a permanent number assigned when the entry is added; reordering does not renumber it, and removed numbers are not reused. Use **Edit** to add or clear details later. The agenda can be edited before recording starts and while capture is paused during discussion. It is locked during recording, including general discussion with **No patient selected**, and during team review until the host resumes discussion. If an NHS number fails the format or checksum check, the form explains the problem and keeps the entered details available for correction.

Select a speech-to-text provider for **Conversation transcription** in the team settings before recording. The host can request anonymous speaker labels for each microphone, including a shared microphone, using the controls beside its source. This is off by default and requires the team's selected speech provider to support batch diarisation. Change the setting before recording or while paused; an explicit resume applies the setting to the next capture epoch. Labels in transcript review are scoped to one received audio part and do not identify attendees.

When the deployment enables shared speech indicators, the host and admitted
guests see one indicator per microphone alongside its roster. **Speech
detected** and **Quiet** describe only the latest signal from that source.
Quiet requires continuing microphone frames; a stalled or disconnected source
shows activity as unavailable. Mute, pause and page exit clear the indicator.
Several microphones can show speech at once, and a shared microphone does not
identify which roster member is speaking. The indicator does not confirm that
audio was saved or transcribed. Recording coverage is evaluated separately
from accepted audio and the microphone's connection history.

**Stop recording** gives the host microphone up to three seconds to flush its
remaining audio, receive acknowledgement and confirm the exact final accepted
part. If that cannot be confirmed, recording still stops and the host sees a
warning about the final audio. A saved receipt confirms intake; transcription
can finish later. Guest microphone teardown and an interrupted or muted source
do not establish a clean final tail. Reconnecting preserves accepted progress
and starts a fresh microphone connection.

The host's recording-coverage view shows known gaps by microphone, unconfirmed
capture or final audio, and unavailable or uncertain source history. A quiet
indicator is not evidence of complete recording. Another microphone recording
at the same time does not clear a source's warning. Transcription that is still
processing, or has failed, is shown separately from missing audio.

Saved draft versions show a recording-gap warning only when its established
interval overlaps that patient's discussion before the version was created.
Admitted guests see the same patient-relevant warnings on the saved drafts.
A later receipt can reveal an earlier gap; unrelated later discussion does not
extend an old draft's assessment. A recap or regeneration does not erase
warnings on earlier versions. Old or incomplete evidence is shown as unknown,
and bounded lists indicate when more warnings exist. Draft generation and
copying remain available for clinician review.

Patient draft generation uses the same automatic retries and configured backup provider as Scribe. If generation still fails, the host sees Scribe's failure guidance. Choose **Generate draft** again to use the current patient assignments, template and provider settings for a new draft.

**Finish discussion and review** drains active capture, records any unconfirmed audio tail, and leaves the meeting open in team review. Recording remains paused while the host reviews patient notes and transcript; choose **Resume discussion** to return to discussion, then explicitly resume recording when ready. The first recording start requires a selected patient and the current selection revision; if another tab changes selection first, refresh the selection before starting. If recording has never started, select a patient before resuming discussion from review. **Stop** permanently ends capture and cannot return the meeting to review. Closing the meeting ends guest access permanently. The host can continue owner review and copy drafts until the transcript root expires.

Switching away starts a 30-second undo window and schedules an automatic draft for the patient left behind. The host can undo the latest switch during that window, or choose **Generate now** to start completeness checks immediately. Returning to a patient cancels its pending automatic draft. Undo is unavailable after another switch supersedes it or generation has been claimed. A corrected timeline remains available for late transcription results, which are reassigned using the corrected selection without overwriting manual transcript assignments.

Automatic generation waits until accepted transcription and receipt timing establish that speech through the patient's discussion boundary is available. It does not wait for every recording window to close when verified receipt progress already proves the interval complete. If receipt or timing evidence is uncertain, or transcription fails, the intent is held and the host sees its status. Retry failed transcription from that status; successful retries trigger another completeness check. If transcription remains unresolved, **Generate incomplete** requires explicit confirmation and creates a draft marked **Partial transcription confirmed** for clinician review. Finishing the discussion makes pending work eligible for reconciliation. Closing the room does not schedule new work. Generated drafts remain drafts for clinician review.

In transcript review, the host can map an anonymous speaker label to an attendee listed on that microphone. Add a missing attendee name to the microphone's roster, then explicitly choose it for the label. The mapping applies only to matching labels in the current saved audio part; another part requires its own mapping. An individual-turn override takes precedence, including for a turn without a provider label. Clearing an override restores the label mapping. Original labels remain visible beside the host's attribution. These choices help review speech and do not change its text or patient assignment. Deleting speech removes its attribution while preserving attribution on surviving turn fragments.

Each patient draft freezes role attribution alongside its encrypted assigned speech. Generation uses **Role only** by default; the host can choose **Role and name** in meeting settings. Attribution is resolved within each source and audio part, so a shared microphone, repeated role, or matching anonymous label on another part does not identify the same speaker. Unknown speakers remain unidentified and do not block generation. Drafts warn when a speaker is unidentified or attribution changed since the saved source; review these warnings before copying. Changing an attribution never rewrites an existing draft; generate a new draft to use the corrected attribution. Role labels and names are redacted with the saved patient source before provider dispatch, and role/name context does not change the existing structured-output schema.

**Transcript review** opens the host's saved speech. Select a whole turn or highlight exact characters to assign them, mark them as needing assignment, or exclude them from patient notes. During active discussion, edits are limited to the selected patient. Guests can see the discussion selection and agenda. Transcript review requires the host account.

The host can mark a saved draft revision **Reviewed** after checking it. Copying writes the selected revision and patient identity to the clipboard, then marks that revision copied only after the browser confirms the write. If the draft changes, the older copied marker remains tied to its prior revision and the host sees that the current text needs another review and copy. Before closing, the host sees counts for outstanding review, copying, generation work and attribution warnings, plus the retention deadline. These counts contain no patient note text.

Transcript review also lets the host delete **selected speech**. For an admitted participant, **Remove** (keep-only) keeps saved transcript text and only revokes room access. **Remove and delete contribution** opens the microphone review. If ownership is uncertain or the microphone is shared, select the speech ranges to erase; the source's owner and roster metadata do not prove who actually spoke. The host can choose whole-source deletion only after explicitly confirming that the named participant was the only person who used that microphone, and the server rejects this action when another attendee is listed on its roster. The deletion removes selected canonical text, private source payloads, and affected assignment history in one transaction, while queued audio cleanup continues in the background.

When a selected range belongs to a retained audio part, the review displays the whole affected part or parts before a second confirmation. Deleting a whole audio part can remove another voice recorded in that part. Independently attributed transcript text outside the selection remains in the transcript. Completed patient drafts stay available and their `contribution_deleted` warning remains visible when their saved source included deleted speech; an already admitted note-generation response can still finish as a draft. Replaying the same deletion after an uncertain network response is safe. Canceling before confirmation leaves the participant and contribution unchanged.

## Consultation return behavior

Browser `sessionStorage` remembers only the active transcript UUID under `openscribe.workspace.lastTranscriptId`. Back-to-Scribe and brand links submit that UUID as an untrusted query hint. Server-side transcript ownership and retention checks remain authoritative. Non-Scribe pages never replace the remembered UUID.

`open_recent=1` opens the existing consultation rail and is then removed from the visible URL with `history.replaceState`.

For consultations created after the first-save timestamp migration, **Recent consultations** uses the opening time until the server first saves non-blank transcript text, a Working note, saved dictation, or audio for transcription or recovery. It then uses that first-save time for the displayed time, grouping, and sort order, including when the rail is already open. Renames, settings, and unsaved browser input leave the time alone. Clearing content later keeps the first-save time. Consultations that already existed at the time of the migration keep their opening time in the sidebar. Retention still runs from the original creation time.

Outside Scribe, **Create new consultation** submits to `/workspace`. Inside Scribe, the browser checks active capture and pending edits before sending the request through the transcript-start API. Scribe keeps the sidebar visible when creation is blocked and shows the reason. The controls use the signed-in user's normalized preferred recording mode. They fall back to whole-file upload only when no supported preference is set.

On the first fully authenticated Scribe visit, new accounts and existing accounts with no sign-in, consultation-root, or recorded root-deletion history receive one fictional **Example consultation**. It includes a sample transcript, structured Working note, saved dictation, editable consultation-note draft, and editable follow-up draft. The example is clearly labelled and follows the owner's normal team retention period. Recording or uploading while the example is open starts a fresh consultation so real content is not added to the example. The example is seeded once; deleting or allowing it to expire does not recreate it.

When an eligible user opens Scribe with no available consultations and no example pending, the workspace starts and opens a blank consultation using their preferred recording mode. This also applies when all previous consultations have been deleted or expired. If a team-transfer notice is open, startup waits until the user closes it. If the Scribe **Guide** is open when automatic startup is due, Scribe skips that step to keep the tour open. Choose **Create new consultation** when you finish the tour. Automatic startup requests reuse an available consultation if one already exists by the time the protected form submits.

## Recording navigation lock

The media controller emits recording lifecycle events. Shared workspace code disables only controls marked `data-recording-navigation` while microphone capture is active and installs a `beforeunload` warning. Upload, transcription, generation, and other background states do not emit these events and therefore do not lock navigation.

An idle hidden Scribe tab closes its workspace event stream. Active microphone capture, dictation, and unresolved Telehealth capture keep the stream available. Returning to the tab reconnects and requests a fresh workspace snapshot. The browser loads full generated-document content when selecting a historical note or follow-up from its summary.

Post-consultation dictation remains a separate source from the consultation transcript. Save and Save & Generate can be selected while its microphone is recording or paused; the workspace waits for capture to stop and the preview transcription to finish before saving or queueing generation. A failed or empty preview requires an explicit retry.
The dictation editor opens in a compact, full-width modal with recording and upload controls above the editable text area and template and save actions in the footer. The layout adapts to mobile widths; the live word count is a convenience display. Both dictation and consultation capture use the same 12-bar microphone visualizer; dictation uses a cosmetic Web Audio analyser while consultation capture continues to send its existing VAD audio frames and speech state to the shared renderer.

## Diarised transcript review

Consultation sources display compact speaker turns with labels separate from their text. Recording headings appear when a transcript contains multiple recordings; a single recording does not need a heading. Within each recording, Speaker 1–4 use distinct subtle tints keyed to their stable presentation labels; later speakers and unattributed `?` turns use the neutral background. Removing a turn does not change another speaker's tint. Speaker labels are scoped to recording/provider continuity. Dictation remains separate and does not use diarisation. Custom live chunking does not offer diarisation; supported live and batch sources follow administrator availability and the user's default-off preference.

Post-consultation dictation can use the eligible Deepgram live stream when the workspace exposes the Live toggle. The main recorder and dictation share microphone ownership, VAD setup, audio-frame handling, and visualization primitives. Interim words appear gray and provider-confirmed words appear black in a separate, non-editable preview until a completed audio window is appended to the editable dictation. Live text remains transient until the clinician explicitly saves. If a live stream fails, gray interim words are discarded and confirmed words remain visible; the clinician must choose to keep confirmed text or discard the unfinished capture before saving. Cancel closes the stream and discards unsaved dictation under the existing confirmation flow.

After transcription finishes, each turn's text is directly editable. Enter and paste stay within that turn; additions outside existing turns are unattributed. A contextual action deletes a whole turn. An edited marker distinguishes corrected text while retaining the original audio interval. Speaker reassignment is outside the initial editor.

Transcript edits and Working note edits share autosave scheduling and queued-save mechanics, with separate source state and requests. Note edits use one serialized save queue: switching between note documents drains the active save and any newer edit before changing the selection, so both updates use the right saved revision. Pending edits must be saved before generation, consultation navigation, or another recording starts. Failed or conflicting saves keep the latest draft in page memory and block the dependent action. When a workspace refresh preserves the visible note editor, it preserves that editor's revision token too; a later save of stale content is rejected by the server instead of overwriting a newer note. Working note saves use a monotonic server revision and a unique operation UUID. The browser freezes the request body, UUID, base revision, and local edit number for each attempt; after an uncertain response it replays that exact attempt once, then retains it for a later flush. It never adds later edits to an earlier operation ID. A successful acknowledgement advances the baseline, while edits typed during the request remain dirty. A real `409` preserves the draft and blocks generation/navigation until the clinician resolves it. An explicit Working note clear drains pending saves, resets the rendered editor only after the clear is acknowledged, and uses the acknowledged revision. Polling must not overwrite unsaved edits. The masked PII view remains read-only until revealed. No transcript draft or pending note payload is stored in browser persistent storage.

PII highlights and masking are bound to the saved structured revision. While current PII results are unavailable or edits remain unsaved, masking covers the turn text rather than applying stale offsets. A late poll from before an accepted save cannot replace that saved revision. Closing or reloading with unsaved transcript edits triggers the browser's unsaved-change warning; the page-exit save remains best-effort.

## Layout and scrolling

Scribe owns a bounded viewport-height shell. The document and outer shell do not scroll; the active note, follow-up, transcript, and consultation-rail regions own their respective overflow. This keeps recording controls and workspace navigation available while reviewing long content.

Non-Scribe workspace sections remain normal document-scrolling pages. Shared form primitives must not apply to Scribe merely because it contains forms: transcriber title and editor fields retain their dedicated transcribe styles, while Account, Preferences, Library, and Team forms retain settings field styling.

Workspace navigation uses one visible text label plus an `aria-label`, so collapsed navigation remains accessible without duplicating labels on pages that do not load transcriber utility CSS. Section icons use the same scale as Create/Recent controls. The desktop collapse control sits beside the current user identity and remains available in expanded and collapsed states.

Settings-derived sections are left-aligned and use the available workspace main width; they do not retain the centered marketing-page gutter from the previous standalone layout. My Library split views remove the generic workspace main padding so their selection rails sit directly beside the permanent sidebar.

At mobile widths, including Scribe, the shared workspace header remains visible and opens the off-canvas navigation drawer. The closed drawer is inert until the user opens it.

## Compatibility redirects

- `/transcribe` issues a temporary redirect to `/workspace` and preserves only `transcript_id`.
- `/settings` issues a temporary redirect through a closed tab map to the corresponding workspace section. It preserves only validated, section-specific editor identifiers; arbitrary query parameters are dropped.
- `GET /home` is a temporary compatibility redirect into the canonical workspace. Allowlisted legacy tab and selected-asset parameters map to their canonical sections; `/home` no longer renders a separate landing page.
- Some established browser mutation handlers retain paths with the `/home` prefix while their forms, feedback, and success redirects live in canonical workspace sections. Those paths are implementation compatibility endpoints, not user navigation or content-sharing boundaries.
- The former `/transcribe-claude`, `/transcribe-glm-2`, and `/transcriber_col_changes` prototype routes have been removed. They are not compatibility endpoints; use `/workspace`.
- Browser POST success redirects and workspace form return metadata should use canonical workspace routes.

Template and quick-action validation-error branches reuse the established server-rendered section context inside the permanent workspace shell, preserving entered values and errors without returning users to `/home`.

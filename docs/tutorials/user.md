# User Tutorial

## What OpenScribe does

OpenScribe helps turn consultation audio and clinician-authored context into draft clinical writing.

A typical workflow:

1. record or upload consultation audio;
2. review the resulting draft transcript;
3. optionally add a working note or post-consultation dictation;
4. create a draft note from an approved template;
5. review and edit every result;
6. copy only verified text into the EPR.

OpenScribe does not replace clinical judgement. Transcripts and generated documents can be incomplete, incorrect, overconfident, or placed in the wrong section. You are responsible for checking the final clinical record.

## Before clinical use

Confirm:

- sign-in and TOTP work;
- your team has the required consultation/dictation speech services;
- an approved writing-assistant configuration and templates are available;
- microphone/recording consent and local policy are understood;
- you have practised with synthetic or approved training material;
- you know how to report a privacy, safety, or access-control concern.

Do not use real patient content until local validation/training is complete.

## Open the workspace

Normal-user login opens the canonical `/workspace` shell directly.

The workspace contains:

- Scribe;
- Account;
- Preferences;
- My Library;
- Team sections for leaders.

The Scribe area contains consultation history, recording/upload controls, transcript/history views, working note, generated notes, follow-ups, and quick actions.

Select **Guide** in the Scribe sidebar to open the short, ten-step workflow guide. It does not open automatically. Use **Back** and **Next** to move through the steps; **Finish**, **Close**, or Escape closes it. The guide may be unavailable while recording or another dialog is active. It is a quick reminder, not a substitute for checking the transcript, sources, generated draft, and EPR paste yourself.

Select **Help** in the workspace sidebar for the full reference. It stays available from Scribe, Account, Preferences, Library, and Team pages. The Help page describes workflow controls and settings; the Guide remains the short in-product tour.

## Create or select the correct consultation

Before adding audio or notes:

1. check the visible consultation title/session;
2. create a new consultation for a new encounter;
3. use an existing consultation only when continuing the same encounter/work session;
4. stop if audio was attached to the wrong consultation—do not continue adding content to it.

The browser remembers only an untrusted transcript UUID for navigation. The server still checks ownership and retention on every request.

## Capture consultation audio

### Live microphone

Use live recording when capturing through the browser microphone. During active recording, OpenScribe disables marked workspace navigation and warns before leaving the page.

With eligible Deepgram configuration, OpenScribe streams audio to the server relay and commits transcript text in bounded windows. Other live STT selections use VAD speech chunks. Interim text is provisional. If a Deepgram stream fails, recording stops and OpenScribe offers an explicit retry or discard for the unresolved interval; it does not replay audio automatically. A retry uses the exact retained interval when available, and browser-held recovery audio can be lost if you refresh or close the tab. Committed transcript text remains available. See [live capture details](../live_stt.md) for the recovery contract. After stop, transcription can continue in the background; you may open another consultation while the prior one finishes.

### Microphone batch

Depending on the selected mode, the browser may record locally and submit one or more whole-file parts. It automatically rolls over before a recording approaches server size/duration limits.

### File upload

Use upload only for an approved audio file belonging to the current consultation. Whole-file limits include individual and hourly byte/duration safeguards; the UI/API reports controlled errors when a limit is reached.

For all modes:

- confirm local recording consent/policy before starting;
- verify the browser microphone/file selection;
- avoid refreshing or closing while active recording controls show `Stop`;
- do not submit real content as a support/test fixture.

## Review the transcript

The transcript is draft source material. Check especially:

- patient/person identity and dates;
- medicines, doses, allergies, diagnoses;
- important positives and negatives;
- examination/investigation details;
- safety-netting and follow-up plans;
- who said what when speaker information matters.

If the transcript is materially wrong, correct the source/draft where supported and apply extra caution before generation.

## Working note

Working note is clinician-authored source content separate from the transcript and generated output.

- Choose either freeform or structured mode.
- The mode locks after the first non-empty save.
- Clearing the working note removes its content and unlocks the mode.
- Editing a generated note never changes the working note.
- Generation snapshots the working note used for that request.

Do not use working note as an unreviewed dumping ground. It becomes generation source after redaction and should contain only relevant approved clinical context.

## Post-consultation dictation

Use post-consultation dictation for a clinician summary/assessment/plan source separate from the consultation transcript.

- Opening the modal does not start recording automatically.
- Record/upload preview returns editable text without saving a dictation row.
- Save and Save & Generate during recording or pause stop capture, wait for final audio, preview the transcription, then continue with the selected action. You do not need to press Stop first.
- If preview fails or returns no text, the action stops and captured audio stays available for an explicit Retry transcription; it is not automatically submitted again.
- Cancel discards unsaved audio/text.
- Later saved segments contribute to one transcript-owned dictation aggregate.
- You can edit the combined text; generation then uses that edited version exactly.
- Clearing edited combined text intentionally removes dictation influence.

Quick Action voice input does not store separate audio. It inserts transcription into the context field. When you generate a draft, OpenScribe encrypts that context as part of the request snapshot and redacts it before sending it to the LLM.

## Choose preferences and a template

Templates define document shape and instructions. Select one approved for the intended destination.

Set these under **Preferences** before you create a note:

- writing assistant/model from the active team policy;
- approximate length (`short`, `normal`, `long`);
- detail level.

Length guides the model toward about one page for Short, two for Normal, or four for Long. The model may write more to preserve clinically relevant information. New writing requests have a separate 30,000-token completion ceiling, which includes reasoning on providers that count it as completion output.

These settings apply to future note requests. Choose the template in the transcriber workspace.

## Generate and monitor a note

1. confirm the correct consultation and source content;
2. choose the intended template;
3. create the note;
4. wait for queued/processing status to finish;
5. open the generated document;
6. review any controlled failure/truncation message rather than repeatedly resubmitting blindly.

A generation may wait briefly for transcript ingestion to finish. Provider failure messages are intentionally sanitized; when requesting support, provide safe metadata such as time, consultation UUID, provider label, status, and error code—not patient content.

## Separate notes for distinct problems

If your team has enabled consultation splitting, **Split a consultation into separate notes** controls automatic suggestions. You can also mark **Multiple problems** on an individual consultation and choose **Review problems**, even when automatic splitting is off. Review the suggested topics, titles, and templates. **Suggest problems** or **Update suggestions** explicitly requests analysis; opening the review does not start it. Save your choices, then choose **Create notes** or **Continue as one note**. If some notes fail, use **Retry missing notes** or **Keep available notes** when offered. Every result remains a draft for clinician review. See [../consultation-splitting-preference.md](../consultation-splitting-preference.md) for the current workflow and rollout gate.

## Review and edit

Read the complete output. Check:

- correct consultation/patient;
- symptoms, important negatives, diagnoses, medicines/doses/allergies;
- examination and investigation facts;
- tasks, follow-up and safety-netting;
- invented, omitted, duplicated, or overly certain statements;
- correct section placement and appropriate tone.

Edit inside OpenScribe until the text matches your judgement. Generated content remains draft even when a hallucination checker reports no issue.

## Structured notes

Structured EMIS templates use these section keys:

- `problem`
- `history`
- `family_history`
- `social_history`
- `examination`
- `comment`
- `tasks`
- `investigations`

Empty sections may be omitted. Do not fill a section merely to make it non-empty. Move, edit, or remove misplaced/uncertain content before copying.

## Follow-ups and quick actions

Follow-ups and Quick Actions create additional draft text from the authorized consultation source.

In the **Follow Ups** tab, choose a Quick Action or add context and instructions. Quick Actions are optional when you add context. Select **Generate** to start a new draft. OpenScribe clears the context after it accepts the request but keeps the chosen Quick Action for the next task.

Use the search box in the Quick Action menu to narrow the list. The history rail lists drafts for the current consultation only. You can collapse the rail, search its titles, or use a draft's menu to copy or delete it. Editing a draft changes that draft only.

Select a draft in history and expand **Follow-up instructions** below the draft to see the request or Quick Action context that produced it. Choose **Edit instructions** in the draft header or history menu to open that text in the draft area. Select **Cancel edit** to return to the draft, or **Generate** to create a new one. You can also add or clear optional Quick Action context. **Regenerate** in the draft header runs the saved instructions again.

Both actions use the consultation's latest saved transcript, Working note, and dictation. The earlier draft and its instructions stay in history.

If voice input is available, use the microphone in the context field. OpenScribe inserts the text at the cursor and does not start generation. Voice input uses the team's post-consultation dictation service without showing its provider name.

Possible uses:

- referral wording;
- follow-up instructions;
- task/admin summaries;
- patient-facing drafts where local policy permits.

Always review patient-facing text for advice accuracy, safety-netting, uncertainty, and local policy. OpenScribe does not send the output automatically.

## Copy into the EPR

Before saving in the EPR:

1. read the entire text/section;
2. confirm patient and consultation;
3. correct errors and omissions;
4. copy into the correct EPR field;
5. read the pasted EPR entry again;
6. save only when correct.

Section copy buttons do not verify the destination field.

## Privacy and PII

Transcript-derived content is visible only to its owning user through normal content routes. Team leaders/system administrators can manage metadata, accounts, providers, and shared assets but do not gain content access from their role.

OpenScribe redacts detected/manual PII before LLM dispatch and reidentifies authorized generated output. The PII table minimizes original-value display; revealing an original is an explicit owner-only protected action.

Report suspected cross-user visibility immediately and stop using the affected workflow.

## Delete a consultation

Deletion is immediate after confirmation and has no undo period. It removes the transcript root and implemented transcript-derived children, including working note, dictation, generated documents, versions, redaction/PII data, and jobs according to current lifecycle rules.

Delete only when you have selected the correct consultation and local retention policy permits it.

## Account and preferences

Use:

- `/workspace/account` for name/email/password changes;
- `/workspace/preferences` for recording/writing preferences;
- `/workspace/library/*` for personal/team-visible templates, Quick Actions, and Smart Phrases according to your role.

Sensitive email/password changes require strong reauthentication and revoke other sessions/trusted devices after success.

## Common problems

### Cannot sign in or complete MFA

Use a recovery code when available or ask a leader/system administrator for the approved email/manager recovery flow. Do not share password, TOTP seed, or current codes.

### Recording unavailable

Check browser microphone permission and the selected recording mode. If team STT is missing/unavailable, ask the leader/system administrator.

### Upload rejected

Check file, size/duration, request rate, and hourly limits. Repeated provider failure should be escalated with safe metadata only.

### Transcript or note looks wrong

Do not treat it as authoritative. Correct/review manually and report repeatable provider/template quality issues using synthetic examples where possible.

### Generation repeatedly fails

Avoid rapid repeated requests because they can consume limits/quota. Report timestamp, consultation UUID, document status/error code, provider label/model, and action type—never transcript/note text in a general support ticket.

### Wrong provider/model shown

Stop the clinical workflow and ask the team leader to verify the active writing provider. Ask a system administrator to change the provider's enabled-model allowance or writing default if needed; your personal model choice can use only models enabled for the active provider.

## Ask for help when

- authentication/recovery fails;
- speech/writing/de-identification policy is missing or unexpected;
- provider/model quality changes unexpectedly;
- capture/generation remains stuck or repeatedly fails;
- content appears visible to the wrong person;
- deletion/retention expectations are unclear;
- local policy does not clearly permit a workflow.

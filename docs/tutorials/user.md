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

For multidisciplinary team discussions, see [Host an MDT meeting](mdt-host.md) or [Join an MDT meeting as a guest](mdt-guest.md).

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

After signing in, open **Scribe**. On a phone, open the menu to find the sidebar.

Choose **Guide** in the Scribe sidebar for a ten-step tour. Use **Back** and **Next** to move between steps. Choose **Finish** or **Close**, or press Escape, to leave. If the guide is unavailable, finish recording and close any open dialogue first. If you opened the tour before a blank consultation appeared, choose **Create new consultation** when you finish.

Choose **Help** in the sidebar for the full instructions and a practice exercise you can try without a microphone. For meetings, open **MDT meetings** → **Guide**. Guests can open **Guide** on their invitation page.

## Create or select the correct consultation

Choose **Create new consultation** for a new appointment. To continue the same appointment, open **Recent consultations**. Check the title before adding anything. If you attach audio to the wrong consultation, stop and follow your organisation’s incident procedure.

## Capture consultation audio

Confirm permission to record under local policy. Allow microphone access when prompted. Use the arrow beside the recording button to choose a mode.

- **Recorded upload**. Choose **Start recording** and then **Stop** when you finish. Your browser may upload parts of the recording while you speak.
- **Live capture**. Start live capture to see text as you speak. Choose **Stop** when you finish. Wait for the final transcript before checking it.
- **Existing file**. Choose **Recorded upload** → **Upload audio** and select an approved recording for this appointment.

Keep the tab open while you record or upload. If the upload fails, choose **Retry audio upload** when offered. If a live stream fails, choose **Retry retained interval** before the audio expires. Refreshing or closing the tab can lose unsaved speech. Choose **Discard unresolved interval** only if you can continue without that audio. Check for gaps and verify missing details before using the transcript. See [live capture details](../live_stt.md).

## Review the transcript

The transcript is draft source material. Check especially:

- patient/person identity and dates;
- medicines, doses, allergies, diagnoses;
- important positives and negatives;
- examination/investigation details;
- safety-netting and follow-up plans;
- who said what when speaker information matters.

Once transcription finishes, correct the text in **Transcript** or select an editable speaker turn to correct its words. If the text is masked, choose **Show PII** in a private setting. Check that your changes save. If a save fails, keep the tab open and choose **Retry** when offered.

Check **Review items** or tap **Details** on a phone. Use **Add PII** for missed personal details. Stop if a required redaction check fails. **Hide PII** masks known details on screen. **Copy transcript** still includes the original details. Check even a redacted copy before you use it.

## Working note

In **Clinical Note**, choose **Working note** from the list of versions. On a phone, tap **Versions** first. Add your own observations, such as examination findings. You can create a draft from this text without recording a consultation.

Choose a **Free text** or **Sectioned** template before typing. The first save with text fixes the Working note’s format. To reset it, choose **Delete working note permanently** and confirm. This clears your Working note and leaves earlier drafts in place. Editing a draft leaves the Working note unchanged.

## Post-consultation dictation

Choose **Add dictation** to record, upload or type your assessment or plan. Check the words in the box and correct any errors. Choose **Save dictation** to keep the text separate from your transcript and Working note, or **Save & generate note** to create a draft as well.

If you save while recording or paused, OpenScribe stops recording and waits for transcription before continuing. If transcription fails, choose **Retry transcription** when offered. **Cancel** discards unsaved work. Use **Edit dictation** to review and change the combined text from saved entries.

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

If your team offers this feature, choose **Review problems** to group problems by hand or select **Auto suggest** for a starting point. Choose a template for each note. Check **Primary** for details you have not assigned elsewhere. **Ignore** excludes a problem from all notes. **Delete** removes its assignment, so the same details may appear in Primary.

Check the number of notes before you create them. For example, choose **Create 2 notes** for two groups. If some notes fail, **Retry missing notes** uses the original plan. Review each draft before copying it. See [Separate notes for distinct problems](../consultation-splitting-preference.md).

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

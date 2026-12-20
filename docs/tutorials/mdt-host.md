# Host a multidisciplinary team meeting

Use **MDT meetings** to record a multidisciplinary team (MDT) discussion and prepare a separate draft note for each patient. You control who enters, which patient receives new speech and which version you copy into the electronic patient record (EPR).

If someone sent you an invitation, follow [Join an MDT meeting](mdt-guest.md).

## Before you start

- Sign in with an active clinical account on a team and accept the Scribe Terms. System administrators cannot host.
- Check that your team has a speech service for **Conversation transcription**, a writing provider and an appropriate note template. Ask your team leader for help if a service is missing.
- Confirm permission to record and share the agenda and drafts under local policy. Use a private space and a browser with microphone access. Practise first with fictional patients.

**Admit someone only if they may see every patient on the agenda.** Guests can read patient identifiers and saved draft versions, including those for patients you add later. They can browse other patients while you discuss one. Only you can open the saved transcript.

## 1. Prepare the agenda

1. In the workspace sidebar, choose **MDT meetings** → **New meeting**. Enter a meeting name and date. For practice, use *Training round* and today’s date.
2. Keep **Require an invitation PIN** selected. **Speaker attribution** controls how OpenScribe describes known speakers when preparing a draft. Keep **Role only** to use a speaker’s role, or choose **Role and name** to include their name when known. Choose **Create meeting**.
3. Check **Deletes on** in the meetings list. The preparation deadline can fall before the scheduled meeting. Open the meeting before that deadline or you will lose the agenda. Selecting the meeting name lets you view it while it is still **Preparing**.
4. Under **Agenda**, choose **Add patient** and then **Add to agenda**. Name, hospital ID, NHS number and date of birth are optional. For practice, leave them blank and repeat once. You now have **Patient 1** and **Patient 2**. These numbers stay with the entries if you reorder them.
5. A template tells the writing assistant how to structure a patient’s note. Choose a **Default template** for the meeting and select **Save default**. To use a different template for one patient, choose it on that row and select **Save template**.

Use **Edit** to correct details before recording. During discussion, choose **Pause** before changing the agenda. In team review, choose **Resume discussion** first and leave recording paused. You cannot remove a patient if discussion history or saved work depends on that entry.

## 2. Invite and admit participants

1. Open **People**. Check the meeting roles and add a missing role with **Add role**. A role describes attendance and gives no access by itself.
2. Under **Local attendees**, choose a role, enter a name if needed and select **Add attendee** for each person sharing your microphone. Do this before you connect the microphone.
3. Choose **Copy link**. Send the link to intended guests through an approved channel. Send the six-digit PIN separately. Guests can prepare their microphones and wait while you finish the agenda.
4. Choose **Open meeting** and check for **Host control connected**. This first opening fixes the deletion deadline using your team’s current retention policy. Check **Deletes on** again.
5. In **People** → **Waiting for admission**, verify each person’s identity and authority to see the whole agenda before choosing **Admit**. Use **Remove** for an unexpected request. Guests can select **Enable my microphone when recording starts** before admission or choose **Enable my microphone** later. Ask anyone contributing audio to check for **Microphone recording** once recording starts.

Use **Show current link** to retrieve the active link and, if required, its PIN. **Clear link** hides them on your screen. If the link went to the wrong person, choose **Rotate invitation link** to invalidate it, send the replacement to intended guests and check the participant roster. Remove anyone who should no longer have access.

## 3. Record and switch patients

1. On the first agenda row choose **Discuss**. Check **Currently discussing** before anyone speaks about the patient. You need a patient selection to start recording.
2. Choose **Start recording**, allow microphone access and expand **Microphone and coverage** to confirm your microphone connected. Check **People** → **Participant microphones** for remote sources.
3. For practice, say “Patient one will return on Monday.” Choose **Next patient** and wait until **Currently discussing** shows **Patient 2**. Then say “Patient two will return on Friday.”
4. Use **Switch patient** or **Discuss** to revisit a patient. Choose **General discussion** for business unrelated to a patient and check for **No patient selected**. Recording continues. Choose **Pause** if you need recording to stop temporarily, then **Resume recording** when ready.

**View drafts** leaves the discussion patient unchanged. Always check the banner before continuing. If another tab changed the selection, refresh and verify it before starting.

Each switch schedules a draft for the patient you left. For a mistaken switch, choose **Undo switch** within 30 seconds, before another switch or generation starts. **Generate now** starts the completeness checks early. Returning to a patient cancels their pending automatic draft. Check the transcript if you missed the undo window or switched late.

## 4. Check coverage and correct the transcript

Choose **Finish discussion and review** after the last patient. This pauses recording, keeps guests in the room and lets you review work for all patients. Guests following you now see the patient whose draft you open.

**Stop recording** permanently ends recording for this meeting. Use it only if you will need no further discussion on record. Check for a final audio warning even if recording stopped successfully.

Under **Microphone and coverage**, check **Recording coverage** for each microphone. **Speech detected** and **Quiet** describe a live signal. Neither confirms that OpenScribe saved the audio. If you see a gap or unconfirmed final audio, verify the missing interval with the team. To record a recap from team review, choose **Resume discussion**, check the patient and choose **Resume recording**. Finish discussion again. Earlier drafts keep their warnings.

To fix a late switch in the practice meeting, suppose the Friday sentence appears under Patient 1.

1. Choose **Transcript** → **Open transcript review** and open the saved part containing the sentence.
2. Highlight just the Friday sentence. Use **Select whole part** only if all its speech belongs together.
3. Choose **Patient 2** and **Assign to patient**. Check **Current assignments** for both sentences. If you cannot verify the patient, choose **Needs assignment**. For unrelated speech choose **Exclude as not patient related**.
4. Check both patients’ drafts. A saved draft can still contain the misassigned sentence. Generate fresh versions from the corrected speech and check that Monday and Friday appear under the right patients.

If your speech service supports it, you can request speaker labels per microphone before recording or while paused. In transcript review, match a label to a person on that microphone’s roster only when you know who spoke. The match applies to that audio part alone. Override an individual turn if needed. Speaker changes leave patient assignments intact. Generate a new version to include corrected attribution.

## 5. Generate and verify each note

Work through **Clinical notes** one patient at a time. The current workspace has no **Generate all** action for the whole agenda. Choose **View drafts** for a patient and check the generation status. Choose **Refresh drafts** to fetch new versions. Use **Generate draft** to request a new version with the current template and assignments.

| What you see | What to do |
| --- | --- |
| Transcription still processing | Wait for the saved audio to finish transcribing. Check coverage separately for missing audio. |
| Failed transcription | Choose **Retry transcription** when offered. OpenScribe checks completeness again after a successful retry. |
| Unresolved transcription | If you can safely review a partial result, choose **Generate incomplete draft** and confirm. It uses only assigned speech. Check the incomplete-source warning and verify omissions with the team. |
| Draft generation failed | Follow the displayed guidance. After automatic retries finish, check the template and choose **Generate draft** again. |
| **Patient assignment changed**, a deleted contribution, changed source or uncertain speaker | Compare the draft with the corrected transcript. Check for another patient’s information and verify who agreed to each action. |

1. Choose the intended **Draft version**. Verify the patient, decisions, uncertainties, action owners and deadlines with the team. Resolve gaps before relying on the note.
2. Choose **Edit draft**, correct the wording and **Save draft**. Editing a note leaves the transcript unchanged.
3. Read the saved version and choose **Mark reviewed**. Choose **Copy note** to copy the note and patient identity. Confirm the correct EPR record, paste and check the saved entry. A copied marker confirms only the clipboard write.
4. Repeat for each patient. If you change a copied note, review and copy the new revision and check the EPR again.

## 6. Close, return or delete

At the bottom of the room, choose **Close meeting**. Check the outstanding reviews, copies, generation work, speaker warnings and deletion deadline before confirming. Closing permanently ends guest access. It does not start new generation work.

Until **Deletes on**, select the closed meeting by name to review, edit and copy saved notes. Use **Regenerate from saved speech** when available. If OpenScribe confirms unresolved transcription, it may offer **Generate incomplete draft** instead. Neither action reopens the room. Closure does not extend the deadline.

To delete early, verify that you have saved the required notes in the correct records. In **Your meetings**, choose the bin beside the meeting, check its name and confirm **Delete**. This permanently removes the agenda, transcript and saved notes and ends guest access. At expiry you lose access even if background cleanup is still running.

## Recover access or remove a contribution

**Lost host control.** Guests lose access to patient details and drafts while you reconnect. Open the meeting and choose **Open host control**. Use **Take over host control** only if you intend to disconnect the other tab. Check the roster, remove unexpected participants and choose **Restore guest access**. Verify the discussion patient, recording state and microphone connections. Use **Connect microphone** if recording is active but your microphone is disconnected.

**Remove a guest.** In **People** → **Participant roster**, choose **Remove** to end access and keep saved speech. To erase speech as well, choose **Remove and delete contribution**. Only confirm sole use if you know nobody else used that microphone. Otherwise choose **Shared or unsure: review speech**, select the relevant ranges and use **Add selected speech** before **Remove and delete selected speech**.

**Erase a transcript range.** In transcript review, highlight the exact range and choose **Delete selected speech**. Check all affected audio parts before confirming **Delete contribution**. Deletion can erase another voice in the same audio part. Independently attributed text outside your selection remains. Check existing drafts and any that finish later for deleted information. Saved draft text can survive deletion with a warning.

For operational details, see [MDT meetings](../mdt.md).

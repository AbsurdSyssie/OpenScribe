# Clinician team transfer

## Account and approval

- Add a system-admin move action in Members for a non-admin account. Require a different active destination and an explicit regular-member or team-leader role. The source team may have no active leader.
- If the account has unexpired consultations, require the admin to confirm data-controller permission for this move and briefly describe the approval. Ask for approval context only, excluding patient or consultation details. Without approval, wait for owner deletion or expiry and verify eligibility on the server. Keep concise transfer metadata in the security audit. Store any unstructured approval description under a restricted persistence boundary and never emit it to general logs or worker messages.
- Move the existing account. Revoke its sessions in the transfer transaction. Show a one-time notice after sign-in and send a post-commit transactional email using the existing sender. A delivery failure does not undo the move.

## Active capture and pending work

- Block moves and managed account deletion, including deletion through a team, during active audio capture. An open editor does not count. Preserve server-owned Deepgram and Telehealth state. Give local recorder modes a bounded server-visible capture lease renewed until the recorder and final accepted uploads stop. Serialize admission and destructive operations on the owner row. Account for older browser code when rolling out the capture protocol.
- A normal move waits for outstanding accepted work. A force move rejects active capture, durably records the request, fences new admissions, cancels work that has not been submitted, and automatically completes when existing provider work and source writes are terminal. Preserve dispatch claims, duplicate delivery behavior, cleanup and quota settlement. Revalidate membership, destination and approval before committing. Report safe blocker and status information.
- Require the clinician to resolve open split reviews and recoverable live capture gaps before moving. Release the admission fence if an in-flight job creates one of these blockers while a force move waits. Keep completed capture receipts and split results available to their owner.

## Consultation and quota continuity

- Keep account and consultation IDs, owner encryption, and original retention expiry. Record former operational teams with the consultation so repeated moves preserve provenance and source-team deletion dependencies. Restamp the current operational scope of the root and living source rows as needed. Preserve completed processing artifacts and original attribution.
- Keep historical content visible and editable only to its owner. For new recording, redaction, generation and retries on transferred roots, resolve current destination policy and fresh compatible snapshots. Do not rerun a historical provider attempt or carry forward its credential, approval, template, or redaction policy. Keep live execution scope checks. Bind historical reads to owner, root, expiry and related artifact identities.
- Keep accessible asset preferences. Use the existing Template fallback and leave the Quick Action picker unselected. Generation with destination assets creates a new draft and preserves the existing draft.
- Preserve account quota limits, grants and usage. Historical attempts remain attributed to their original team. Block old-team hard deletion while continued consultations or current-window quota would be lost. Preserve normal owner/account deletion semantics for the destination once capture has stopped.

## Verification

- Add focused coverage for authorization, approval, live capture, concurrent admissions, force cancellation and recovery, multi-hop moves, owner access and redaction provenance, provider selection, quota, team deletion, and notices. Check migration upgrade and downgrade. Update maintained admin, auth, capture and worker docs. If API routes change, update the audit manifest and run the API authorization audit after pytest.

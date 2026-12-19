# Hallucination Check

## Status

Implemented for structured Template note generation. This document records the current design contract rather than a future schema proposal.

The checker reviews a redacted first-pass structured note against the redacted sources used for generation, applies only validated exact-string edits, and stores the final checked or unchecked result under the normal owner-content encryption boundary.

An enabled checker can use the team's frozen [LLM backup provider](llm-providers.md#team-backup-provider) after an eligible provider or output-validation failure. It keeps the same redacted sources and exact-edit validation contract. Backup availability does not enable a skipped checker or bypass quota; a failed check still preserves the existing unchecked-draft behavior.

Before checking, generation commits the validated structured draft and sections under the existing owner encryption boundary and records `validated_draft_at`. The primary checker has at most 30 seconds, including its existing invalid-output retry. A configured backup checker has its own 30-second call budget; both remain subject to the active ordinary generation attempt's 150-second deadline and the transcript retention boundary. If lifecycle reconciliation expires checking or the main attempt, it promotes only an already validated encrypted draft whose transcript root remains live to ready. It marks checking unavailable only when saved checker configuration or an attempt shows that checking was selected; a crash before checker selection preserves the existing status. Submitted ambiguous attempts retain conservative unknown settlement. An expired or deleted root is never promoted. Late generation or checker results cannot replace a ready, edited or terminal document. With no selected checker, normal completion remains `skipped_not_configured`.

For newly accepted ordinary Template notes, the checker uses the former Normal limits of 50 edits and a nominal 1,600 completion tokens, subject to its existing provider and model overrides. The clinician's length preference guides the note-writing prompt. Previously accepted notes retain their original checker limits.

Current route/provider/generation behavior is also documented in [api.md](api.md), [llm-providers.md](llm-providers.md), [security.md](security.md), and [transcript-capture.md](transcript-capture.md).

## Scope

Applicable:

- `generator_type=template`;
- structured EMIS output;
- redacted transcript source where used;
- redacted Working note where used;
- redacted post-consultation dictation where used;
- system-admin-selected team checker LLM configuration;
- owner-visible checked/unchecked status;
- admin-visible bounded non-content status/reason metadata;
- separate provider attempt/usage accounting for checker calls;
- owner-only localhost development debug data when explicitly enabled.

Not applicable:

- freeform Template output;
- follow-up documents;
- Quick Actions;
- production exposure of first-pass note/checker edits;
- plaintext sources or original PII;
- storing raw checker responses;
- adding sections or making clinical inferences not supported by source evidence.

## Evidence standard

The checker treats supplied redacted sources as the only evidence.

- It can preserve cleaned wording only when the fact and certainty remain equivalent.
- It cannot add diagnoses, treatment, medication, investigation, advice, safety-netting, follow-up, symptoms, duration, negatives, or examination findings based on clinical plausibility.
- It can remove unsupported text or soften it only when the softer wording is itself supported.
- Transcription messiness does not justify inventing missing detail.

This is a bounded post-generation consistency check, not an independent clinical reasoning or safety guarantee. The final note remains a draft requiring clinician review.

## Privacy boundary

Checker input:

- redacted transcript text;
- redacted Working-note content;
- redacted dictation content;
- redacted first-pass structured note;
- only the sources that participated in first-pass generation.

The checker does not receive plaintext owner content or original PII values. Reidentification, where applicable, occurs only after the checker stage.

Allowed metadata:

- team/config/attempt/document IDs;
- adapter/provider/model labels;
- status/reason code;
- duration/token counts;
- applied edit count;
- timestamps.

The `openscribe.usage` logger emits separate `llm_hallucination_check_started`, `completed`, `failed` and `skipped` events (each uses the `llm_hallucination_check_` prefix). Default messages include `stage=checker`, generator category, document/transcript/owner/team IDs, controlled status and error category; structured fields also carry available numeric usage and safe error codes. Checker failures use warning level. The checker captures an immutable logging context before its transactions, so logging after commit or rollback does not refresh ORM objects. These operational events do not add provider calls, database commits or usage charges. A validation retry can produce a failed attempt followed by another start; a failed attempt does not establish the final document's checker status.

Forbidden in logs, audit, usage, attempt/error metadata:

- transcript/Working-note/dictation/note text;
- prompt/checker response body;
- original PII values;
- credentials, tokens, or Vault references.

## Configuration

System administrators can configure/clear a team hallucination-check selection using an existing ready LLM config and optional allowed model override.

- Team leaders and normal users cannot manage the checker selection.
- The selected config must remain valid for the team/policy.
- No raw credential is stored in the selection.
- The checker resolves the selected config's Vault/deployment identity through the ordinary LLM runtime.
- Missing/invalid/unavailable checker configuration produces an unchecked note rather than silently falling back to a different provider.

At generation acceptance, checker-capable structured Template work freezes one of three checker states on the owner-encrypted GeneratedDocument: not configured, configured with a non-secret provider/model snapshot, or configured but invalid under the saved model allowance. Non-checker work stores an explicit not-configured state without referencing a checker provider. The checker uses the accepted choice when generation reaches the checking stage. Later model-policy or checker-selection changes apply to new work; the checker does not follow a new provider default or recheck a frozen model against the current allowance. Current lifecycle, team/config identity, credential, quota, deadline, and transcript-retention checks still apply. A checker that is disabled or unavailable fails open and leaves a safe unchecked status.

Consultation-split batches freeze the same state at acceptance. Optional split verification uses that batch snapshot when it queues its child execution, so later administrator changes cannot redirect an already accepted batch. Pre-upgrade pending work has no acceptance snapshot and retains its legacy live-selection behavior while the provider-policy and checker-selection services block mutations until those jobs and batches drain.

## Generated-document metadata

Generated documents store bounded checker metadata such as:

- internal checker status;
- selected config/model/provider snapshot metadata;
- completion time;
- applied edit count;
- optional encrypted development debug payload under the explicit local-debug gate.

Internal outcomes distinguish not-applicable, not-configured/invalid/skipped/failure, checked-unchanged, and checked-corrected states. User-facing output reduces these to:

- `checked`;
- `unchecked`;
- `not_applicable`.

Admins can see safe reason metadata but not first-pass/final content.

## Response and patch contract

The checker returns JSON only:

```json
{"status":"unchanged"}
```

or:

```json
{
  "status": "corrected",
  "edits": [
    {
      "section_key": "problem",
      "original": "exact existing substring",
      "replacement": "supported replacement or empty string"
    }
  ]
}
```

Validation rules:

- duplicate JSON object keys at any depth are rejected as ambiguous;
- status is exactly `unchanged` or `corrected`;
- corrected requires at least one edit;
- section key must be an existing output section or the supported title target;
- no new sections;
- original is non-empty and occurs exactly once in the target;
- matching is exact, not regex/fuzzy/global replace;
- replacement can be empty for section content but cannot make the title empty;
- repeated text requires a longer unique substring;
- edits apply deterministically in note order;
- empty sections are omitted after patching;
- section order remains unchanged;
- output is revalidated through the structured-note contract.

Invalid response/schema/patch application gets one bounded retry. Failure after retry, including duplicate keys, preserves the valid first-pass note unchanged as unchecked rather than blocking note creation or applying an ambiguous patch.

## Provider and quota lifecycle

Checker work uses the existing LLM provider runtime and accounting boundary:

1. first-pass generation produces a valid redacted structured note;
2. checker selection/config/model metadata is resolved/snapshotted;
3. quota/provider attempt is claimed/submitted through normal lifecycle controls;
4. checker receives only redacted evidence and first-pass note;
5. response is validated and edits are applied exactly;
6. final result is reidentified as applicable, validated, encrypted, and persisted;
7. checker status/usage safe metadata is settled;
8. raw response and first-pass content are discarded unless explicit local debug capture is enabled.

Provider failure, malformed output, or patch failure yields an unchecked note with safe status metadata.

## Development debug visibility

`HALLUCINATION_CHECK_DEBUG_UI=1` enables an explicit development-only owner debug path.
The workspace renders the debug card only when that authorized path captured a payload for the selected note.

Guardrails:

- disabled by default;
- localhost seeded-development owner authorization;
- not available to team leaders/system administrators merely by role;
- encrypted at rest under the generated-document owner;
- deleted with the generated document/transcript root;
- excluded from logs, audit, usage, provider metadata, and normal production responses;
- contains no credentials or original PII values.

Terminal provider and credential failures store only allowlisted failure codes, a
safe provider error code, a valid HTTP status, and the retry count. They do not
store error messages, prompts, provider responses, or content-bearing debug fields.

The owner-only debug route is a testing aid, not a support/production observability mechanism.

## Testing requirements

Cover:

- team checker selection authorization/validity;
- applicable versus not-applicable generator/mode cases;
- missing/invalid checker produces unchecked output;
- redacted-source-only prompt construction;
- exact patch validation and one retry;
- unsupported/new sections and repeated/nonexistent substrings rejected;
- fail-open-to-valid-unchecked note behavior;
- usage/quota/provider-attempt metadata;
- no raw checker/source content in persistence/log/audit/error fields;
- owner-only debug gate and production disablement;
- final structured JSON validation and encrypted persistence.

## Remaining roadmap

Do not expand the checker to freeform notes, follow-ups, Quick Actions, fuzzy rewriting, plaintext source access, or production first-pass visibility without a focused privacy/clinical-safety design and corresponding migrations/services/tests/documentation.

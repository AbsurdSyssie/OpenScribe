# Synthetic redaction benchmark

This folder contains artificial consultation text and labelled character ranges for the built-in Presidio redaction pipeline. Use it only for local synthetic evaluation. It does not estimate performance on real consultations.

## Sanitized corpus

The current corpus is [`corpus-v10.json`](corpus-v10.json): 68 retained cases, with 136 required-redaction labels and 246 preserve labels. Earlier corpus snapshots `corpus-v2.json` through `corpus-v9.json` are also retained with the removed source records omitted. `corpus-v1.json` and its input archive are not distributed.

The previously supplied transcript records and their repeated copies were removed from every retained version. Earlier reports that included their case IDs, labels, or offsets were removed as well. The only checked-in report is the fresh [`v10-native-sanitized.json`](results/v10-native-sanitized.json), generated from the current corpus. It contains aggregate labels, case IDs, offsets, and detector metadata, but no transcript text.

The required national-health-identifier label uses a published check-digit example from the Open Health Technology Foundation [`nhs-number` documentation](https://openhealthtechnology.org/projects/nhs-number/). It is a synthetic benchmark control, not an NHS-issued or officially reserved test record. Do not use it in a live service.

## Labels and scoring

Each annotation records a half-open character range, its exact text, a category, and whether the detector should redact (`redact`) or preserve (`preserve`) it. Offsets refer to the exact transcript string, including speaker labels, line breaks, and recognition errors.

- Required-redaction labels are scored as full, partial, or uncovered character coverage.
- Any masked part of a preserve label counts as a false positive.
- Unlabelled text is outside the score.
- Label realistic names, addresses, contact details, and identifiers for redaction. Label clinical wording, medicines, values, and public care locations for preservation.

Do not add real patient information or paste transcript text into reports, issue comments, or logs. Use fictional names and synthetic identifiers. Reports contain offsets and case identifiers so failures can be located in the local corpus without copying text into the report.

## Reproduce the sanitized baseline

Run from the repository root with the project's virtual environment. This command uses the pinned native configuration, threshold 0.35, the combined native address rules, and the bundled suffix-list snapshot. It does not use a database or provider.

```bash
.venv/bin/python -m scripts.redaction_benchmark \
  plans/redaction-work/corpus-v10.json \
  --native-config plans/redaction-work/configs/baseline-native.yaml \
  --address-trial combined \
  --output /tmp/openscribe-redaction-v10.json
```

Add `--diagnostics` to include detection offsets and entity types for label-by-label review. The checked-in report was generated with the same options. The runner records hashes for the corpus, configuration, code, and medication list, plus the model and dependency versions. A change to any input requires a new report; keep prior evidence as dated records rather than editing its metadata.

For a medicine-list refresh, first capture the baseline and then compare the candidate as described in [Updating the redaction medicines list](../../docs/updating-redaction-medicines.md). Downloaded PCA and dm+d source data belong in the ignored local folders used by the generator; they are not transcript inputs and must not be added here.

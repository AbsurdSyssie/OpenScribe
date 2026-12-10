# Synthetic redaction benchmark

This branch experiment measures the built-in OpenScribe redaction pipeline. It uses only synthetic transcripts. The supplied ZIP provides the first 21 cases. Additional cases exercise errors found during tuning. Keep every candidate and its score report so a later round can reproduce the comparison.

## Local inputs and code

- `openscribe_synthetic_transcripts.zip` is the local source archive for the supplied synthetic transcripts.
- `dm+d/nhsbsa_dmd_10.2.0_20261019000001.zip` and `dm+d/nhsbsa_dmdbonus_10.2.0_20261019000001.zip` are local reference data archives. They provide medicine names and aliases, not benchmark transcript inputs.
- `source-data/pca_summary_tables_2025_26_v001.xlsx` is the [NHSBSA national summary workbook for financial year 2025/26](https://nhsbsa-opendata.s3.eu-west-2.amazonaws.com/pca/pca_summary_tables_2025_26_v001.xlsx). Use `Chemical_Substances` to rank by dispensed items. SHA-256 `56d842e23c458a4cedaf1dec9de0200b5f1b26a3bccb795dc0f0069d7ccde6fe`.
- The benchmark runner and its focused tests remain at [`scripts/redaction_benchmark.py`](../../scripts/redaction_benchmark.py) and [`tests/test_redaction_benchmark.py`](../../tests/test_redaction_benchmark.py).

The [NHSBSA 2025/26 Prescription Cost Analysis for England](https://www.nhsbsa.nhs.uk/statistical-collections/prescription-cost-analysis-england/prescription-cost-analysis-england-202526) covers community dispensing. OpenScribe loads the compact [medicine list](../../app/redaction/medications.json) once per process and checks spans that Presidio returns against it.

## Medicine list

The generator takes annual `Total Items` from `Chemical_Substances` for BNF chapters 01–15. It resolves each substance to one dm+d generic name by exact canonical name or through the workbook’s SNOMED product codes and dm+d product links. It adds counts when multiple substance codes resolve to the same name, then selects the first 500 by volume. Unresolved or ambiguous matches stay out of the ranking. This is an England community dispensing list. NHSBSA Copyright 2021-2026. The source data are available under the [Open Government Licence](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/).

Reviewed exact aliases include Augmentin, Calpol, Eliquis, Nurofen, Panadol, and Ventolin from the dm+d trade-family data and [valproate](https://www.england.nhs.uk/wp-content/uploads/2023/05/Patient-decision-support-tool-is-valproate-the-right-epilepsy-treatment-for-me.pdf) from NHS England. The current filter compares whole detections with the list regardless of capitalisation. `Senna` also requires local context because it can be a person’s name. The transcript retains its original spelling.

Regenerate the list from the local source files with `.venv/bin/python scripts/build_redaction_medicines.py`. The running app only reads the generated JSON. On a corpus benchmark, use `--legacy-medication-terms` to limit the list to the original four medicine terms. The report records that mode and the medicine list checksum.

## Labels and scoring

Annotate the transcript before running the detector. Each label records a half-open character range, its exact text, a category, and whether OpenScribe should redact or preserve it. Label each occurrence separately. Use the exact text supplied to the detector, including speaker markers, line breaks, and speech-recognition errors.

- Mark names of patients, relatives, and clinicians, private addresses, and personal contact details and identifiers for redaction.
- Mark medicines, clinical terms and values, generic family relationships, and public care locations for preservation. Include both public care locations and private addresses using similar words where practical.
- Count full coverage of a redact label as a hit. Record partial coverage and complete misses separately.
- Count any masked part of an explicit preserve label as a false positive. A mask can correctly cover a name and still incorrectly cover an adjacent clinical or family term. Unlabelled text stays outside the score.

Compare configurations using the same corpus version. Prioritise fewer false positives while examining the specific PII misses each change introduces. Keep intermediate results even when they score worse. Review the type and context of newly exposed PII before selecting a configuration.

## Reproduce a run

Run from the repository root with the project's virtual environment. The baseline uses OpenScribe's native configuration, built-in filters, and overlap resolver at the application threshold of 0.35. `configs/baseline-native.yaml` is a copy of the native YAML used for these runs. Candidate JSON files describe benchmark-only changes to the same pipeline. The reports record input, configuration, and code hashes and the installed model and dependency versions.

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/python -m scripts.redaction_benchmark \
  plans/redaction-work/corpus-v1.json \
  --native-config plans/redaction-work/configs/baseline-native.yaml \
  --candidate plans/redaction-work/configs/01-medication-and-family.json \
  --diagnostics --output /tmp/openscribe-redaction-benchmark.json
```

Omit `--candidate` for a baseline-only run. `--diagnostics` adds detected offsets and entity types. Reports use case IDs, labels, and offsets to locate failures in the synthetic corpus. They contain no transcript excerpts. The benchmark runs locally and makes no database or provider requests.

## First pass findings

The baseline uses the native Presidio configuration from `c14a306`. The first corpus has 21 supplied transcripts and 187 preserve labels. The second corpus retains those rows and adds 13 fresh transcripts. It has 209 preserve labels and 36 required PII labels. The supplied transcripts alone had no required PII labels.

| Configuration | v1 false positives | v2 false positives | v2 PII fully covered | v2 PII partly covered | v2 PII completely missed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Branch baseline | 36 | 39 | 25 | 7 | 4 |
| 01 · Exact medication and family terms | 28 | 31 | 23 | 7 | 6 |
| 02 · Also keep the standalone `Clinician` role label | 0 | 3 | 23 | 7 | 6 |
| 03 · Also keep St Thomas’ Hospital and merge crossing detections | 0 | 1 | 24 | 6 | 6 |

Trial 03 preserved two hospital mentions and fully covered a postcode the earlier trials covered only in part. The remaining false positive was a scheduled clinical date. As in trials 01 and 02, the family list also exposed two occurrences of a synthetic surname that matched a family term. The baseline covered both. The lower false-positive count is driven partly by 28 occurrences of one repeated speaker label. These are in-corpus results. The third trial used findings from the added cases, and Presidio may discard competing recognizer results before the benchmark sees them.

## Second pass findings

Corpus v3 retains all 34 prior cases and adds 12 independently labelled messy transcripts. It has 244 preserve labels and 57 required PII labels. The new cases include family words in names and in ordinary relationship references, hospitals and private street addresses in the same passage, and overlapping names and addresses. The trial configurations change one setting at a time against the same native baseline. The reports for v1 and v2 retain their original harness fingerprint.

| Configuration | False positives | PII fully covered | PII partly covered | PII completely missed |
| --- | ---: | ---: | ---: | ---: |
| Branch baseline | 40 | 33 | 19 | 5 |
| 03 · First-pass combined trial, rerun on v3 | 1 | 32 | 18 | 7 |
| 04 · Exact St Thomas’ Hospital matches only | 37 | 33 | 19 | 5 |
| 05 · Merge overlapping detection spans only | 40 | 34 | 18 | 5 |
| 06 · Contextual family terms only | 40 | 33 | 19 | 5 |

- Trial 04 preserved three hospital mentions, including one in the fresh cases, with no change in labelled PII coverage.
- Trial 05 fully covered one previously partial postcode and masked more characters in three private addresses from the fresh cases. Those addresses remained partial. It introduced no new false positives.
- Trial 06 only exempts an exact family term with an immediately preceding determiner and no recognised name cue. It retained both surname detections that trial 03 dropped. It changed no labelled coverage from the baseline and did not resolve the three relationship false positives. The fresh cases also showed a name already partly missed by the baseline whose coverage fell further under trial 03.

Trials 04 and 05 merit separate follow-up. These results measure this synthetic corpus and the recognizer results returned by the pinned Presidio pipeline. Both changes remain benchmark experiments.

## Native speaker, medication, and family rules

Corpus v4 retains the same 46 synthetic transcripts and changes one annotation. The explicit calendar date `05/06/2026` is required PII even when documenting a clinical result. Rescoring the saved v3 baseline on the v4 labels gives 39 false positives, with 34 fully masked PII spans, 19 partially masked spans, and five misses.

The [v4 native report](results/v4-native.json) uses the same Presidio model and recognizers. The new native filters reduce false positives from 39 to four, preserving 28 `Clinician` speaker labels, five medication mentions, and two family-history terms. The four remaining false positives are three public-hospital mentions and one ambiguous use of a family word. The date remains fully masked, and a per-character comparison found identical coverage on all 58 required PII labels. The benchmark is synthetic and measures only its labelled spans.

## Ranked medicine list verification

Corpus v5 retains the 46 v4 cases and adds 11 synthetic cases covering generics, brands, shortened terms, and collisions with names. The [legacy report](results/v5-legacy.json) reproduced the earlier 46 cases and had 13 false positives across v5. The [ranked-list report](results/v5-native.json) had 11. The two changes preserved `Ventolin` as part of `Ventolin inhaler` and `Eliquis` in an explicit dose statement. Every character of the 85 required PII labels had identical masking coverage between the runs.

## Unlabelled, noisy speech

The [v6 corpus](corpus-v6.json) adds synthetic single-paragraph transcripts with broken words, phonetic substitutions, false starts, filler sounds, and irregular punctuation. The new transcript strings have no speaker labels or line breaks. The distortions are hand-authored examples of possible speech-recognition errors. Annotations refer to the text as written, including misspellings and partial words.

The 22 new cases add 103 preserve labels and 26 required PII labels. The [native report](results/v6-native.json) reproduces the prior 57 cases and shows 14 false positives on the new batch, including eight medication mentions, one hospital, one relationship term, and four acknowledgements. The detector masked all three `Mhmm` examples and the one `Mhmmm` example. It preserved all 19 labelled fillers. It fully masked 14 required spans, partly masked nine, and missed three. The email recognizer used the bundled public suffix snapshot for this offline run.

The [v7 corpus](corpus-v7.json) removes the optional `Dr` title from 11 required name labels. The [v7 report](results/v7-native.json) has identical detector spans. With the corrected labels, the 22 new cases have 19 fully masked identifiers, four partly masked, and three missed. The partly masked spans are three street addresses and one email address. The three missed spans are dates written out in words.

The [written-date report](results/v7-written-dates-native.json) reruns the same corpus with the new native recognizer. It fully masks `six July`, `seventh of June`, and `third of April`. The other annotated spans retain the same masking coverage. Across all 79 cases, there are 70 full identifier detections, 30 partial detections, 11 misses, and 25 false positives.

## Realistic name examples and UK address components

[Corpus v8](corpus-v8.json) replaces deliberately implausible medicine-related person names in nine scenarios with plausible fictional names. It keeps the useful medication mentions and limits the edited name labels to the identifying words. Earlier corpora and reports record the original experiments.

The [v8 native report](results/v8-native.json) uses the same detector as the preceding run. Results match v7 on all 70 unedited cases. Counts for the nine edited cases reflect the replacement names and the revised labels.

The [UK address component list](uk-address-components.md) collects candidate street suffixes, house and flat identifier formats, and clinician-led address-confirmation language for a future recognizer. It also lists ordinary clinical uses of these words to include in negative controls.

## House numbers are optional in address scoring

[Corpus v9](corpus-v9.json) treats leading house and flat numbers as optional in postal-address labels. The street and associated locality and postcode remain required. Letters and digits determine coverage within these address labels, so punctuation between already masked components does not turn an otherwise complete mask into a partial result. The standalone postcode labels retain their existing scoring.

The [v9 report](results/v9-native.json) has the same detector spans as v8. Three of the ten postal addresses now score as fully masked: St Anne’s Rd, Acacia Close, and Foxglove Close. Seven remain partial, and one separate postcode remains partial.

## Native UK street detection and address overlap

Use [corpus v10](corpus-v10.json) for new runs. It retains all 79 v9 cases and adds 10 independently annotated, single-paragraph synthetic cases. The new cases include clinician readbacks, abbreviated and possessive street names, adjacent addresses, incomplete postcodes, and clinical and hospital text to preserve.

Use the trial switch to run each change separately and both together. The four modes use the same Presidio configuration and the bundled public suffix snapshot.

```bash
for mode in baseline overlap-only street-only combined; do
  .venv/bin/python -m scripts.redaction_benchmark plans/redaction-work/corpus-v10.json \
    --native-config plans/redaction-work/configs/baseline-native.yaml \
    --address-trial "$mode" --diagnostics \
    --output "plans/redaction-work/results/v10-${mode}-native.json"
done
```

| Trial | Postal addresses fully masked | Standalone postcodes fully masked | All identifiers full / partial / missed | False positives |
| --- | ---: | ---: | ---: | ---: |
| [Baseline](results/v10-baseline-native.json) | 8 / 21 | 1 / 2 | 97 / 25 / 14 | 26 |
| [Overlap only](results/v10-overlap-only-native.json) | 12 / 21 | 2 / 2 | 102 / 20 / 14 | 26 |
| [Street detection only](results/v10-street-only-native.json) | 20 / 21 | 1 / 2 | 109 / 13 / 14 | 26 |
| [Both changes](results/v10-combined-native.json) | 21 / 21 | 2 / 2 | 111 / 11 / 14 | 26 |

The disabled trial reproduces the v9 detections exactly on the 79 shared cases. Taken together, the changes fully mask 14 previously partial identifiers. Across the four trials, every previously masked identifying character stays covered and the same 26 labelled preserve spans are masked. The new public-hospital example, St Cuthbert’s Hospital, is already a false positive in the baseline.

## Exact medicine matches without context

The [exact medicine report](results/v10-exact-medicine-native.json) reruns the combined trial on all 89 transcripts with unconditional whole-span medicine exemptions. Medication false positives fell from 14 to 3, and total false positives fell from 26 to 15. The remaining medication false positives were `Vento-lin`, `Penicillin`, and `Sulfa`. None is an exact entry in the loaded list.

One synthetic person name, `Senna`, went from fully masked to visible because it exactly matches the listed medicine. Every other required label retained the same masked characters. All 21 addresses and both standalone postcodes remained fully masked.

The [Senna context report](results/v10-senna-context-native.json) restores the mask on the synthetic person named `Senna` and preserves the medicine mention in the same transcript. The other labelled spans retain their previous coverage, including the 15 false positives. The context check applies only to exact `Senna` detections.

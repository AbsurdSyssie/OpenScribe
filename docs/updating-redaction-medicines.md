# Updating the redaction medicines list

OpenScribe masks personal identifiers in consultation transcripts before sending text to a language model. Its built-in Presidio detector can mistake a medicine for a person's name. The medicines list helps keep that clinical detail visible. A word can also be a real name, so a list update can expose an identifier or mask information a clinician needs. Use only synthetic transcripts and fictional names when testing. [Redaction and personal information in OpenScribe](transcript-capture.md#redaction-and-pii)

The application ships a small text file, `app/redaction/medications.json`, with 500 ranked generic names and a short list of reviewed alternative names. It checks eligible detections from Presidio’s spaCy recognizer against these entries without regard to capitalisation. That recognizer uses a local English language model. Identity cues and other redaction protections still apply. This list reflects community dispensing in England. It is used for redaction decisions only. [Shipped list](../app/redaction/medications.json)

## 1. Prepare a local checkout

Use Bash on a development machine with Git, Python 3.12, and the usual shell tools (`sha256sum`, `diff`, `cp`, and `tar`). Run the commands from the root of the repository in the same terminal so the paths set below remain available. Start with the Git commit ID or remote branch name for the OpenScribe release you intend to update. Use a release that contains the medicines list and both benchmark runners described here. If you already have a clean checkout, skip the clone and use the same release selection.

```bash
git clone https://github.com/AbsurdSyssie/OpenScribe.git
cd OpenScribe
read -r -p 'Git commit ID or remote branch of the release to update: ' release_ref
git switch -c refresh-redaction-medicines "$release_ref"
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
export APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app
```

The generator uses Python's standard library. The development requirements also install Presidio, its pinned spaCy model, and pytest. The generation and benchmark commands need no running OpenScribe server, test database, or provider credentials. Docker with the Compose plugin is one way to start the local services needed by pytest in step 6. [Local setup](setup.md), [test requirements](testing.md#install-test-dependencies)

## 2. Download and check the two source files

1. **Annual PCA workbook.** On the NHS Business Services Authority (NHSBSA) Prescription Cost Analysis (PCA) page, choose the England publication for the financial year you want. Under **Summary tables** download **National summary tables - financial year**. Save the original `.xlsx` file in `plans/redaction-work/source-data/`. The workbook must have the `Chemical_Substances` and `SNOMED_Codes` sheets. Use the national Excel workbook, since the script reads those sheets and fixed column positions. Check the publication and correction notices for a revised workbook. [PCA releases](https://www.nhsbsa.nhs.uk/statistical-collections/prescription-cost-analysis-england), [correction notices](https://www.nhsbsa.nhs.uk/announcements/notices-correction/prescription-cost-analysis-england-notices-correction)
2. **Core dm+d archive.** The NHS Dictionary of Medicines and Devices (dm+d) supplies the medicine names and product relationships. Create an account or sign in to the NHS Technology Reference Update Distribution (TRUD) service. Subscribe to **NHSBSA dm+d** (item 24), accept its licence, and download the ZIP for the chosen release from its Releases page. Save the original `nhsbsa_dmd_*.zip` in `plans/redaction-work/dm+d/`. Leave it zipped. The generator expects top-level `f_vtm2_*.xml`, `f_vmp2_*.xml`, and `f_amp2_*.xml` entries inside it. Access requires an open TRUD account and the item's licence applies to use and reuse. [TRUD releases](https://isd.digital.nhs.uk/trud/users/guest/filters/0/categories/6/items/24/releases), [core dm+d licence](https://isd.digital.nhs.uk/trud/users/guest/filters/0/categories/6/items/24/licences)

To create the two folders before saving the downloads, run:

```bash
mkdir -p plans/redaction-work/source-data plans/redaction-work/dm+d
```

Git ignores both folders. Keep the original filenames and release versions so you can return to an earlier source pair. Set the two paths to the files you downloaded. The example paths below reproduce the original list.

```bash
pca='plans/redaction-work/source-data/pca_summary_tables_2025_26_v001.xlsx'
dmd='plans/redaction-work/dm+d/nhsbsa_dmd_10.2.0_20261019000001.zip'
sha256sum "$pca" "$dmd"
.venv/bin/python -m zipfile -t "$pca"
.venv/bin/python -m zipfile -t "$dmd"
```

Compare the dm+d SHA-256 fingerprint with the value shown for that ZIP on TRUD. Compare the workbook fingerprint with the publisher's if supplied, or record the one you calculated from the official download. The ZIP tests detect a damaged download. Record each source's official link, filename, version or year, release date, and SHA-256. [How to check a TRUD release hash](https://isd.digital.nhs.uk/trud/users/guest/filters/0/releases-help/sha256)

The original list used the 2025/26 national financial-year workbook, SHA-256 `56d842e23c458a4cedaf1dec9de0200b5f1b26a3bccb795dc0f0069d7ccde6fe`, and core dm+d **10.2.0**, released **19 October 2026**, local SHA-256 `9534d914bdae2c5c5f7071fea2ca98e246c701e31752cfc767322ee26d454a98`. The workbook's required attribution is **NHSBSA Copyright 2021-2026**. Preserve current source attributions and licence links in [`app/redaction/NOTICE.md`](../app/redaction/NOTICE.md) whenever updating the shipped list; keep the pull request's release, filename, hash, generation, and review record as well. See that notice for the supplementary dm+d and NHS England source details. [Original PCA workbook](https://nhsbsa-opendata.s3.eu-west-2.amazonaws.com/pca/pca_summary_tables_2025_26_v001.xlsx), [PCA reuse terms](https://opendata.nhsbsa.net/dataset/prescription-cost-analysis-pca-annual-statistics), [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/)

The separately published **NHSBSA dm+d supplementary** archive (`nhsbsa_dmdbonus_*.zip`) is optional reference material. The generator reads only the core dm+d ZIP and PCA workbook. It writes the seven reviewed spellings in the JSON `contextual` section from a fixed list in the script. Six came from the supplementary trade-family data (Augmentin, Calpol, Eliquis, Nurofen, Panadol, and Ventolin). `valproate` came from NHS England patient information. Review and cite any proposed change to these names separately. Some additional exemptions, including `oxygen`, are defined in the application's own redaction rules. [Supplementary releases](https://isd.digital.nhs.uk/trud/users/guest/filters/0/categories/6/items/25/releases), [NHS England valproate guide](https://www.england.nhs.uk/wp-content/uploads/2023/05/Patient-decision-support-tool-is-valproate-the-right-epilepsy-treatment-for-me.pdf), [redaction rules](../app/services/redaction_policy.py)

## 3. Capture the baseline before replacing the list

Save the existing list and run both benchmarks before making edits. Each command writes a JSON report in a new temporary folder. The medicine benchmark creates short synthetic sentences for each list entry. The transcript benchmark uses the same labelled artificial consultations for both runs. Its `combined` address mode enables both native address rules and uses the bundled domain suffix list for email checks.

```bash
run_dir=$(mktemp -d /tmp/openscribe-medicines.XXXXXX)
printf 'Review files are in %s\n' "$run_dir"
git rev-parse HEAD > "$run_dir/baseline-commit.txt"
asset=app/redaction/medications.json
corpus=plans/redaction-work/corpus-v10.json
cp "$asset" "$run_dir/medications-before.json"
.venv/bin/python scripts/drug_context_benchmark.py \
  --repo "$PWD" --output "$run_dir/drug-baseline.json"
.venv/bin/python -m scripts.redaction_benchmark "$corpus" \
  --address-trial combined --diagnostics --output "$run_dir/corpus-baseline.json"
```

Keep the same Python environment, application code, and benchmark options in both runs. For a list-only refresh, change only the medicine file between the two measurements. [Benchmark output and limits](testing.md#synthetic-native-redaction-benchmark)

## 4. Generate and review a candidate

The script ranks chemical substances in British National Formulary (BNF) chapters 01–15 by dispensed items. It first tries to match each substance to a single standard dm+d generic name. When needed, it follows product identifiers from the workbook's clinical terminology identifiers, called SNOMED CT codes, through dm+d to a generic name. It skips unresolved or ambiguous mappings, combines counts that resolve to the same name, and keeps the top 500. [Generator](../scripts/build_redaction_medicines.py)

```bash
.venv/bin/python scripts/build_redaction_medicines.py \
  --pca "$pca" --dmd "$dmd" --output "$run_dir/medications-candidate.json" \
  > "$run_dir/generation-summary.txt"
cat "$run_dir/generation-summary.txt"
diff -u "$run_dir/medications-before.json" "$run_dir/medications-candidate.json"
```

Always supply all three flags. The input defaults point to the original releases. The output flag creates or overwrites its target, and omitting it overwrites the shipped list in the checkout. A `diff` exit status of 1 means the files differ.

Check the script's count of distinct names, the number of resolved chemical codes, the top five entries, and the entry at rank 500. Investigate unexpected shifts against the two source releases. A changed sheet layout or a different archive structure requires reviewing the generator before using the output. Compare additions and removals as well as rank moves. Look for terms that could be given names, surnames, places, everyday words, or fragments of longer names. Check new multiword terms and punctuation, and record why any change to the reviewed alternative names is needed.

## 5. Compare the candidate with the baseline

After reviewing the generated file, copy it over the shipped list in your local checkout. Both benchmarks load the file from that location. Start new benchmark processes to pick up the change.

```bash
cp "$run_dir/medications-candidate.json" "$asset"
.venv/bin/python scripts/drug_context_benchmark.py \
  --repo "$PWD" --output "$run_dir/drug-candidate.json" \
  --compare-baseline "$run_dir/drug-baseline.json"
.venv/bin/python -m scripts.redaction_benchmark "$corpus" \
  --address-trial combined --diagnostics --output "$run_dir/corpus-candidate.json"
```

Review the results together.

- **Medicine benchmark.** Inspect the `comparison`, `frames`, `name_collisions`, `oxygen_nitrogen_controls`, and `mixed_controls` fields. The comparison measures the fraction of each shared identifier that was masked. It counts a reduction even when both runs report partial coverage. The tool reports `baseline_only_cases` and `candidate_only_cases` when the list changes. Zero regressions covers shared cases only. The four medicine sentence groups report aggregate overlap counts, so their totals can change when terms enter or leave the list.
- **Fixed transcript benchmark.** Check that the corpus, model, configuration, and code match in the two reports' `provenance` blocks. Under `baseline` in each report, compare `totals`, `failures`, and individual cases. Here `baseline` names the unmodified benchmark mode and refers to the medicine file used by that run. Use case IDs and the reported character offsets (positions in the transcript) to confirm whether each previously masked part of a required label is still masked. Equal totals can hide a newly visible name or a change within a still-partial label.
- **Changed entries.** Exercise likely collisions using fictional names. For each concerning addition or removal, write examples of a medicine mention and a person with the same name, including a nearby medicine cue where relevant. An added term may introduce a missed name. Removing one may hide a medicine. [Synthetic case labels and scoring](../plans/redaction-work/README.md#labels-and-scoring)

To check changed entries against both lists, use an extra copy of the labelled corpus.

```bash
review_corpus="$run_dir/corpus-changed-entries.json"
cp "$corpus" "$review_corpus"
```

Add and label the new synthetic examples in `corpus-changed-entries.json`, then run the commands below. They export the original Git revision to a separate folder so you can run both comparisons with the same examples and Python environment. Inspect the mask positions in the new cases.

```bash
repo=$PWD
mkdir -p "$run_dir/baseline-tree"
git archive "$(cat "$run_dir/baseline-commit.txt")" | tar -x -C "$run_dir/baseline-tree"
(
  cd "$run_dir/baseline-tree" &&
  "$repo/.venv/bin/python" -m scripts.redaction_benchmark "$review_corpus" \
    --address-trial combined --diagnostics --output "$run_dir/changed-entries-baseline.json"
)
.venv/bin/python -m scripts.redaction_benchmark "$review_corpus" \
  --address-trial combined --diagnostics --output "$run_dir/changed-entries-candidate.json"
```

Keep the existing list if a required identifier loses coverage or an unexplained loss of clinical wording remains. Investigate the individual case and rerun the checks after a correction. A result from a synthetic sentence measures only that example.

## 6. Run focused tests

Use the local test infrastructure described in the project testing guides. For a fresh checkout using the bundled defaults, start PostgreSQL and Redis with `docker compose up -d --wait postgres redis`. An existing local test setup can use its configured services. pytest checks the test database before collection, including for these focused files. [Test execution](testing.md), [test database and Redis isolation](dbtesting.md)

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app \
  .venv/bin/python -m pytest -q \
  tests/test_native_presidio_filter.py tests/test_redaction_benchmark.py
git diff --check
```

If the candidate fails review or testing, restore the list you saved before editing it.

```bash
cp "$run_dir/medications-before.json" "$asset"
```

## 7. Record and deploy the accepted update

Submit the regenerated `app/redaction/medications.json`. In the pull request, record the original and new source releases, links, filenames, hashes, licence attribution, generation summary, list changes, and results of the comparison and tests. Include the baseline Git commit and the candidate medicine file's SHA-256. Keep downloaded archives, working files, and temporary reports local. Commit a synthetic regression case or a generator change when needed to reproduce or fix a specific issue.

Deploy the reviewed Git revision using the regular release process. The image includes the JSON, and the application loads it into memory on first use in each process. Rebuild the image and replace the web and worker processes so they all load the new version. Use the release procedure for the persistent Docker runtime, or restart the local web and worker processes for a host-based setup. [Docker release procedure](docker.md#first-start), [host development setup](setup.md)

The update applies to new redaction runs. A successful saved result can still be reused for the same transcript version. Roll back a bad release by deploying the approved prior list or a revision that reverts the list change, and replace the processes again. The rollout and rollback do not rerun saved redactions. [Saved redaction results](transcript-capture.md#redaction-and-pii)

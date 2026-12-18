# Testing

This document covers test execution, non-database test boundaries, and focused verification workflows. Database lifecycle and safety are in [dbtesting.md](dbtesting.md).

The Docker runtime smoke workflow uses Node.js 24 for its browser-module syntax and smoke checks.

Consultation-split tests must cover durable accepted-intent dispatch and duplicate delivery, queued-analysis waiting, one-note consumption, exact intent-bound review-draft initialization without document creation, safe terminalization for stale/deleted/expired roots, and sanitized retries for unexpected task failures. Verification tests must cover the no-selection and mixed/freeform fail-open paths, the structured exact-patch success and all-or-none rejection paths, durable submitted-before-call and duplicate-delivery behavior, quota settlement, and transcript deletion/retention. Assertions may inspect safe lifecycle metadata and encrypted-envelope presence, but must not print clinical source, provider output, patches, or verifier reasoning.

Generation readiness tests must prove ordinary generation and current-source split analysis stay blocked while a live stream is active, finalizing, failed, or recovering, including the empty-transcript source path, and become available after completion or explicit discard. Workers may continue consuming already committed immutable source snapshots.

## Install test dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

`requirements-dev.txt` includes the runtime dependencies plus pytest and pytest-xdist. The requirements install the pinned `en_core_web_sm` model wheel; do not run a separate `spacy download` command. The persistent Docker runtime image installs runtime requirements only and is not intended to run the complete test suite.

## Run the suite

```bash
source .venv/bin/activate
export APP_ENV=test
export COOKIE_SECURE_MODE=auto
export HSTS_SOURCE=app
pytest -q
```

Explicit xdist run:

```bash
pytest -q -n 4
```

Four workers has been a useful local full-suite setting, but worker count remains host-dependent. Focused one-test or small-file runs should normally remain sequential to avoid worker startup cost.

## Shared-infrastructure lock

The sequential pytest process or xdist controller, and the standalone API authorization audit, acquire `/tmp/openscribe_pytest.lock` before creating or resetting test infrastructure. A concurrent pytest invocation or audit exits with status `2` instead of sharing/resetting the same PostgreSQL and Redis test infrastructure.

Xdist workers run under the controller lock. Each worker derives a separate PostgreSQL database from `TEST_DATABASE_URL` and receives an isolated SlowAPI key prefix. See [dbtesting.md](dbtesting.md).

The controller checks or creates the test database at startup, even for a pure/static selection. Those tests skip per-test schema and Redis reset work, but PostgreSQL must still be reachable. The lock file can remain after a run; `flock` ownership ends when the handle closes or the process exits. Do not delete the file to bypass contention.

## Test categories

The suite contains ordinary pytest tests plus markers for behavior that needs special infrastructure.

- Pure/unit/static tests should not require PostgreSQL or Redis fixtures.
- Ordinary database-backed tests use rollback isolation on a canonical per-worker schema.
- `real_db_connections` tests use independent committed connections and trusted-metadata cleanup.
- Migration tests own their schema lifecycle and force the next ordinary database test to rebuild canonical metadata.
- Optional Playwright tests skip when browser dependencies are unavailable.
- External-provider tests use fakes/mock transports unless a manual diagnostic explicitly requests a real provider.

Do not add tests that call public provider endpoints or the public internet during the normal suite.

## MDT branch verification

The [MDT branch workflow](../.github/workflows/mdt-tests.yml) runs on pushes to
`codex/mdt-mode`, relevant pull requests, and manual dispatch. It uses disposable
PostgreSQL and Redis service containers with separate application and test
databases. It installs `requirements-dev.txt` into a project virtual environment
and runs the MDT tests, adjacent transcription checks, migration tests, and API
authorization audit. The audit and pytest commands run sequentially and retain
the normal infrastructure lock and database isolation guards.

The December MDT workflow schema extends `mdt20261212u` through the linear
revisions `mdt20261217a` to `mdt20261217f`; `mdt20261217f` is the expected
Alembic head. `test_mdt_workflow_migrations_are_linear_and_f_is_the_head` checks
each parent link and the configured head without requiring a database.

The MDT suite includes contribution deletion: exact range erasure and revision
checks, request replay/conflict behavior, host/controller authorization, wider
whole-audio confirmation, durable cleanup tracking, snapshot warnings,
participant removal, and STT/LLM admission and publication fences. Adjacent
transcription and LLM execution/backup tests check that erased input cannot
trigger a new provider call and that already submitted responses follow the
preserved-draft behavior. Migration tests cover additive revision
`mdt20261212r`, which links deletion operations to pending audio cleanup jobs.
The workflow also runs the API authorization audit after pytest and migration
checks.

Speaker-attribution checks cover receipt isolation, both optimistic revisions,
source-local roster choices, mapping and override precedence, clearing and
unlabeled turns, and attribution surviving partial contribution erasure.
The mounted interface harness checks enabled controls, Unicode names and
selection offsets, exact response scope and text, and stale room or result
responses. Migration `mdt20261212s` adds the current encrypted attribution row.

The local speech activity detector and its capture teardown behavior also have
a standalone synthetic browser-module check:

```bash
node --test tests/mdt-speech-activity-smoke.mjs
```

It checks independent connections, expiry when audio frames stop, invalid or
reversing clocks, and immediate activity clearing while final audio drains.
`tests/test_mdt_speech_activity_js.py` runs the same check in the MDT suite.

Shared room activity adds `tests/mdt-activity-channel-smoke.mjs` for coalesced
publishing, quiet-frame heartbeats, lost frames, nonce replacement, response
expiry and stale browser requests. The service/API checks cover fresh room and
source authorization, mute and generation barriers, guest access, paused or
expired rooms, and unavailable cache behavior. The cache checks verify that
unknown persistence settings refuse access, outage cooldowns contain no source
state, and one bounded room read verifies configuration once.

CI starts a separate disposable, nonpersistent Redis instance on port 6380 and
provides `TEST_MDT_ACTIVITY_REDIS_URL` for actual Lua execution. Those tests use
unique synthetic keys to check nonce replacement, sequence ordering, key TTL,
fixed deadlines and missing-key rejection. They do not flush the database or
reconfigure the existing application/test Redis instance. The normal pytest
infrastructure lock and sequential migration/API-audit ordering remain in
force. Without the dedicated test URL, the real Redis activity check is
skipped; mocked cache checks and browser harnesses still run.

Capture-window checks exercise real receipt binding, exact and duplicate
completion, stale tail rejection, and independent committed sessions competing
to complete or accept another part. Lifecycle cases cover pause, stop, mute,
reconnect, host replacement, lease expiry, owned-source revocation, clock
regression and root cleanup. Legacy window-less generations remain usable
without inventing coverage history. Capacity, foreign-key scope and guarded
downgrade checks accompany migration `mdt20261212t`. The activity integration
also masks a terminal or missing tracked window while preserving valid legacy
connections. Browser completion checks keep microphone flush, acknowledged
drain and the exact completion request within the existing three-second
deadline; absence of an accepted final part cannot report clean completion.

Coverage checks use synthetic accepted spans and sealed clock evidence. They
distinguish known within-part and between-part gaps from sequence-only skips,
overlapping clock envelopes and invalid seals. Reconnect cases use independent
clock calibrations, retain empty intervening windows, and exclude intentional
mute/pause barriers. Patient overlap checks cover A → B → A, no-patient
intervals, exact snapshot cutoffs, late discovery and unrelated later capture.
Storage and API cases verify idempotent warning reconciliation, bounded
history and output, legacy unknown markers, retained revoked-source evidence,
processing/erasure separation, owner/guest authorization and root cleanup.
Migration checks cover the additive warning schema and guarded downgrade in
`mdt20261212u`. Browser checks cover warning presentation, stale responses and
refreshing a saved version when warning metadata changes, while preserving
copying and generation.

A successful workflow verifies the automated checks at its commit. It does not
replace the two-browser, real-device, Teams, transcription-latency, and patient
boundary checks in the [MDT release plan](../plans/mdt-mode.md). Those release
checks have not yet been performed and remain required before clinical use.

## On-demand synthetic performance comparison

`scripts/perf/bench.py` compares two Git refs on one host with the same synthetic
workload. Run it only on an otherwise quiet test host with Docker Engine and
Docker Compose v2.24.4 or newer, which supports the Compose `!reset`/`!override`
tags used by the isolated stack. Refs must be available in the current local Git
repository. The runner resolves each ref to a commit once, then exports that
immutable commit with
`git archive` into a temporary build context; it does not create or switch a Git
checkout. Each measurement starts a separate Compose project, uses project-scoped
named volumes, binds the web port to loopback, disables the stack's fixed host
ports for PostgreSQL, Redis, and Vault, and removes only that project's containers
and volumes after the run. It does not prune Docker resources or touch production
data, credentials, volumes, or checkouts.

Use a fresh, disposable test VPS. The isolated database is seeded with the local
demo fixture using a random password generated for each measurement; the workload
authenticates as that synthetic clinician. Never pass production credentials or
patient data. Example:

```bash
python3 scripts/perf/bench.py --baseline master --candidate codex/performance-consolidated \
  --repetitions 3 --duration-seconds 30 --concurrency 5 \
  --output /tmp/openscribe-benchmark.json
```

All four scenarios run by default; repeat `--scenario` to select a subset. The
runner alternates ref order on successive repetitions and records scenario
results separately. It prints and saves baseline/candidate medians, elapsed wall
time, workload request/latency summaries, and CPU seconds from Linux cgroup v2
counters for each Compose service container, including PostgreSQL and Redis. It
also records Redis `cmdstat_mget` call counts and rates around each measured
interval from `INFO commandstats`; an absent counter is reported as zero.
`openscribe` is one combined runtime
container: its web server and any worker processes inside it cannot be separated
by these counters. Image build/startup and synthetic fixture seeding happen before
the measured interval; the workload prepares its connections before the runner
captures starting CPU counters. This is a same-host comparison, not a capacity guarantee; host
load, Docker image/cache state, database warming, and run order can affect results.
Review those conditions before drawing conclusions. The benchmark does not contact
external providers or use real audio/transcripts. Its state-changing scenario is
limited to synthetic Quick Action propagation. Stream replay uses one synthetic
clinician account with multiple concurrent tabs, not multiple users. Login and
workspace latency cover authentication and page/SSE hydration, but the harness
does not instrument PostgreSQL query counts or per-request DB work. The Docker
context must target a local Unix socket because host cgroup paths are sampled.

## Synthetic generation capacity sweep

Run [capacity.py](../scripts/perf/capacity.py) on a quiet, disposable Linux host
with Docker Engine and Compose v2.24.4 or newer. The runner builds the current
checkout once and creates a fresh, project-scoped Compose stack for each load
level. It publishes the web port on loopback, ignores the checkout's
`.env`, seeds distinct synthetic clinicians, and uses a loopback fake LLM.
The runner removes its containers and volumes after each stage. Setup and
login occur before measurement. The test stack trusts a distinct reserved test
IP per clinician so the normal per-IP login limits can stay enabled.

```bash
python3 scripts/perf/capacity.py \
  --users 1 2 4 8 16 --actions-per-minute 2 \
  --duration-seconds 600 --drain-seconds 180 \
  --provider-delay-seconds 10 --output /tmp/openscribe-capacity.json
```

Each stage offers a fixed rate of note-generation actions through the authenticated
API, even if earlier jobs are still running. The rate is the product of the
user count and `--actions-per-minute` per user. The driver polls each active
clinician's documents, so the measured workload includes that API traffic.
The JSON report includes offered and achieved work, errors and unfinished
jobs, queue wait from job creation to first worker receipt, dispatch delay from
creation to provider submission, time to draft, and timestamped host CPU busy,
I/O wait, and steal. Queue wait and time to draft are also grouped by the UTC
minute when each job was created, using the outcomes available at the end of
the stage. Setup and idle gaps between stages appear in the CloudWatch time
range if AWS metrics are enabled. Use the recorded stage timestamps to identify
the load intervals.

The reported limit is the highest consecutive tested level that meets the
configured p95 dispatch delay, p95 time-to-draft, and failure-or-unfinished
targets. Defaults are 15 seconds, 60 seconds, and 5% respectively. Use longer
stages and inspect backlog and error codes near the first failure to distinguish
queue saturation from rate limits, provider errors, or load-driver drops. The
driver caps outstanding actions at 64 by default. Adjust `--max-in-flight`
if that cap is what limits the test. Report user count
together with the tested action rate, worker mode, provider latency, and host
size. A generation-only run does not measure ingestion, real provider capacity,
or a production traffic mix. Repeat with `--worker-mode isolated` to compare
with the default one-slot combined worker on the same host.

Set `--provider-failure-fraction 0.1` to sample fake-provider requests for a
temporary HTTP 429. The fake uses the error shape recognized by the current
OpenAI-compatible adapter so the application applies its normal retry. The
fake lets the next identical payload succeed, so overlapping identical requests
can affect the observed injection rate. Use
`--provider-failure-status 504` to inject terminal gateway timeouts and measure
their effect on the queue. This adapter does not implement Gemini's 504 retry.
The report records the actual number of injected responses.

On an EC2 test host, add `--ec2-instance-id i-...` and `--aws-region REGION`
for read-only CloudWatch collection through the AWS CLI. The host identity
needs `cloudwatch:GetMetricStatistics`. The report includes EC2 CPU utilization,
CPU credit usage and CPU credit balance. Credit metrics are published at
five-minute intervals on burstable instances. Short runs may have no credit
datapoints. To fetch late datapoints into the same report, run
`python3 scripts/perf/capacity.py --refresh-cloudwatch /tmp/openscribe-capacity.json`.
See [EC2 CloudWatch metric definitions](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/viewing_metrics_with_cloudwatch.html).

## Focused commands

When `redis-server` is installed, the Celery/Kombu Redis transport check starts an isolated local Redis process on a temporary port and verifies queue publish/consume, result-backend persistence, and reconnection. It uses synthetic task metadata and does not use the shared application Redis database. Pytest skips this integration check when `redis-server` is unavailable; the compatibility-guard check still runs:

```bash
pytest -q tests/test_docker_runtime.py -k 'celery_redis_transport'
```

Authentication, cookies, CSRF, and headers:

```bash
pytest -q tests/test_auth_service.py tests/test_auth_email.py tests/test_oidc.py tests/test_cookie_csrf_security.py
```

DSPT legal-content and lifecycle controls:

```bash
.venv/bin/pytest -q tests/test_legal_content.py tests/test_dspt_retention.py
.venv/bin/pytest -q tests/test_migrations.py -k "operator_legal_content or dspt_retention or alembic_upgrade_head_creates_expected_schema"
```

These checks cover restricted Markdown parsing into safe legal blocks, including bold, italics and bounded tables. They also cover harmless formatting removal and warnings, preview and rendering, full-session system-administrator writes, publication and versioning, legal retention and holds, the 24-hour failed-source deadline and durable Vault cleanup, six-calendar-month audit expiry, bounded audit holds, browser state, schedules and additive migrations. They use synthetic content only.

Scribe Terms acceptance:

```bash
.venv/bin/pytest -q tests/test_scribe_terms_persistence.py tests/test_scribe_terms_access.py tests/test_scribe_terms_admin.py tests/test_scribe_terms_browser.py
```

Use synthetic Terms and accounts to check session versioning, server-side Scribe access, administrator evidence, and account deletion. Run the API authorization audit after pytest.

API authorization manifest:

```bash
./.venv/bin/python scripts/audit_api_auth.py
```

The audit compares the manifest with the live `/api/v1` route inventory. It probes session and role boundaries, including a full session with unaccepted Terms on Scribe routes. It exits `1` on a behavior mismatch and `2` when a route has no audit entry.

CSP and XSS coverage:

```bash
pytest -q tests/test_xss_coverage.py tests/test_cookie_csrf_security.py
rg '\bstyle\s*=' app/templates
rg 'cdn\.jsdelivr\.net|cdn\.tailwindcss\.com|unpkg\.com|fonts\.googleapis\.com|fonts\.gstatic\.com' app/templates app/static/js
```

Workspace/browser route coverage:

```bash
pytest -q tests/test_workspace_navigation.py tests/test_workspace_frontend_contract.py tests/test_workspace_scribe_layout_contract.py tests/test_settings_quick_actions.py
```

Dictation modal actions use a synthetic browser harness to verify that Save and Save & Generate wait for final recorder events and one preview result before acting, while stale modal contexts and explicit retry behavior remain fenced:

```bash
pytest -q tests/test_dictation_modal_actions.py
```

Live dictation reuses the consultation microphone/VAD and streaming primitives.
Its focused checks cover grey provisional versus black provider-final words,
ordered checkpoint insertion without overwriting edits, explicit failure resolution,
Save/Generate finalization, and cancellation during startup. Backend coverage
checks owner/session/origin/CSRF boundaries, dictation-specific provider selection,
quota settlement, transient preview content, and separation from consultation text.
Run these files sequentially with other database-backed checks:

```bash
pytest -q tests/test_dictation_stream_capability.py tests/test_dictation_stream_migration.py tests/test_transcript_streaming.py tests/test_deepgram_live_route.py tests/test_stream_generation_barrier.py
```

The migration suite also checks upgrade to head. The stream-purpose downgrade
refuses to discard the source distinction while dictation stream sessions exist.
These checks use synthetic audio/provider responses and do not establish live
provider connectivity.

Consultation deletion confirmation and Scribe sidebar resizing have synthetic
Node-backed behavioral tests:

```bash
pytest -q tests/test_transcribe_delete_actions_js.py tests/test_transcribe_sidebar_resize_js.py
```

They cover single/bulk confirmation cancellation and submission, empty-root
deletion, and pointer/keyboard/click width bounds, collapse and persistence.
The opt-in browser check below also verifies the controls in the rendered
workspace, rather than relying on legacy template or source-string assertions:

```bash
pytest -q --accessibility-audit tests/accessibility/test_help.py::test_scribe_sidebar_resize_controls
```

Transcript ingestion/generation lifecycle:

```bash
pytest -q tests/test_api.py tests/test_transcript_streaming.py tests/test_retention.py tests/test_task_outbox.py tests/test_quota_lifecycle.py
```

Telehealth capture and input exclusion:

```bash
pytest -q tests/test_telehealth_*.py tests/test_mic_visualizer.py tests/test_stt_diarization.py tests/test_consultation_split_writer_locks.py tests/test_batch_capture_startup.py
```

These checks use synthetic audio, provider responses, and Node DOM/media harnesses.
They cover tab preparation without recording, cancellation and source cleanup,
three-second speech confirmation, shared microphone meters, exclusive input
controls, timestamp tolerance, and overlapping speaker turns. Database checks
cover unresolved-capture admission barriers, idempotent uploads, and concurrent
capture/upload locking. Partial-salvage checks also cover explicit acceptance,
scoped readiness, retained-source retry and expiry, automatic once-only recovery,
protected pre-redaction notices, empty-source generation guards, edited/deleted
turn preservation, unchanged note snapshots, and deferred insertion during other
recording. They do not establish browser or live-provider behavior;
use [the telehealth walkthrough](telehealth-crash-walkthrough.md) for manual checks.
The experimental system-audio option additionally requires manual Chrome/Edge
validation on each supported Windows/macOS version with a desktop Electron call,
headphones and speakers, unrelated notifications, microphone monitoring, audio
permissions, missing/muted tracks, window selection, and crash recovery. Browser
sharing options are hints; seeing the chosen window does not prove audio isolation.
Full-screen sharing remains excluded.

Provider configuration:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_provider_inspection.py tests/test_provider_response_bounds.py tests/test_llm_model_discovery.py
```

The admin provider UI assertions that cover setup, safe errors, existing presets,
and the saved-settings flow are:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_admin_ui.py -k 'provider_wizards_render_safe_contextual_errors or provider_redesign_has_explicit_safe_actions or pending_provider_drafts or active_admin_gemini_wizard'
```

The server-rendered provider settings route and duplicate-label recovery are
covered separately from inspection, which uses the real provider services only
with synthetic fixtures:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_admin_provider_details.py
```

Gemini Priority PayGo capacity escalation requires focused adapter, retry,
snapshot, telemetry and admin Usage checks. Use synthetic provider responses;
do not send live generation requests to verify retry behaviour:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_gemini_enterprise_llm.py tests/test_gemini_priority_policy.py tests/test_llm_execution.py tests/test_llm_runtime.py tests/test_llm_backup_policy.py
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_admin_ui.py -k 'priority or operational'
```

Cover the disabled default, saved opt-in and queued snapshot compatibility,
exact shared/Priority headers, one escalation after temporary-capacity 429,
hard-quota exclusion, deadline and active-attempt guards, and existing backup
eligibility. Gemini's explicit upstream HTTP 504 gets at most one same-tier
retry under the same attempt and deadline; local timeouts with no upstream
status, exhausted budgets, and non-Gemini calls do not retry. Cover a 504 on
Priority, one global 504 retry across Standard/Priority, and per-request
transport telemetry. Requested and served tier observations must stay
allowlisted and must distinguish a failed Priority request from recovery by
another provider.
Run the additive transport-constraint migration checks and the API authorization
audit sequentially with these tests, following [dbtesting.md](dbtesting.md).
The rendered settings and tier table use the isolated browser fixture:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q --accessibility-audit tests/accessibility/test_admin_provider_edit.py::test_gemini_priority_fallback_setting_renders_and_roundtrips_in_provider_details
```

The admin provider feedback regression opens the rendered STT and LLM dialogs
in Playwright and uses synthetic provider responses. It checks visible errors,
upstream status/code guidance, safe handling of a malicious provider-message
sentinel, busy-state controls, duplicate-request guards, and retry with entered
settings preserved; it makes no provider connection. The companion edit-flow
regression checks saved-provider settings, metadata-only saves, LLM team model
policy, STT per-purpose selections, and narrow-screen access. It also verifies
that Test connection submits a pasted key only in its request body, does not
finalize the live configuration, and leaves the tested draft for Save to reuse.
Editing connection inputs sends no request; the next explicit test discards the
old draft and retests the updated endpoint/key. Optional saved bearer keys stay
hidden, require a replacement or explicit removal, and cannot silently become
no-auth requests. Cancel cleanup, retry after errors, and stale-refresh recovery
use synthetic fixtures and never contact a provider:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q --accessibility-audit tests/accessibility/test_admin_provider_feedback.py tests/accessibility/test_admin_provider_edit.py
```

Deepgram live-stream browser protocol (synthetic PCM, no database or provider connection):

```bash
pytest -q tests/test_deepgram_live_stream_frontend.py
```

This Node-backed test covers the binary PCM header, pause/resume pre-roll offsets, one-way source ordering, the unchanged five-second pre-roll ring, the separate ten-second outbound backlog bound, and exact bounded recovery selection that excludes unsent/ring audio.

Deepgram streaming lifecycle, accounting, recovery and generation barriers (synthetic provider events only):

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_deepgram_diagnostics.py tests/test_deepgram_streaming.py tests/test_deepgram_live_route.py tests/test_transcript_streaming.py tests/test_deepgram_live_stream_frontend.py tests/test_deepgram_recovery_wav.py tests/test_stream_generation_barrier.py
```

These checks cover content-free diagnostics, safe local rotation and failure handling, continuous provider-clock mapping, same-socket checkpoints, KeepAlive, bounded Finalize/CloseStream fallback, no audio replay, existing quota settlement, exact recovery, owner authorization and generation barriers. They use synthetic provider events only. Keep this run sequential with the API authorization audit because both use the shared test database and Redis.

Generation logging and token reservations:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_generation_usage_logging.py tests/test_generation_task_diagnostics.py tests/test_transcript_ingestion_diagnostics.py tests/test_template_suggestions.py tests/test_consultation_split_generation.py tests/test_consultation_split_verification.py tests/test_consultation_split_generation_runtime.py
```

These tests cover content-free operational messages and task tracebacks, generation wait/retry compatibility, ingestion settlement, adapter-specific output-cap reservations, suggestion input expansion and duplicate-worker guards, and optional verification quota fallback. Structured checker call-site logging also has focused coverage in `tests/test_api.py`; select the structured hallucination-check success, invalid-response retry and quota-skip tests when changing those branches. Use synthetic provider payloads and inspect both default messages and structured log fields.

Security-remediation focus:

```bash
pytest -q tests/test_api.py tests/test_admin_ui.py tests/test_docker_runtime.py tests/test_security_audit.py tests/test_ssrf_canary.py tests/test_provider_response_bounds.py
python -m pip install pip-audit
python -m pip_audit -r requirements.txt
```

The audit reports that the pinned `en-core-web-sm` wheel from GitHub cannot be audited as a package index dependency. This warning is expected for that direct wheel URL; keep the audit enabled and review any vulnerability findings normally.

The Docker smoke workflow runs the runtime dependency audit. It does not prove that deployed image references are digest-locked or that all dependency artifacts use full hashes.

Use the actual file names present on the branch when a focused area has been split or renamed; `pytest --collect-only -q` is the authoritative collection view.

## Diarised transcripts and inline editing

Run the structured source, provider, generation/redaction, shared autosave, and browser checks with synthetic data:

```bash
pytest -q tests/test_structured_transcripts.py tests/test_structured_transcript_security.py tests/test_stt_diarization.py tests/test_diarisation_content_preservation.py tests/test_diarisation_pii_detector.py tests/test_diarised_generation.py tests/test_diarised_template_suggestions.py tests/test_diarised_editor_frontend_js.py tests/test_diarised_transcript_browser.py
pytest -q tests/test_migrations.py -k 'structured_transcript_migration or alembic_upgrade_head_creates_expected_schema'
```

The browser checks use a local static server, installed Playwright Chromium, and mocked requests; they do not send audio or content to external providers. They cover per-turn edit isolation, masking, late polls, stale revisions, pending-save edits, and adding text after deleting the final turn. Native PII checks exercise the installed Presidio/spaCy detector with synthetic speaker markers and names; they do not establish the behavior of an externally configured detector.

Also run the affected Deepgram stream, ingestion/snapshot, Working-note autosave, dictation, PII override, and consultation-split suites. Apply the route authorization audit after pytest, never concurrently. New source text and speaker metadata must remain owner-encrypted, generated requests must use immutable redacted source, and recording-start settings must survive rollover and retry without a client permission flag.

## Browser session and CSRF regressions

`tests/test_csrf_browser.py` is an optional Playwright-backed regression. It starts FastAPI on localhost, logs in through the real browser form, follows the compatibility `/transcribe` redirect into the canonical `/workspace` Scribe shell, creates a consultation, and verifies that the browser sends the current session-bound `X-CSRF-Token` to the transcript-start API without rotating it during ordinary same-session navigation.

For plain-text editing, run `tests/test_transcript_draft_save.py`, `tests/test_flat_transcript_preview.py`, `tests/test_transcript_draft_frontend_js.py`, and `tests/test_csrf_browser.py::test_browser_pastes_first_transcript_and_saves_edits_on_blur`. These cover owner and retention checks, atomic creation, retry and conflict protection, delayed PII preview, masking, redacted copy, and persistence after reload.

The suite also expires a session in PostgreSQL and verifies that returning to the tab or starting a consultation sends the user to sign-in. Authorization and provider errors during a valid session leave the user on the workspace.

Run it with:

```bash
source .venv/bin/activate
pip install playwright
python -m playwright install chromium
export APP_ENV=test
export COOKIE_SECURE_MODE=auto
export HSTS_SOURCE=app
pytest -q tests/test_csrf_browser.py
```

Missing Playwright/browser binaries cause this optional test to skip rather than fail the normal suite.

## Opt-in local accessibility audit

`tests/accessibility/` provides a first automated WCAG harness. It uses the
pinned local `axe-core` bundle and Playwright. It never loads axe from a CDN.
It starts a disposable localhost app server with the pytest database fixture
and a new synthetic user. It does not use a running local service or a seeded
development account.

Install the test-only axe bundle once:

```bash
cd tests/accessibility
npm ci --ignore-scripts
cd ../..
```

The audit uses the normal browser sign-in form for its synthetic user. The
fixture does not enable MFA, so this audit does not assess MFA. It creates a
synthetic owner, synthetic encrypted transcript/draft data for editor states,
and an empty transcript root for the dictation-dialog path. It never records
audio or submits provider work. `real_db_connections` tests use the isolated
pytest database; application tables are truncated after each such test. The
harness does not use a running local service or seeded account or save browser
authentication state. Service workers are disabled. Admin regression tests can
optionally save synthetic screenshots when
`OPENSCRIBE_ACCESSIBILITY_SCREENSHOT_DIR` is set; they contain no live user data.
The browser permits only the exact ephemeral server origin, checks redirect
destinations before each request, and receives a marked synthetic empty
workspace event stream response. This stub does not exercise live workspace stream updates.

```bash
source .venv/bin/activate
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app \
  pytest -q --accessibility-audit tests/accessibility
```

The opt-in suite scans anonymous login, authenticated workspace, Help, empty Scribe,
synthetic editor/copy-review, edited draft, masked and revealed PII, dialog and
notification, rejected-login error, and responsive keyboard states. It also
checks keyboard login and tab activation, editor line add/remove, the existing
copy review gate, dialog focus entry/cancellation/return, select naming, text
contrast for selected elements, and no horizontal overflow at a 320 CSS pixel
viewport. The authenticated Help check adds axe scans for desktop, 320 CSS
pixel, and open mobile-drawer states; keyboard skip-to-main and focused topic
navigation; drawer focus containment and return; selected navigation target
sizes; sidebar resizing; 320/375/740 CSS-pixel reflow; text-spacing overrides;
and forced-colors focus visibility. These are focused automated checks, not complete keyboard or zoom
coverage. They do not test 200% zoom, all focus-obscuration cases, screen-reader
workflows, native microphone permission UI, all error recovery, or exported
document accessibility; use the criterion-level checklist at
[accessibility/wcag-2.2-manual-checklist-2026-10-15.md](accessibility/wcag-2.2-manual-checklist-2026-10-15.md).
The [human testing guide](accessibility/human-testing-guide.md) provides
isolated setup requirements and step-by-step procedures for screen readers,
contrast, keyboard/focus, actual browser zoom/reflow, text spacing, microphone
permission UI, authentication, and exported-document scope. Use its evidence
template and preserve results in the authorized restricted assessment location.
The [16 October evidence summary](accessibility/evidence-summary-2026-10-16.md)
records the next contrast investigation and expanded browser states separately
from the preserved 15 October records. The [18 October Help verification](accessibility/help-verification-2026-10-18.md)
records the authenticated Help-page results and remaining human checks.

`OPENSCRIBE_ACCESSIBILITY_REPORT_DIR` defaults to the ignored
`test-results/accessibility/` directory. Selecting the audit fails clearly if
Playwright, Chromium, the local axe bundle, or the isolated server are
unavailable. The audit is serialized and rejects `pytest -n`. Without
`--accessibility-audit`, browser audit tests are intentionally skipped and do
not affect the normal suite. Each test writes a separately named report; the
audit does not overwrite a report from another test state.

Reports contain bounded, redacted rule diagnostics, state coverage, keyboard
spot-check outcomes, and local axe rule counts for the requested WCAG tags.
Skipped or unexecuted states remain visible in the report. Axe `incomplete`
checks are marked for manual review. Reports do not contain DOM HTML,
screenshots, authentication state, or clinical content. The result is an
automated test record, not a WCAG conformance certification. Review sanitized
reports before preserving or transferring them; dated historical reports are
not overwritten.

### Admin accessibility regressions

Run the admin browser checks separately with the same isolated infrastructure:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app \
  .venv/bin/pytest -q --accessibility-audit tests/accessibility/test_admin.py

APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app \
  .venv/bin/pytest -q tests/test_admin_ui.py -k 'future_team_retention_default or finite_quota_defaults_for_future_members_only'
```

These checks use synthetic system-administrator, member and provider metadata.
They verify the All teams Usage landing and legacy redirects, the compact
team picker (including suspended-team ordering/search), validated per-tab
return context across global pages, All teams clearing, independent tabs,
team-creation modal success and validation drafts, unsaved-form Stay/Discard,
POST logout and mobile keyboard behavior. Navigation storage is checked to
contain only the allowlisted team ID, section/view and range. They also verify
requested global/team route context, the dedicated `/admin/usage`
scope and its legacy redirects, local axe results, quota form errors, 320
CSS-pixel reflow and text-spacing overrides, responsive navigation,
provider-dialog names/labels/focus containment and return, disclosure states,
keyboard-operable reporting-range links with Escape/outside-click dismissal,
full usage tables, and keyboard chart controls. Populated global Teams, System Administrators, Defaults and De-ID
pages plus assigned/available team De-ID providers are also checked at 320,
390, 768, 1024 and 1440 CSS pixels for labels, input fit, panel sizing and
horizontal overflow. Creation disclosures start closed, open by keyboard, and
the Quick Action editor opens for an edit URL. The suite checks the 390px
content-to-footer gap and records a synthetic screenshot-height comparison for
the compact Defaults page versus the earlier always-open form capture. Empty
Global Defaults and empty team De-ID lists are checked separately; the
write-only token stays blank in the browser fixture.
The quota editor browser regression also checks a synthetic assigned Gemini
model, responsive 320–1440 CSS-pixel layout, a 10,000-token warning, and
finite/Unlimited transitions as the limit crosses the 30,000-token output cap.
The populated Usage regression checks global and selected-team scopes at
320–1440 CSS pixels, the five-column summary table (including provider-reported
total tokens, grouped counts, and zero audio), the Overview/Response times/
Operations destinations plus team-only Users/Quotas, sidebar scope/range
preservation and context clearing, keyboard chart controls, and that the Users
table contains only members of the selected team. Response times contains Time
to draft and generation provider latency; Operations contains 15-minute health
and bounded failure tables; Overview contains summary trends and consumption
breakdowns. The range disclosure contains no team selector; select a team through the sidebar.
Usage range changes use a native disclosure with ordinary GET links for 30d,
90d, 1y and all; opening it is keyboard operable, Escape closes it and returns
focus to its summary, outside click closes it, and each destination marks the
current range. Quotas omits the reporting-range control while its local and
sidebar navigation retain the last report range. The Operations search form
keeps its own reference/date filters. Legacy failure lookup links that use
`view=team` or omit `view` open Operations and retain those filters.
The same audit also checks the multi-row table sorter with synthetic DOM and
rendered Usage/Quota records: raw numeric/date ordering, stable ties, missing
values last in both directions, resource-grouped allowance amounts, independent
table state, keyboard activation, `aria-sort`, row-action attachment, and the
server-rendered order when the sorter script is unavailable.
The standalone route omits selected-team workspace chrome;
unscoped or malformed Users/Quotas requests resolve to global Overview, while
an invalid member in a valid Quotas scope yields no quota detail. It checks that
Quota rendering skips Usage telemetry, and that old Usage, Quotas, and member
detail URLs redirect to the canonical route. Quota mutation regressions retain
the same POST fields, CSRF handling, 303 success location, and 422 draft values
in the standalone Quotas view. Global Usage must not render a user table.
Usage screenshots use synthetic telemetry and are written to the optional
screenshot directory. The focused admin UI tests also cover retention and
finite quota default form placement and persistence for future members. Optional admin
screenshots are written only to the directory named by the screenshot
environment variable. These checks do not submit provider work or inspect real
user content.

The audit browser manually follows only prevalidated redirects to the exact
ephemeral server origin. Its browser-context request client preserves session
cookies and CSRF headers between hops. The redirect helper and network guard
have local synthetic regressions:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app \
  .venv/bin/pytest -q --accessibility-audit \
  tests/accessibility/test_network_guard.py tests/accessibility/test_harness.py
```

The chart-control logic also has a synthetic Node-backed regression in
`tests/test_admin_usage_charts_js.py`. The general pytest infrastructure lock
still applies to that command even though its test body does not use the
database. Admin browser checks supplement human screen-reader and actual zoom
testing; they do not establish complete WCAG conformance.

## Consultation-split intent progression

The server-owned Create continuation cases are in `tests/test_consultation_split_intent_progress.py`. Run this focused database-backed file sequentially:

```bash
pytest -q tests/test_consultation_split_intent_progress.py
```

## Living consultation problem plans

The living-plan regressions cover encrypted persistence and owner boundaries,
revision conflicts and idempotency, ignored exclusions, suggestion replacement,
and immutable grouped generation batches. JavaScript controller tests cover
editing, autosave, grouping, Primary selection, quiet success states, and replay
after an unreadable committed save response while retaining later local edits.

Run the focused files sequentially with other database-backed checks:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_consultation_problem_plans.py tests/test_split_review_js.py tests/test_consultation_split_api.py tests/test_consultation_split_generation_runtime.py
```

Run the migration checks separately. They exercise plan revision constraints,
model foreign-key names, repair migration rollback, and the living-plan
downgrade guard against the isolated PostgreSQL database:

```bash
APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_migrations.py -k 'problem_plan or alembic_upgrade_head_creates_expected_schema'
```

## Consultation-split browser regression

`tests/test_consultation_split_browser.py` uses the same disposable local
Uvicorn and Chromium setup. It drives the rendered **Create**, live review, autosave, grouped generation,
automatic recovery, partial **Keep available notes**, and transcript-switch
paths. It also checks passive **Review problems** opening and explicit
**Auto suggest** with automatic splitting off, including single-problem
review without document generation. The living-plan browser case also exercises manual grouping, native drag cancellation and note creation, stable tile identity after Primary promotion, and scrolling at narrow widths. The harness uses synthetic transcript text and a fake provider response
derived from the confirmed template mode and section keys; it does not use a
live provider or log note content.

Run it with the Playwright setup above:

```bash
pytest -q tests/test_consultation_split_browser.py
```

## Manual file-ingestion smoke test

With a local app, worker, Beat, STT configuration, and test user available:

```bash
OPENSCRIBE_EMAIL='user@example.com' \
OPENSCRIBE_PASSWORD='password-1' \
./scripts/test_file_ingestion.sh tests/example_audio.wav
```

Before running it, add a synthetic, non-patient WAV file at `tests/example_audio.wav`; that local file is ignored by Git. The script stops before login or upload when the file is missing. It uses the real auth flow, prompts for TOTP only when required, starts a whole-file transcript, uploads the sample through the JSON API, and prints bounded response metadata. Do not use a real patient recording as a smoke-test fixture.

## Persistent Docker smoke workflow

`.github/workflows/docker-smoke.yml` uses the Dockerfile's Python 3.12 version for host-side syntax checks and the dependency audit, then validates Compose, builds the image, starts the `runtime` profile, waits for the `/health` healthcheck, and prints concise container diagnostics on failure. It does not prove provider connectivity or production readiness.

Run the host-side Telehealth Stop UI check with `.venv/bin/python scripts/smoke_telehealth_stop_ui.py`. This check uses Node and the same synthetic fixtures as pytest. It matches JavaScript imports by module path and ignores cache-busting versions.

Local equivalent:

```bash
cp -n .env.example .env
docker compose --profile runtime config
docker compose --profile runtime up -d --build
docker compose --profile runtime ps
curl --fail http://127.0.0.1:8080/health
docker compose --profile runtime down
```

Use `down --volumes` only for a deliberately disposable instance.

## What must be tested for behavior changes

### Authentication and authorization

- anonymous, onboarding, pending-MFA, normal-user, leader, and system-admin boundaries;
- own-team versus cross-team manager access;
- owner-only transcript/generated-content access and non-disclosing cross-owner failures;
- session/trusted-device revocation after lifecycle/security changes;
- CSRF and same-origin enforcement for browser-cookie authority.

### Data lifecycle

- retention snapshotting and expired-root denial before cleanup;
- hard-delete cascades and preserved metadata references where designed;
- durable task outbox publication/idempotency;
- provider-attempt reservation/submission/settlement;
- temporary audio and retired provider-secret cleanup;
- rollback compensation when external Vault writes precede database failure.

### Confidentiality

- ciphertext at rest for designated fields;
- owner-bound envelope/AAD behavior;
- no plaintext secrets/content in logs, audit details, task payloads, or provider-error persistence;
- Vault/key failure fails closed;
- API responses expose plaintext only through authorized owner paths and use `no-store`.

### Provider behavior

For team LLM failover and ordinary note JSON regeneration, run the `tests/test_llm_backup*.py` checks and the affected generation, suggestion and consultation-split suites. They cover admin selection, immutable encrypted snapshots, per-attempt quota settlement, source-specific failover and migration guards. Ordinary Template note JSON failures classified as `llm_generation_invalid_json` get one same-primary attempt using the unchanged frozen redacted request and strict note schema, then may use the configured backup if that retry fails. Provider errors, timeouts, backup output, and split/checker/suggestion/plaintext workflows do not receive this primary retry. Ordinary Template backup invalid JSON gets one separately claimed same-model repair, using the malformed redacted output and expected schema; verify strict validation, bounded dispatch, retention and duplicate-delivery fences, independent quota and content-free telemetry. Keep these commands sequential with other database-backed tests and the API audit.

For LLM timeout accounting, run `tests/test_user_quotas.py`, `tests/test_quota_lifecycle.py`, `tests/test_llm_execution.py`, and `tests/test_llm_timeout_migration.py`, followed by the affected workflow tests. Cover zero daily/monthly/lifetime token charges, retained failure telemetry, independent successful backup usage, validated draft preservation, late-response and duplicate-delivery guards, unchanged audio settlement, and historical backfill limited to definitive timeout evidence. Successful responses without usage and other unknown failures retain conservative accounting.

- unsupported worker contexts fail before the provider-attempt submitted transition, and reserved quota is cancelled without provider dispatch;
- native worker-thread, greenlet/eventlet/gevent, and occupied timer contexts fail closed with content-free diagnostics;
- ready/pending setup states;
- credential replacement/removal and cleanup;
- discovered/manual model validation;
- provider-specific request/response mapping;
- SSRF/transport/redirect/size guards;
- sanitized errors and quota outcomes.

### Browser surfaces

- canonical workspace redirects and role-gated navigation;
- no transcript-history queries/decryption on non-Scribe pages;
- responsive navigation and recording navigation lock;
- local-only CSP-compatible assets;
- accessible server-rendered forms and fallback behavior.

## Documentation checks

When code changes user-facing routes, environment settings, lifecycle schedules, provider behavior, or security boundaries:

1. update the closest operational document;
2. update the relevant README section;
3. update the API auth audit manifest for new routes;
4. avoid rewriting dated compliance evidence—add a new assessment result instead;
5. use repository-relative links.


Owner generation trace changes require synthetic-data checks in `tests/test_generation_trace.py`, `tests/test_generation_trace_adapters.py`, `tests/test_generation_trace_outcomes.py`, `tests/test_generation_trace_migration.py`, and `tests/test_generation_trace_ui_browser.py`, plus the affected provider execution and workflow suites and the API authorization audit. Run the audit after pytest because they share isolated infrastructure.

# Database Testing

This is the database-specific test reference: how tests select/reset databases, how ordinary and real-connection tests are isolated, and which persistence boundaries must remain covered. General test execution is in [testing.md](testing.md).

## Database split

Tests use `TEST_DATABASE_URL`, never `DATABASE_URL`.

Default local names:

- application/manual UI: `ambient_scribe`;
- sequential tests: `ambient_scribe_test`;
- xdist worker `gw0`: `ambient_scribe_test_gw0`;
- xdist worker `gw1`: `ambient_scribe_test_gw1`, and so on.

The worker suffix is derived from `PYTEST_XDIST_WORKER`; only unset/`master` or `gw<digits>` values are accepted. The derived PostgreSQL identifier must fit PostgreSQL's 63-byte limit.

Enforcement lives in:

- [tests/db_utils.py](../tests/db_utils.py)
- [tests/conftest.py](../tests/conftest.py)
- [tests/test_migrations.py](../tests/test_migrations.py)

## Safety guard

Before any destructive test setup, the helper resolves both application and test URLs. If the selected test URL matches `DATABASE_URL`, pytest fails immediately.

Unsafe database and Redis configuration errors state which safety check failed and refuse to continue. They omit configured URLs, credentials, hosts, and other connection details; inspect the environment locally when diagnosing a mismatch.

The test helper may create missing test databases and reset their `public` schemas. It must never drop or recreate the application database.

A global `/tmp/openscribe_pytest.lock` prevents a sequential run, an xdist controller, or the standalone API authorization audit from sharing/resetting the same local PostgreSQL or Redis infrastructure concurrently. The audit acquires it before ensuring the test database exists and holds it through final Redis cleanup. Xdist workers inherit the controller's protected run.

## Ordinary database tests

The first ordinary test in a worker whose fixture closure requires `db_session`:

1. resets that worker database's `public` schema;
2. creates canonical tables from `Base.metadata`;
3. opens the test connection and root transaction.

Later ordinary database tests reuse the canonical schema. `db_session` uses SQLAlchemy `join_transaction_mode="create_savepoint"`, so application `commit()`/`rollback()` calls can execute while fixture teardown rolls back the root transaction.

The `client` and `raw_client` fixtures bind request-created sessions to the same connection/savepoint model. This keeps route-side commits isolated without per-test schema recreation.

Pure/static tests that do not resolve database fixtures skip schema and Redis reset work. The pytest controller still checks or creates the test database during startup, so even these tests need a reachable test PostgreSQL service.

## Real connection tests

Tests that need independent committed sessions, threads, database locks, live servers, or cross-session visibility use the `real_db_connections` marker.

These tests:

- use engine-bound sessions rather than the root rollback fixture;
- truncate trusted `Base.metadata` application tables with `RESTART IDENTITY CASCADE` before and after the test;
- exclude `alembic_version` because it is not application metadata;
- must be used sparingly and intentionally.

Do not use hand-written untrusted table names for cleanup.

## Migration tests

Migration tests own the `public` schema lifecycle and do not use the ordinary pre-test schema path. They exercise Alembic upgrades/downgrades and database constraints against actual migration state.

PostgreSQL enum additions are append-only; the accessibility legal-document label remains after downgrade and re-upgrade.

The canonical migration path is `02b3c4d5e6f7` → `03c4d5e6f7a8` → `04d5e6f7a8b9` → `05e6f7a8b9c0`. The standalone Terms branch used `04d5e6f7a8b9` directly after `02b3c4d5e6f7`. When `track_first_content_at` is missing, `05e6f7a8b9c0` adds the first-content schema from `03` and preserves Terms acceptance rows. Existing consultations keep their creation date in the sidebar, and new consultations track their first save. Downgrading to canonical `04` keeps the schema owned by `03`.

After `05e6f7a8b9c0`, the deployed lineage adds presence flags (`06f7a8b9c0d1`), owner-keyed version digests (`7ca9e231d4b0`), and source revision and draft operation metadata (`82bad342a6e1`). The transfer branch starts at the same base and adds clinician transfer schema (`17a8b9c0d1e2`). Merge revision `dc6a41fe32b7` joins both branches. Its successor `z8a9b0c1d2e3` adds first-use activation eligibility and session enrollment proof, without granting either to existing rows. `test_deployed_draft_revision_upgrades_with_only_transfer_schema` checks this upgrade on a disposable schema, including preservation of draft/version metadata and existing constraints.

Former local-only histories are not covered by this path. Follow the [pre-upgrade lineage check](docker.md#pre-upgrade-migration-lineage-check) before using an existing database.

`test_standalone_terms_revision_repairs_first_content_schema_without_losing_evidence` models the standalone `04` stamp and acceptance table, upgrades to head, and verifies that acceptance evidence survives, legacy/new transcript defaults remain correct, and the index and tracking constraint exist. Keep this migration forward-only; do not rewrite the deployed `03` or `04` revisions.

After a migration test, teardown invalidates the worker's canonical-schema readiness flag even if the test fails. The next ordinary database-backed test rebuilds canonical metadata before opening its rollback-isolated connection.

Test engines use `NullPool` so connections do not retain stale cached plans across schema drops.

The focused transport migration check in [test_llm_execution.py](../tests/test_llm_execution.py) runs the additive revision's upgrade and downgrade against PostgreSQL temporary tables that shadow only that fixture connection's table names. It checks the default empty event array and removal of the added column without altering the public schema. A separate test keeps the frozen migration constraint equal to canonical metadata. PostgreSQL persistence tests reject extra event keys, invalid code/status types and fractional durations; the constraint permits at most four allowlisted observations.

The Priority PayGo transport-constraint extension must preserve legacy events
while allowing only optional, controlled requested/served tier values. Exercise
upgrade and downgrade against PostgreSQL, including rejection of arbitrary
keys and invalid tier values. A downgrade must preserve the original constraint
and remove tier metadata without discarding the underlying request observations.
Priority escalation stays inside the existing provider attempt and reservation;
only the established backup path creates its separate linked quota attempt.

## Redis isolation

Sequential database-backed tests clear the configured test limiter store before and after each test.

Xdist workers share the configured Redis database but use distinct SlowAPI `key_prefix` values. Cleanup scans/deletes only that worker's `LIMITS:LIMITER/<prefix>/*` keys in bounded batches; one worker must not flush another worker's keys or the application's Redis databases.

## Schema and normalization boundaries

Database/service tests should prove the following where applicable.

### Teams

- original display name is retained;
- canonical `name_key` uses normalization, trim, whitespace collapse, and case folding;
- normalized duplicates fail with conflict;
- punctuation that is not normalized away remains significant.

### Users

- emails are normalized before persistence;
- uniqueness is case-insensitive;
- new passwords are Argon2id hashes, never plaintext;
- manager-created users start in password-change onboarding;
- normal users receive per-user content-key metadata as required by current crypto services.

### Sessions and MFA

- opaque session/trusted-device/email tokens are hash-only in the database;
- auth levels and lifecycle states are explicit;
- suspension/disable/recovery/password changes revoke required authority;
- encrypted TOTP envelopes are owner/method-bound;
- recovery codes remain hash-only.

### Manager lifecycle

- leaders are limited to non-system-admin users in their own team;
- suspension blocks login without deleting content;
- reactivation applies the implemented password/MFA reset semantics;
- manager deletion is hard delete;
- preserved account-request rows clear nullable links to a deleted user.

## Provider configuration boundaries

STT, LLM, de-identification, clinical NLP, and hallucination-check tests should cover:

- team-scoped uniqueness and selection constraints;
- ready/pending setup status and active/selectable filters;
- leader selection versus system-admin credential authority;
- no raw secret or unrestricted Vault reference in API responses;
- remote HTTPS/local-development HTTP transport rules;
- provider-specific discovery and model validation;
- credential replacement/revision promotion and durable cleanup intents;
- team deletion blockers/cascades/cleanup;
- no content visibility expansion through provider management.

Provider metadata and selection rows must remain separate from owner transcript content.

LLM backup tests cover the separate admin-owned selection, owner-encrypted queue-time provider snapshots, and a unique `backup_of_attempt_id` link for each backup quota attempt. Checker attempt numbering and split recovery numbering remain separate from failover. Test primary settlement before backup reservation, hard-quota rejection, credential failure before submission, timeout accounting, duplicate delivery and exact-attempt result fencing. Ordinary Template note tests also cover one same-primary regeneration after malformed, ambiguous, or schema-invalid JSON, with a new reservation and claim, the unchanged frozen redacted request and strict note schema, latest-attempt checkpoint/result fencing, and backup availability after retry failure. This primary retry does not apply to provider errors, timeouts, backup output, or split/checker/suggestion/plaintext workflows. For ordinary Template backup invalid JSON, verify one uniquely linked, separately claimed repair attempt on the same model, exact result and checkpoint fencing, independent quota settlement, retained owner encryption, and guarded migration downgrade. Configuration tests also exercise committed queue/edit locking, credential correction that preserves a queued backup model, and deletion of a terminal backup config followed by a primary-only split retry; malformed snapshots detached from their config must still fail closed. Migration checks must cover the partial primary-attempt uniqueness index and refusal to downgrade while backup-attempt accounting remains.

## Transcript and content boundaries

### Ownership and retention

- transcript roots store owner/team and server-snapshotted retention;
- user payloads cannot extend retention;
- expired roots are filtered by every owner content service before physical cleanup;
- cross-owner access fails without disclosing content/existence beyond the route contract;
- system administrators cannot own transcripts.

### Encryption

Designated fields must contain versioned ciphertext envelopes in PostgreSQL, not plaintext. Tests should cover:

- encrypt/decrypt round trips through service APIs;
- owner-bound associated data and wrong-owner failure;
- Vault/key outage and malformed envelope failure;
- no plaintext fallback;
- password/account recovery preserving content-key access;
- deletion of key/content rows according to lifecycle rules.

### Ingestion

- source audio uses bounded Vault references for queued processing/retry;
- job creation and task-dispatch outbox creation are transactional;
- duplicate task delivery is idempotent/claim-safe;
- processing stale/deadline reconciliation is deterministic;
- Telehealth crash recovery skips captures whose source jobs are still pending and rotates an eligible capture that cannot yet apply, allowing later ready captures to make progress within the bounded batch;
- explicit partial acceptance applies only successful jobs atomically with the new source version, retains failed jobs and their original deadlines, and scopes readiness exceptions to that accepted capture;
- accepted partial retries and in-flight siblings automatically add only unapplied results, preserve clinician edits/deletions and previous note snapshots, and defer while another source holds the writer boundary;
- protected coverage notices survive source edits and redaction snapshots, update only through server source writers, and cannot make an otherwise empty source eligible for generation;
- handed-off Telehealth source expiry preserves interruption acknowledgement, provider accounting and durable cleanup; it terminalises an unaccepted capture, but retains an accepted partial gap without reblocking the consultation, and fences late expired results;
- result text appends in the expected sequence and is encrypted;
- terminal cleanup clears/durably queues source-audio deletion;
- a pre-dispatch credential failure does not consume provider quota.

### Generated documents and redaction

- generated content, request snapshots, sections, working-note/dictation snapshots, and redaction/PII data follow encryption/ownership rules;
- provider requests receive redacted source text;
- reidentification is owner-side after safe generation parsing;
- deletion/retention cascades cover all transcript-derived children;
- audit and task/outbox rows contain metadata only.

## Durable outbox, quota, and cleanup

[test_llm_execution.py](../tests/test_llm_execution.py) also covers timeout observation after deadline expiry, live-root validated-draft promotion, expired-root rejection, checker expiry followed by a late provider response, and duplicate delivery without a second provider call. A main deadline before checker selection preserves the existing no-checker status. Structured checker API tests verify that encrypted checkpoint sections can be replaced safely by the final validated draft. Run the focused file with `APP_ENV=test COOKIE_SECURE_MODE=auto HSTS_SOURCE=app .venv/bin/pytest -q tests/test_llm_execution.py`; keep database-backed commands sequential.

Database tests should cover the transaction and concurrency boundaries for:

- deterministic task-dispatch IDs and payload mismatch rejection;
- source row + outbox atomic creation;
- accepted consultation split intent + progress outbox atomic creation, duplicate task delivery, pending-analysis retries, exact bound-draft initialization, and stale/root-lifecycle terminal behavior;
- immediate publish plus one-second Beat fallback;
- `FOR UPDATE SKIP LOCKED` publication without duplicate broker sends;
- retry/backoff and terminal failure after `TASK_OUTBOX_MAX_ATTEMPTS`;
- quota reservation, expansion, submission, settlement, cancellation, and stale deadlines;
- failed split-dispatch and reservation-expiry reconciliation flush attempt cancellation or unknown settlement before verification fail-open reacquires lifecycle rows, so a populated refresh cannot restore stale attempt state;
- retention cleanup every 10 seconds;
- transcript-audio and provider-secret cleanup jobs, live-reference guards, and rollback compensation;
- deletion helpers that terminalize attempts/remove dispatch rows before source deletion.

Exception/provider-response text must not be persisted in these metadata tables.

## Import/export and configuration assets

Tests for templates, Quick Actions, Smart Phrases, and preference rows should verify:

- personal ownership and team-scope constraints;
- normalized unique names/triggers;
- version-root/active-version invariants;
- imported bundles cannot supply owner/team/creator/active/version/usage authority;
- preflight is read-only and confirmation is one transaction;
- 1 MiB/100-entry bundle limits;
- audit rows omit uploaded content, prompts, names, expansions, and instructions where the audit contract excludes them.

## Adding a database test

Use the least powerful fixture/marker that proves the behavior:

1. keep pure validation tests independent of PostgreSQL;
2. use ordinary `db_session`/`client` rollback isolation for most service/route tests;
3. use `real_db_connections` only for committed visibility, locks, threads, or live-server behavior;
4. use migration fixtures only for Alembic/schema-transition assertions;
5. assert both successful persistence and forbidden/cascade behavior;
6. never target `DATABASE_URL` or rely on a developer's existing application rows.

## Recovery after an interrupted run

The operating system releases the `flock` when the process closes its lock handle or exits. The lock file can remain on disk after a run; its presence does not mean a process still holds the lock. If a run reports contention, check for an active pytest controller or API audit and wait for it to finish. Keep the lock file in place so each process locks the same inode. The next database-backed test rebuilds its worker schema.

Do not repair failures by pointing `TEST_DATABASE_URL` at the application database or by disabling the equality guard.

## Documentation rule

Database behavior that changes through migrations, constraints, or persistence services must update this document and the closest operational feature document. Dated compliance evidence remains a point-in-time record and is not rewritten to match newer schemas.

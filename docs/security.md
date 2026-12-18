# Security model

This document records implemented security boundaries and operational requirements. Repeatable browser/XSS checks are in [security-xss.md](security-xss.md). Authentication details are in [auth.md](auth.md).

## Core invariants

- Transcript-derived content is owner-only.
- Opt-in generation trace content is owner-encrypted, transcript-owned and unavailable after the earlier of 24 hours or transcript expiry. The system administrator may enable capture for an account but cannot read its trace. Provider request snapshots and model text may still contain identifying information after redaction. Credentials, raw provider errors, unredacted source text and redaction mappings are excluded. Trace capture is bounded and can be incomplete.
- Leader or system-administrator authority does not grant transcript, working-note, dictation, generated-document, prompt, redaction, or PII readability.
- System-administrator accounts do not own transcript content.
- Transcript retention is snapshotted from server-owned team policy; user payloads cannot extend it.
- Expired transcript roots are unavailable to owner APIs before asynchronous physical cleanup.
- User and team deletion follow implemented hard-delete semantics and must not be described as recoverable soft deletion.
- Provider credentials, mail credentials, session tokens, trusted-device tokens, auth email tokens, recovery codes, and password material are never stored as recoverable plaintext when hashing or Vault references are sufficient.
- Audit records must contain bounded metadata only, never credentials, cookies, request bodies, prompt text, transcript-derived text, or provider responses.
- Template classification stores its first eligible excerpt and result in owner-encrypted transcript-owned fields. Task, outbox, quota, attempt, usage, and audit rows contain metadata only. The worker applies normal redaction and saved manual PII before LLM dispatch.
- The consultation-split persistence boundary stores proposals, draft and confirmed topic titles, confirmed plans, clinical/source/template/PII/provider snapshots, requests, responses, and recoverable output as owner-encrypted text. It allocates the row UUID before encryption and binds ciphertext to owner, table, field, and row UUID. Its owner/team/transcript fields are not an access grant: active owner scope, denormalized ancestors, and copied retention deadline are checked before decrypting. System administrators cannot create or read split content.
- Split attempts, usage, and outbox rows store only execution IDs, phase kinds, quota estimates, provider adapter/model metadata, timestamps, and safe error codes. They never store content or credentials. Confirmation atomically creates the bundled-generation execution, reservation, and outbox row with encrypted frozen request/provider snapshots. The runtime resolves credentials outside the final database transaction and commits submission before one provider call. A trustworthy durable mixed response retains only independently validated encrypted outcomes. It may queue one automatic recovery using the initial frozen provider snapshot; submitted work with no durable response never auto-retries. Verification waits for a terminal automatic-recovery decision and never snapshots survivors while recovery is active. A clinician retry uses the current eligible provider and a fresh execution, reservation, and outbox row. Keep Available is database-only, idempotent, and blocked while a recovery or verification is active. Disabled manual Retry and Keep requests fail before root lookup and create no work. Workspace/API projections contain only safe counts, flags, IDs, and lifecycle state; they expose no outcome, provider, quota, or recovery content. All materialized notes remain clinician-review drafts.

## Upload resource limits

The outer request middleware counts bytes before multipart parsing or temporary-file spooling. Whole-file clinical uploads allow `WHOLE_FILE_MAX_UPLOAD_BYTES` (default 200 MiB), live audio chunks and recovery uploads allow `LIVE_CHUNK_MAX_UPLOAD_BYTES` (default 24 MiB), and reusable-asset bundles allow 1 MiB, each with an additional 1 MiB request envelope for multipart boundaries and supported metadata. Existing file-content checks still enforce the exact file limits. Other multipart requests are capped at 2 MiB, including unexpected file parts submitted to ordinary forms. Unrelated non-multipart requests retain their existing validation.

Oversized declared lengths receive HTTP 413 before body consumption. Streaming accounting also rejects missing or misleading lengths and chunked bodies; multipart parsing closes partial spool files on rejection. The Docker application `/tmp` uses a tmpfs configurable through `DOCKER_TMPFS_SIZE` (default `1g`, or 1 GiB), with `noexec,nosuid,nodev`; exhaustion fails the request rather than growing the container writable layer. Size tmpfs and worker concurrency together for the expected simultaneous uploads, and provide equivalent bounded temporary storage for other deployments.

At Nginx, configure route ceilings with `client_max_body_size`: `201m` for whole-file clinical uploads, `25m` for live chunks, telehealth audio parts and Deepgram recovery audio, and `2m` for reusable-asset imports and other multipart forms. These defaults include the 1 MiB multipart envelope; adjust the corresponding ceilings when application limits change. Apply the same ceilings to browser and API upload routes. Bound `client_body_timeout`, and set both `proxy_request_buffering off` and `proxy_http_version 1.1` on proxied application locations so chunked requests stream upstream before Nginx writes an entire upload to disk. If ingress buffering is retained, separately bound and protect `client_body_temp_path` storage and its retention; application limits cannot constrain proxy temporary files. Nginx and application limits are cumulative.

## Authentication boundary

OpenScribe uses opaque browser tokens with server-side state:

- `openscribe_session` is the authentication bearer token; PostgreSQL stores only its hash.
- `openscribe_trusted_device` is a separate bearer token used only to skip TOTP after correct password or linked-OIDC primary authentication; PostgreSQL stores only its hash.
- Optional OIDC login uses authorization code flow, discovery, provider-bound one-time state, nonce, `S256` PKCE, strict issuer validation, an asymmetric signing-algorithm allowlist, and signed ID-token validation.
- Users must link an OIDC subject from a full owner session after password and active-TOTP reauthentication. Email claims never create or link accounts.
- OIDC access, refresh, and ID tokens are held only for callback validation and are not persisted or written to audit events. Raw `sub` claims are replaced by versioned, issuer-bound HMAC-SHA-256 digests before persistence. Production accepts only `form_post` callbacks so codes do not appear in access-log URLs.
- OIDC lifecycle logs contain only the configured provider key, login/link purpose, outcome, bounded reason and protocol-stage codes, and status. They do not contain authorization codes, state, PKCE verifiers, cookies, tokens, claims, email addresses, or subjects.
- OIDC client secrets come from provider-scoped Vault KV-v2 paths by default and remain in process memory only for the life of the web process. Environment values are explicit compatibility overrides. Google and Microsoft issue their client secrets; Vault stores but does not generate them.
- The shared OIDC subject-hash key comes from a fixed platform Vault path. OpenScribe creates it once with KV-v2 compare-and-set when absent. All web instances must share that key. Losing or rotating it without an identity migration makes existing links unusable.
- Microsoft email-domain restrictions are an eligibility policy applied to signed claims on every exchange. Email and UPN claims remain mutable attributes: they are neither stored nor used for account lookup. The signed tenant UUID must match the signed tenant-specific issuer.
- `openscribe_csrf` and `openscribe_csrf_anon` are CSRF controls, not authentication tokens.
- Session levels explicitly distinguish onboarding, pending MFA, and full access.
- Protected API routes, workspace-stream entry, and private API documentation share the full-session checks in [`app/main.py`](../app/main.py). Pending MFA and incomplete onboarding keep distinct errors and audit reasons; private API documentation also requires a system administrator.
- Suspension, disable/lock handling, password/account recovery, and sensitive account changes revoke the applicable sessions and trusted-device records.
- Password hashes use Argon2id.
- Unknown-user login attempts still run Argon2id password verification against a dummy hash before returning the same invalid-credential response.

- Consultation-split verification stores no verifier reasoning, patch text, provider response, or source content in batch metadata, APIs, SSE, or logs. Provider input, recoverable response, accepted output, and any corrected output use the owning user's encrypted fields.
- Unexpected consultation-split worker failures emit only a parsed execution UUID, allowlisted phase and reason codes, and a UTC timestamp. The event is log-only and excludes exception text/types, tracebacks, provider details, source/response content, and credentials; it does not change task retry or lifecycle behavior.
- New TOTP seeds are encrypted under the owning user's DEK; recovery codes and auth email tokens are hash-only.

Cookies are `HttpOnly`, `SameSite=Lax`, and use `Secure` according to `COOKIE_SECURE_MODE`. Production startup fails unless `COOKIE_SECURE_MODE=always`.

The first system administrator is a one-time bootstrap path. In production it is unavailable unless `BOOTSTRAP_ADMIN_TOKEN` is configured, and the submitted value must match. Creation obtains a transaction advisory lock and rechecks that no user exists, preventing concurrent requests from creating more than one first administrator.

### MDT guest room access

Guests receive a reusable, revocable invitation link and a separate six-digit PIN by default. The secret remains in the URL fragment and is exchanged over a same-origin, CSRF-protected request. PostgreSQL stores owner-encrypted link/PIN values for explicit host redisplay plus keyed digests for verification. PIN failures are rate-limited. Before the host explicitly opens a new meeting, guests can verify the invitation, choose a meeting role, optionally give a name, and wait; the PIN and waiting grant do not expose the patient agenda or drafts and do not authorize microphone upload. After the meeting is open, host admission exchanges the browser-bound waiting grant for a separate room-scoped credential. Waiting, browser-binding and admitted-access cookies are HttpOnly and scoped to that meeting. Every guest clinical request rechecks current owner, team, retention, room state and host suspension; host lease loss suspends patient, draft, activity, microphone and transport access. Reacquiring host control does not restore guests; the host must review the roster and explicitly restore remaining participants. Leave, kick, closure, deletion and team transfer revoke access. MDT room admission does not grant access to ordinary transcript, provider-debug or trace endpoints. Team role labels are descriptive metadata, meeting snapshots are owner-encrypted, and neither grants authority.

Draft review and copy acknowledgements are owner-only and bound to the saved content revision. The pre-close review summary exposes bounded counts and the root retention deadline, never draft or transcript content. Guest draft access stays read-only. After closure, only the owning host can edit a saved draft, regenerate from current saved assignments, or correct transcript assignment and speaker attribution; those operations do not restore room access. A copied marker is written only after the browser clipboard operation succeeds.

Optional room speech indicators expose one transient status per microphone to
the host and currently admitted guests, alongside that source's label and
roster. Every read and publish rechecks room authorization; publishing also
requires the source's current capture generation and microphone ownership.
The publisher nonce is a concurrency token, not a credential. Muted, paused,
expired, disconnected, or replaced sources cannot appear active from a stale
cache entry. Speech booleans stay in a dedicated volatile Redis instance for
at most three seconds, with persistence and command logging disabled. They are
not copied into database, audit, task, clinical, or coverage records.

## CSRF and origin validation

Browser unsafe requests require project-owned HMAC CSRF tokens:

- anonymous forms use a token bound to an opaque anonymous nonce;
- authenticated forms and same-origin API requests use a token bound to the active session token;
- session rotation invalidates the old token;
- forms submit `_csrf_token`;
- browser JavaScript receives the value through nonce-protected server-rendered state and sends `X-CSRF-Token`;
- the `HttpOnly` CSRF cookie is not read by JavaScript;
- unsafe `/api/v1` requests with session or trusted-device cookies also require a matching `Origin` or `Referer`;
- safe `GET`, `HEAD`, and `OPTIONS` requests are exempt.

Direct request scheme/host is authoritative by default. Set `TRUST_FORWARDED_ORIGIN_HEADERS=true` only when a trusted proxy sanitizes forwarded host/protocol values and direct origin access is blocked.

`CSRF_SECRET` is the preferred explicit signing key. `SECRET_KEY` is a compatibility alias. When neither is set, production startup obtains a stable secret through Vault KV using `CSRF_SECRET_VAULT_REF` or the default logical reference `secret:openscribe/platform/csrf`. Startup fails closed when no stable key can be resolved.

## HTTP security headers and caching

OpenScribe currently emits:

- nonce-based `Content-Security-Policy`;
- `X-Content-Type-Options: nosniff`;
- `Referrer-Policy: strict-origin-when-cross-origin`;
- `X-Frame-Options: DENY`;
- `Cross-Origin-Opener-Policy: same-origin`;
- `Cross-Origin-Resource-Policy: same-origin`;
- `Cross-Origin-Embedder-Policy: credentialless`;
- a restrictive `Permissions-Policy`;
- `X-Robots-Tag: noindex, nofollow, noarchive, nosnippet, noimageindex`;
- HSTS on HTTPS when `HSTS_SOURCE=app`, or only static fallback responses when `HSTS_SOURCE=proxy_static_fallback`.

Choose exactly one HSTS owner. Set `HSTS_SOURCE=proxy` when the reverse proxy emits HSTS for every response.

No-store responses include:

- `/`, login, account request, reset, activation, onboarding, MFA, settings/workspace and admin surfaces;
- public legal routes `/privacy`, `/cookies`, `/terms`, and `/accessibility` when a matching notice is published;
- `/api` and `/api/*`;
- transcript, generated-document, dictation, and preview content routes.

Short public caching is limited to explicit metadata routes and static assets. `robots.txt` denies crawling, but crawler directives are not authorization controls.

API docs are public by default outside production. Production defaults `/docs`, `/redoc`, and `/openapi.json` to fully authenticated system administrators unless `PUBLIC_API_DOCS=true` is explicitly configured.

## Content Security Policy and browser assets

Production browser dependencies must be same-origin. Do not load runtime JavaScript, CSS, fonts, WASM, ONNX models, or other executable assets from public CDNs.

Current policy goals:

- scripts only from `'self'` and the response nonce;
- no `script-src 'unsafe-inline'`;
- no third-party script/style/font/connect origins;
- no inline style attributes;
- `frame-ancestors 'none'`;
- `object-src 'none'`;
- same-origin API, EventSource, and WebSocket connections;
- narrow WASM support only where the pinned local runtime requires it.

Templates must not use `style="..."`. Dynamic visual values should be emitted as escaped/clamped data attributes and applied by nonce-approved code through direct CSS property assignment, not `setAttribute("style", ...)` or `cssText`.

Run the focused checks before merging browser-asset or CSP changes:

```bash
.venv/bin/pytest -q tests/test_cookie_csrf_security.py tests/test_xss_coverage.py
rg '\bstyle\s*=' app/templates
rg 'cdn\.jsdelivr\.net|cdn\.tailwindcss\.com|unpkg\.com|fonts\.googleapis\.com|fonts\.gstatic\.com' app/templates app/static/js
```

Expected search result: no production runtime dependency matches.

## Encryption and key hierarchy

Transcript-derived and other designated owner content is encrypted before PostgreSQL persistence with per-user DEKs. Vault Transit wraps those DEKs under `VAULT_USER_CONTENT_KEK_KEY_NAME`.

Operational rules:

- PostgreSQL stores wrapped DEKs and ciphertext, not plaintext DEKs.
- Vault and PostgreSQL backups are one recovery set; restoring only one side can make encrypted content unreadable.
- User DEKs are not rotated or deleted during ordinary password reset.
- Authentication-material encryption does not expand transcript ownership.
- Encryption failures are controlled service failures and must not silently fall back to plaintext.
- User/content deletion must also remove or durably queue cleanup for corresponding Vault material where the current model requires it.

See [mfa-secret-encryption.md](mfa-secret-encryption.md) for TOTP compatibility and recovery behavior.

## Provider credentials and outbound requests

Provider metadata lives in PostgreSQL. Raw credentials live in Vault or the deployment identity layer.

- API/browser responses expose `has_secret` or credential status, never the raw credential or unrestricted Vault reference.
- Credentials are read only inside authorized provisioning/inspection or worker runtime paths.
- Required-auth edit drafts that inherit a saved credential copy it to a draft-owned versioned Vault path before commit; they do not persist an alias to the active secret.
- Replacement/removal/deletion records a durable cleanup intent for retired Vault references.
- Cleanup workers verify that a reference is no longer live before deleting it.
- Rollback compensation queues orphan cleanup when a Vault write succeeded but the database transaction failed.
- Provider error persistence/logging uses bounded safe codes rather than raw response bodies.
- Remote provider endpoints require HTTPS; HTTP is limited to localhost/private development targets under explicit adapter rules.
- SSRF-sensitive inspection follows validated schemes/hosts, redirect rules, response size/content constraints, and provider-specific contracts. Provider base URLs reject known cloud metadata names and addresses, including AWS, Alibaba, AWS IPv6, and Google metadata targets. This denylist does not remove support for `localhost`, loopback, or private-address local providers such as Ollama and Presidio.
- Provider OpenAPI inspection reads at most 2 MiB. Model discovery reads at most 1 MiB. Ollama generation streams accept at most 8 MiB and 10,000 fragments. A declared or streamed excess fails as a bounded provider error rather than being retained in memory.

`PROVIDER_CREDENTIAL_FINGERPRINT_SECRET` is used for non-reversible STT duplicate-credential fingerprints. Set a stable dedicated production value.

## Queued work and temporary audio

Generation and ingestion creation use a durable metadata-only task-dispatch outbox. Business data commits before broker publication; a ten-second Beat sweep is the fallback when the immediate publish is missed or fails, and for future-due ingestion retries. A missed eligible row normally waits up to ten seconds for recovery; failed broker publication keeps its existing retry backoff.

- Broker payloads identify database rows; they do not contain transcript-derived content or credentials.
- Provider credentials are resolved before a provider attempt is marked submitted.
- Definite pre-dispatch credential failure cancels quota reservation without consuming provider quota.
- Duplicate delivery is handled through database claim/idempotency controls.
- Uploaded source audio needed for asynchronous processing or retry is stored under a bounded Vault reference. Its deadline is fixed at the original Vault write and does not reset on automatic or manual retry. Expired source audio is unavailable for retry immediately, and the API/workspace report that expiry before physical cleanup. Live retry controls do not skip an expired failed chunk to offer a later chunk. Successful processing and transcript deletion clear it sooner; the periodic worker expires every remaining source at 24 hours and uses the durable cleanup queue when Vault deletion fails. Unsubmitted audio stays in current-tab JavaScript memory, never Web Storage, IndexedDB, task/audit metadata, URLs, or logs; it is lost when the tab's browser state is destroyed. An unresolved failed Deepgram stream window can place matching recovery audio in Vault for up to 24 hours, bounded by transcript retention, until the owner retries or discards the gap.
- Retention cleanup, failed-ingestion source expiry, transcript-audio cleanup, provider-secret cleanup, audit expiry, legal-document expiry, and quota lifecycle processing run every 10 seconds.

## Security audit

`security_audit_events` stores bounded metadata such as action, actor/target/team IDs, outcome, reason codes, route, method, sanitized IP, and user agent.

Ordinary identifiable rows expire after six calendar months. The control-queue worker deletes due rows in locked batches and is safe to repeat. A fully authenticated system administrator can place a documented hold for an incident, contractual investigation, legal duty or dispute. Each approval records an owner, reason, review date and expiry, lasts no more than 90 days, and must be renewed explicitly. An account that owns an active hold cannot be deleted until the hold is released or transferred. Release or expiry restores the ordinary deletion rule.

The sanitizer removes nested keys containing sensitive terms, escapes CR/LF, bounds strings, lists, maps, and serialized detail size, and never intentionally records request bodies. Login/reset subjects are stored as HMAC-SHA256 digests, not raw email addresses. Account lifecycle log records use the target user ID and do not include the raw target email.

Configure a dedicated `AUDIT_SUBJECT_HASH_SECRET` in production where practical. The fallback chain uses `SECRET_KEY`, `CSRF_SECRET`, or the stable Vault-backed CSRF key. Audit client-IP trust is disabled by default:

- `AUDIT_TRUST_X_FORWARDED_FOR=true` trusts the first forwarded address;
- `AUDIT_TRUST_CLOUDFLARE=true` trusts Cloudflare's client address;
- enable either only behind the expected sanitizing proxy with blocked direct origin access.

## Operator legal content

Each deployment has one optional global operator profile and fixed privacy, cookie/browser-storage, terms, and accessibility document roots. System administrators write a restricted Markdown subset in the Legal content admin tab. The server parses headings, paragraphs, flat bullet lists, bold and italic text, bounded tables, inline or standalone HTTPS links, and inline email links into validated structured blocks before saving. Email links accept one plain address and do not accept query parameters. It removes harmless unsupported presentation marks, keeps their wording and warns the administrator. It rejects HTML, unsafe link schemes and structures that could change meaning, such as numbered or nested lists, block quotes and code blocks. Preview and publication render only validated blocks; they never render parser-produced HTML. Publishing atomically supersedes the previous version; rollback creates a new draft. Each legal change and its sanitized audit row commit in the same transaction. Public routes return 404 until the matching kind is published, and footer links appear only for published kinds. Accessibility statements follow the same versioning and publishing flow and require no user acceptance step.

The maintained application cookie and Web Storage inventory is in [cookies-browser-storage.md](cookies-browser-storage.md). It separates application behavior from deployment-specific Cloudflare behavior and records the current minimisation finding for persistent transcript-linked browser metadata.

The profile and documents must not contain patient, transcript, provider-secret or customer-specific content. Missing identity, contact or required notices creates a persistent system-administrator warning but does not block startup, readiness, sign-in or use. `/.well-known/security.txt` uses only the configured security contact and returns 404 when it is absent; it never falls back to a project or Memre identity.

Abandoned drafts expire after 12 calendar months. Superseded published versions remain for six years after replacement. An active system-administrator legal hold blocks scheduled deletion until release. Current published versions are never retention candidates.

Scribe Terms acceptance stores one record per user and accepted version with a server-recorded timestamp. Existing document retention applies to the published text. Acceptance records keep their version number until account deletion. Only system administrators can view another user's acceptance history or download it as a CSV from the account deletion prompt. Deleting the account removes the acceptance records with it.

## Rate limiting and quotas

Authentication and account-security endpoints use fixed SlowAPI limits. Upload and LLM generation routes use configurable burst/daily limits and owner/session/IP-aware keys. Redis is the limiter store; `RATE_LIMIT_KEY_PREFIX` can isolate deployments sharing Redis.

System-admin quotas and provider attempts are abuse/usage controls, not authorization grants. Quota rows contain accounting metadata and must not contain prompt or transcript text. Explicit LLM timeouts and expired submitted LLM deadlines settle at zero token units and do not contribute token or estimated-cost values to usage reports; safe failure and transport metadata remain available for operations. Other unknown submitted outcomes remain conservative, and STT accounting is unchanged.

IP-keyed rate limits use the socket peer by default. `RATE_LIMIT_TRUST_CLOUDFLARE=true` uses a valid `CF-Connecting-IP`; if it is not enabled, `RATE_LIMIT_TRUST_X_FORWARDED_FOR=true` uses the first valid `X-Forwarded-For` address. Invalid trusted-header values fall back to the socket peer. Enable either setting only after the proxy/CDN is the sole origin path and overwrites that header. Header trust without those two conditions lets direct callers select another client's rate-limit key.

`ALLOWED_HOSTS` uses Trusted Host middleware. Production accepts only explicit hostnames and rejects wildcard entries, including a wildcard derived from `APP_PUBLIC_URL`. Set `APP_HEALTHCHECK_HOST` to one allowed canonical host so internal health probes do not require a localhost exception.

See [environment.md](environment.md) for exact variables/defaults and [auth.md](auth.md) for route limits.

## Local and Docker exposure

Checked-in defaults bind FastAPI, PostgreSQL, Redis, and Vault to localhost. Persistent Compose publishes only the application port selected by `DOCKER_APP_BIND`; service ports remain localhost-bound.

- Do not expose the local Vault server or its root/unseal material.
- Exposing Redis also exposes Celery broker/result data and limiter state.
- Do not use `FORWARDED_ALLOW_IPS=*` unless the application origin is unreachable except through the trusted proxy.
- Enabling forwarded-origin or audit-header trust does not secure direct origin access.
- Enabling Cloudflare or forwarded-header rate-limit trust also does not secure direct origin access; it requires origin restriction and header overwrite.
- `start-dev.sh` remote bind/service exposure requires explicit development opt-ins.

The persistent Docker profile is a single-host runtime baseline, not a complete production security architecture. Production requires external TLS/proxy controls, managed secrets, backups, monitoring, least-privilege service identities, and deliberate database/Redis/Vault hardening. See [docker.md](docker.md).

## Deployment work not completed by the application

Operators still need to restrict the origin before enabling Cloudflare rate-limit trust, add Cloudflare WAF rate rules, configure proxy request-body caps, and redirect `www` or remove unneeded wildcard DNS. Image digest locking and full dependency-hash locking remain open. Password-reset email timing is not yet backed by durable asynchronous delivery; adopt that design if stronger uniformity is required.

## Library import/export boundary

Template and Quick Action bundles are limited to caller-owned personal assets and current-team visible assets. Smart Phrase import/export is owner-only. Import never accepts file-supplied ownership, team, creator, active state, version, usage, or authority metadata.

Preflight is read-only. Confirmation revalidates the original file and creates selected assets in one transaction. Bundle uploads are limited to 1 MiB and 100 entries. Audit events exclude uploaded JSON and asset content.

## Explicitly forbidden

- storing session or trusted-device tokens in `localStorage` or `sessionStorage`;
- exposing authentication tokens to browser JavaScript;
- treating CSRF cookies as authentication;
- granting leaders/admins owner-content access because of management authority;
- logging credentials, cookies, raw reset/setup tokens, TOTP values, recovery codes, prompts, transcripts, notes, dictation, PII values, uploaded audio, or raw provider responses;
- storing provider secrets in PostgreSQL;
- loading production runtime browser dependencies from public CDNs;
- describing dated compliance evidence as proof of the current build without a current rerun.

Files under `docs/Compliance/` and dated security-evidence directories are point-in-time records. Preserve them as evidence snapshots and add newer assessments rather than rewriting historical results.

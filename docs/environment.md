# Environment variables

OpenScribe reads configuration from process environment variables. For local use, copy `.env.example` to `.env`. `start-dev.sh` sources that file directly; Docker Compose reads it for interpolation and explicitly maps supported runtime values into the application container.

The persistent Compose runtime replaces only addresses that must use Docker service DNS (`postgres`, `redis`, and `vault`) and the container's internal web bind. Other mapped values use `.env` when present and the defaults documented below when absent.

## Configuration rules

- Never commit `.env` or place real credentials in `.env.example`.
- Blank values mean intentionally unset unless a row says otherwise.
- Restart the web process, Celery worker, and Celery Beat after changing runtime settings.
- Prefer `APP_ENV`; `ENVIRONMENT` and `ENV` are compatibility fallbacks.
- Prefer `CSRF_SECRET`; `SECRET_KEY` is a compatibility alias. `APP_SECRET_KEY` is not used.
- Production must not use local Compose credentials, local Vault root tokens, seeded test accounts, or development fallback secrets.
- Proxy trust settings are independent: Uvicorn forwarded-header trust, CSRF origin reconstruction, audit client-IP trust, and rate-limit client-IP trust must each be configured deliberately.

## Application and HTTP

| Variable | Code default / example | Purpose |
| --- | --- | --- |
| `APP_ENV` | `production` when all environment selectors are unset; `.env.example` sets `local` | Runtime mode. Use `local` for local development and set `production` explicitly for deployment. |
| `ENVIRONMENT`, `ENV` | unset | Compatibility fallbacks used only when `APP_ENV` is unset. |
| `APP_HOST` | `127.0.0.1` in host tooling | Host bind used by `start-dev.sh`. Compose binds the container internally to `0.0.0.0`. |
| `APP_PORT` | `8080` | Host development port and Docker-published port. The application container listens on internal port `8080`. |
| `DOCKER_TMPFS_SIZE` | `1g` | Compose-only shared `/tmp` tmpfs ceiling. Includes upload spools, audio conversion, and Beat state; raise with concurrent maximum-size jobs and provision RAM accordingly. |
| `APP_PUBLIC_URL` | `http://127.0.0.1:8080` in local configuration | Canonical browser URL used in generated links and transactional email. |
| `APP_SOURCE_REPOSITORY_URL` | `https://github.com/AbsurdSyssie/OpenScribe` | Public repository used by `scripts/deploy-compose.sh` to build the exact commit URL. Forks must set this to their public repository. The application container does not use this variable directly. |
| `APP_SOURCE_CODE_URL` | `https://github.com/AbsurdSyssie/OpenScribe` | Source-code link shown in every application footer. Set it to complete corresponding source for the exact deployed release, including deployment modifications. Only absolute `http` or `https` URLs are used; an invalid value falls back to the default. |
| `APP_RELEASE` | Git commit when available; otherwise `unversioned build` | Text shown beside the source-code link. Set this to the immutable release identifier deployed by your build process. |
| `ALLOWED_HOSTS` | unset | Comma-separated hostnames accepted by Trusted Host middleware. In production, use exact public hosts only; wildcards are rejected. If unset, production uses the hostname from `APP_PUBLIC_URL`; startup fails if it cannot derive one. Non-production allows all hosts for local tooling. |
| `APP_HEALTHCHECK_HOST` | `127.0.0.1` locally | Host header sent by the Compose health check. In production it must equal one exact `ALLOWED_HOSTS` entry, normally the canonical public hostname. It does not create an additional allowed host. |
| `BOOTSTRAP_ADMIN_TOKEN` | unset | Deployment credential required to create the first system administrator in production. Keep it in deployment secret storage, not source control. Production hides/disables bootstrap when it is unset. |
| `CSRF_SECRET` | unset | Preferred explicit CSRF signing secret. Required in production unless stable Vault bootstrap is available. |
| `SECRET_KEY` | unset | Compatibility alias used by CSRF, audit hashing, and provider fingerprint fallback chains. Do not set it differently from `CSRF_SECRET`. |
| `CSRF_SECRET_VAULT_REF` | unset | Optional Vault KV reference for the platform CSRF secret. The default logical reference is `secret:openscribe/platform/csrf`. |
| `COOKIE_SECURE_MODE` | `auto` | `auto`, `always`, or `never`. Production startup requires `always`. |
| `HSTS_SOURCE` | `app` | `app`, `proxy`, or `proxy_static_fallback`; selects the single HSTS owner. |
| `PUBLIC_API_DOCS` | unset | Unset means public outside production and system-admin-only in production. Explicit `true` or `false` overrides this. |
| `TRUST_FORWARDED_ORIGIN_HEADERS` | `false` | Allows CSRF origin checks to reconstruct the expected origin from sanitized `X-Forwarded-Proto` and `X-Forwarded-Host`. Enable only when a trusted proxy is the sole route to the origin. |
| `AUDIT_TRUST_X_FORWARDED_FOR` | `false` | Trust the first sanitized `X-Forwarded-For` address for audit metadata. |
| `AUDIT_TRUST_CLOUDFLARE` | `false` | Trust Cloudflare's client-IP header for audit metadata. |
| `RATE_LIMIT_TRUST_X_FORWARDED_FOR` | `false` | Use the first valid `X-Forwarded-For` address for IP-keyed rate limits when Cloudflare trust is not enabled. |
| `RATE_LIMIT_TRUST_CLOUDFLARE` | `false` | Use a valid `CF-Connecting-IP` for IP-keyed rate limits. This takes precedence over `RATE_LIMIT_TRUST_X_FORWARDED_FOR`. |
| `AUDIT_SUBJECT_HASH_SECRET` | unset | Dedicated HMAC key for hashing login/reset subjects in audit events. When unset, code falls back to `SECRET_KEY`, `CSRF_SECRET`, or the stable Vault-backed CSRF secret. A dedicated production value reduces key reuse. |

`FORWARDED_ALLOW_IPS`, documented under Docker, controls which proxy addresses Uvicorn trusts. It does not by itself enable the CSRF, audit, or rate-limit trust switches above. Enable a rate-limit trust switch only after the named proxy/CDN is the sole route to the origin and overwrites that header. Otherwise a direct caller can choose another client's rate-limit bucket.

## OpenID Connect login

OIDC is off by default. Register the exact callback with the provider before enabling it. Users then link the provider from `/workspace/account`; OpenScribe does not create accounts from provider claims.

| Variable | Default | Purpose |
| --- | --- | --- |
| `OIDC_SUBJECT_HASH_SECRET` | unset | Optional environment override for the stable 32-4096-byte subject-hash key. When set, it takes precedence over Vault. Use only for local development or an existing deployment that already injects this key. Losing or changing it requires users to relink. |
| `OIDC_SUBJECT_HASH_SECRET_VAULT_REF` | `secret:openscribe/platform/oidc-subject-hash` | Vault KV-v2 reference for the shared subject-hash key. When the environment override is unset, OpenScribe reads this key or creates it once with compare-and-set. The field is `subject_hash_secret`. |
| `GOOGLE_OIDC_ENABLED` | `false` | Enables the built-in Google OIDC profile. |
| `GOOGLE_OIDC_CLIENT_ID` | unset | Google OAuth client identifier. |
| `GOOGLE_OIDC_CLIENT_SECRET` | unset | Optional environment override for the Google client secret. When set, it takes precedence over Vault. |
| `GOOGLE_OIDC_CLIENT_SECRET_VAULT_REF` | `secret:openscribe/oidc/google` | Vault KV-v2 reference for the Google client secret. The path must be exactly `openscribe/oidc/google` and the field is `client_secret`. |
| `GOOGLE_OIDC_REDIRECT_URI` | unset | Exact registered callback: `https://<host>/auth/oidc/google/callback`. Production requires HTTPS. |
| `GOOGLE_OIDC_RESPONSE_MODE` | `query` outside production; `form_post` in production | Callback mode. `form_post` requires an HTTPS redirect URI; production requires `form_post`. Use `query` for an HTTP localhost callback. |
| `MICROSOFT_OIDC_ENABLED` | `false` | Enables the built-in Microsoft identity-platform profile through the `common` tenant endpoint. |
| `MICROSOFT_OIDC_CLIENT_ID` | unset | Microsoft application client identifier. |
| `MICROSOFT_OIDC_CLIENT_SECRET` | unset | Optional environment override for the Microsoft client secret. When set, it takes precedence over Vault. |
| `MICROSOFT_OIDC_CLIENT_SECRET_VAULT_REF` | `secret:openscribe/oidc/microsoft` | Vault KV-v2 reference for the Microsoft client secret. The path must be exactly `openscribe/oidc/microsoft` and the field is `client_secret`. |
| `MICROSOFT_OIDC_REDIRECT_URI` | unset | Exact registered callback: `https://<host>/auth/oidc/microsoft/callback`. Production requires HTTPS. |
| `MICROSOFT_OIDC_RESPONSE_MODE` | `query` outside production; `form_post` in production | Callback mode. `form_post` requires an HTTPS redirect URI; production requires `form_post`. Use `query` for an HTTP localhost callback. |
| `MICROSOFT_ALLOWED_EMAIL_DOMAINS` | `nhs.net,nhs.uk,*.nhs.uk` | Comma-separated eligibility allowlist checked against signed `email`, then `preferred_username`, on linking and each login. `*.nhs.uk` permits real subdomains but not `nhs.uk` itself; the default lists both. |
| `CIS2_OIDC_ENABLED` | `false` | Enables the dedicated NHS Care Identity (CIS2) OIDC profile. See [cis2.md](cis2.md). |
| `CIS2_OIDC_ISSUER` | unset | Exact case-sensitive issuer supplied for the registered CIS2 environment. OpenScribe does not supply an NHS environment URL. |
| `CIS2_OIDC_DISCOVERY_URL` | `<issuer>/.well-known/openid-configuration` | Optional exact discovery URL for the registered CIS2 environment. |
| `CIS2_OIDC_CLIENT_ID` | unset | Client identifier issued to the deploying organisation. |
| `CIS2_OIDC_CLIENT_SECRET` | unset | Optional environment override for the deployment's CIS2 client secret. When set, it takes precedence over Vault. |
| `CIS2_OIDC_CLIENT_SECRET_VAULT_REF` | `secret:openscribe/oidc/cis2` | Vault KV-v2 reference for the CIS2 client secret. The path must be exactly `openscribe/oidc/cis2` and the field is `client_secret`. |
| `CIS2_OIDC_CLIENT_AUTH_METHOD` | `client_secret_post` | The initial CIS2 integration supports only `client_secret_post`. `private_key_jwt` is tracked as production hardening and fails closed if selected now. |
| `CIS2_OIDC_REDIRECT_URI` | unset | Exact registered callback: `https://<host>/auth/oidc/cis2/callback`. Production requires HTTPS. |
| `CIS2_OIDC_SCOPES` | `openid` | Space-separated scopes agreed during CIS2 onboarding. `openid` is required. Do not add guessed scopes. |
| `CIS2_OIDC_RESPONSE_MODE` | `query` | CIS2 supports `query`; other modes fail configuration. OpenScribe removes callback query parameters from the ASGI access-log target before the response starts. |
| `CIS2_OIDC_ALLOWED_ID_TOKEN_ALGORITHMS` | `RS256` | Comma-separated asymmetric signing-algorithm allowlist. It must match the registered environment's discovery metadata. |
| `CIS2_OIDC_ACR_VALUES` | unset | Space-separated authentication-context values agreed with NHS England and requested from CIS2. |
| `CIS2_OIDC_REQUIRED_ACR_VALUES` | unset | Accepted returned ACR values. Each must also appear in `CIS2_OIDC_ACR_VALUES`; a missing or different claim fails login. |
| `OIDC_ENABLED` | `false` | Enables one custom OIDC provider, which may run alongside Google and Microsoft. |
| `OIDC_PROVIDER_KEY` | `oidc` | Stable lowercase audit/configuration and route label, 1-64 characters. It must differ from `google` and `microsoft` when those profiles are enabled. |
| `OIDC_PROVIDER_NAME` | `Single sign-on` | Custom provider name shown on login and account pages. |
| `OIDC_ISSUER` | unset | Exact case-sensitive issuer expected in discovery and signed ID tokens. |
| `OIDC_DISCOVERY_URL` | `<issuer>/.well-known/openid-configuration` | Optional exact custom-provider discovery URL. |
| `OIDC_CLIENT_ID` | unset | Custom provider client identifier. |
| `OIDC_CLIENT_SECRET` | unset | Optional environment override for a custom provider client secret used by `client_secret_basic` or `client_secret_post`. |
| `OIDC_CLIENT_SECRET_VAULT_REF` | `secret:openscribe/oidc/oidc` | Vault KV-v2 reference for a custom provider secret. Its exact path must be `openscribe/oidc/<OIDC_PROVIDER_KEY>` and its field is `client_secret`; change this default when changing the provider key. |
| `OIDC_CLIENT_AUTH_METHOD` | `client_secret_basic` | `client_secret_basic`, `client_secret_post`, or `none`; the custom provider must advertise the method. |
| `OIDC_REDIRECT_URI` | unset | Exact callback `https://<host>/auth/oidc/<OIDC_PROVIDER_KEY>/callback`. Production requires HTTPS. |
| `OIDC_SCOPES` | `openid profile email` | Space-separated scopes. `openid` is required. OpenScribe uses only signed issuer and `sub` claims for account identity. |
| `OIDC_RESPONSE_MODE` | `query` outside production; `form_post` in production | Callback mode. `form_post` requires an HTTPS redirect URI; production requires `form_post`. Use `query` for an HTTP localhost callback. |
| `OIDC_ALLOWED_ID_TOKEN_ALGORITHMS` | `RS256` | Comma-separated asymmetric signing-algorithm allowlist. The provider must advertise at least one listed value. Symmetric and unsigned ID tokens are rejected. |
| `OIDC_ACR_VALUES` | unset | Optional space-separated authentication-context values requested from the provider. |
| `OIDC_REQUIRED_ACR_VALUES` | unset | Optional accepted ACR values. Each value must also appear in `OIDC_ACR_VALUES`; a missing or different `acr` claim fails login. |

Discovery, authorization, token, and JWKS endpoints must use HTTPS when the configured issuer uses HTTPS. Each provider must support authorization code flow, `S256` PKCE, the chosen response mode, and its configured client authentication method. Register each callback exactly; callback paths contain the provider key. Client secrets are cached in each web process, so restart or roll the web processes after changing one in Vault.

Vault cannot invent a Google, Microsoft, or CIS2 client secret because it must match the value issued by that provider. Store the issued value under the provider's fixed path. The app's runtime Vault identity needs `read` on those provider paths. It needs `read`, `create`, and `update` on the subject-hash path so the first enabled instance can create the shared key. Keep production operator write credentials separate from the app's runtime identity.

Google accepts any Google account, but an existing OpenScribe user must link it first. Microsoft accepts accounts whose signed email or preferred username matches the configured allowlist. Neither provider claim creates an account, matches an OpenScribe email, changes team membership, or grants an OpenScribe role.

### NHS CIS2

Use the dedicated `CIS2_OIDC_*` settings, not the custom `OIDC_*` provider workaround. OpenScribe roles and team membership remain authoritative. See [cis2.md](cis2.md) for the implemented boundary, deployment steps, and remaining compatibility work.

## Database, Redis, Celery, and durable dispatch

| Variable | Local default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://ambient:ambient@localhost:5432/ambient_scribe` | Primary SQLAlchemy database URL. Compose uses service host `postgres`. |
| `TEST_DATABASE_URL` | `postgresql+psycopg://ambient:ambient@localhost:5432/ambient_scribe_test` | Test database URL. It must never resolve to the application database. |
| `RATE_LIMIT_STORAGE_URL` | `redis://localhost:6379/0` | Redis store used by SlowAPI. Compose uses service host `redis`. |
| `WORKSPACE_REVISION_ENABLED` | `true` except `APP_ENV=test` | Check Redis revisions every second for active and idle workspace streams. With revisions disabled or Redis unavailable, refresh from the database every second during active work and every five seconds while idle. |
| `WORKSPACE_REVISION_REDIS_URL` | `RATE_LIMIT_STORAGE_URL` | Optional process environment override for owner, team and global revision keys. Compose uses the rate-limit Redis endpoint. Revision keys contain scope IDs and integer counters. |
| `MDT_ACTIVITY_ENABLED` | `false` | Enables shared, transient microphone speech indicators in MDT rooms. Capture and transcription do not depend on this optional channel. |
| `MDT_ACTIVITY_REDIS_URL` | unset | Explicit URL for a dedicated volatile Redis instance. There is no fallback to the rate-limit, workspace-revision, or Celery Redis URLs. The optional Compose service uses `redis://mdt-activity-redis:6379/0`. |
| `TEST_RATE_LIMIT_STORAGE_URL` | `redis://localhost:6379/15` | Test rate-limit store. |
| `RATE_LIMIT_KEY_PREFIX` | empty | Optional SlowAPI key namespace. The test harness sets per-worker prefixes; separate deployments sharing Redis should use distinct values. |
| `CELERY_BROKER_URL` | `redis://localhost:6379/2` | Celery broker. Compose uses service host `redis`. |
| `CELERY_RESULT_BACKEND` | broker URL | Celery result backend. |
| `CELERY_LOG_LEVEL` | `INFO` | Worker and Beat log level. |
| `DEEPGRAM_LIVE_LOG_PATH` | `.local/logs/deepgram-live.jsonl` in `.env.example`; `start-dev.sh` default when unset | Host-development-only, optional rotating file sink for allowlisted Deepgram live diagnostics. Set it to an empty value to disable the file sink while retaining stdout diagnostics. `start-dev.sh` passes it only to FastAPI. The active file is capped at 5 MiB with two backups (15 MiB total); Docker does not map this value or write a diagnostic file. See [live_stt.md](live_stt.md#live-diagnostics). |
| `TELEHEALTH_DIAGNOSTICS_LOG_PATH` | `.local/logs/telehealth-capture.jsonl` for local development; dedicated Docker volume for the runtime | Dedicated secure rotating JSONL sink for *allowlisted, content-free* Telehealth capture events. 5 MiB maximum active file plus two backups (15 MiB total). No terminal/browser console fallback; an unavailable or unsafe sink accepts no records. The Docker volume persists across normal restarts and must be separately deleted when required by local operational retention policy. Feature gate `TELEHEALTH_API_ENABLED` remains default off. |
| `TELEHEALTH_DIAGNOSTICS_DEBUG_UI` | `false` | Optional server-rendered live event panel for development; disabled for users by default. Enable only on isolated test deployments. Does not expose server logs or clinical content. |
| `TELEHEALTH_API_ENABLED` | `false` | Enables the Telehealth capture preview. Keep disabled until browser, privacy, and clinical validation and release gates are complete. Compose passes this setting to the application container. |
| `CELERY_TASK_ALWAYS_EAGER` | `false` | Test-only synchronous execution switch. Compose forces `false`. |
| `TASK_OUTBOX_MAX_ATTEMPTS` | `10` | Maximum broker-publication attempts before a durable task-dispatch row becomes failed. Retry delay starts at 10 seconds and is capped at one hour. |

Workspace revisions publish after the outer database transaction commits. Savepoint rollback discards only that savepoint's pending revisions. No-op assignments and session or login heartbeats skip revision writes. Session revocation and other meaningful changes still trigger them. A connected stream rechecks authorization every five seconds and refreshes its database projection at least every 15 seconds while revisions are available. Expiry can cause an earlier refresh. Owning team leaders' generated-document views fetch provider-attempt metadata in batches while applying the existing role, owner, team and transcript checks.

Celery Beat checks pending task-dispatch outbox rows every 10 seconds, down from once per second, and pending forced team transfers every five seconds. It also reconciles due MDT automatic-generation intents every five seconds on the generation queue. Ordinary dispatches still publish immediately after their business transaction commits. A committed row missed by the fast path is normally picked up within 10 seconds after it becomes due (previously 1 second); a failed immediate publish first waits the existing 10-second retry backoff, then up to 10 seconds for the next sweep (previously up to 1 second). Future-due ingestion retries also use this sweep for first delivery. These are nominal scheduling bounds, not guarantees during worker/broker outages. Transcript-root retention, 24-hour failed-ingestion source expiry, Telehealth capture reconciliation, transcript-audio cleanup, six-month security-audit expiry, legal-document retention, provider-secret cleanup, and quota lifecycle processing run every 10 seconds. These schedules are code constants, not environment settings.

Maintained launchers validate the mode and all concurrency values before bootstrap. Workers use the prefork pool and prefetch multiplier 1; task acknowledgement and durable claim/idempotency behavior are unchanged. Each runtime starts one Beat. Size concurrency against measured memory, CPU, and provider capacity: setting generation concurrency to 10 is supported, but a 1 CPU / 2 GB host is too small to enable ten slots without capacity assessment. Changing these settings requires restarting the runtime.

Accepted consultation split Create intents use the existing task outbox to start `openscribe.process_consultation_split_intent`. Its worker retries with bounded backoff while analysis is queued or processing; it has no separate Beat schedule. A later preference or deployment-gate change affects new split actions, while already accepted intent progress remains subject to owner, source-freshness, and transcript-retention checks. Existing gates continue to control workspace visibility and explicit review/confirmation.

Redis append-only persistence protects queued work, result data, and rate-limit state across normal restarts. PostgreSQL remains authoritative and Redis is not a substitute for database backups.

MDT speech activity uses a separate volatile store. Before using it, the application requires explicitly disabled AOF and RDB scheduling, disabled slowlog and latency monitoring, and bounded memory with eviction. Missing or unreadable configuration makes the indicator unavailable. The latest source boolean expires after at most three seconds; reconnecting replaces its publisher nonce, and a delayed publish cannot recreate an expired key. Activity never enters clinical snapshots, PostgreSQL, audit records, or task queues. See [docker.md](docker.md#optional-mdt-speech-indicators) for the optional service.

## Vault and application cryptography

| Variable | Local default | Purpose |
| --- | --- | --- |
| `VAULT_ADDR` | `http://127.0.0.1:8200` | Vault API address. Compose uses `http://vault:8200`. |
| `VAULT_TOKEN` | code fallback `root`; `.env.example` leaves it blank | Direct Vault token. Do not rely on the code fallback outside the local development server. |
| `VAULT_TOKEN_FILE` | local bootstrap file when available | File containing the Vault token. Compose uses the read-only scoped identity at `/app/.local/vault-runtime/token`; only the isolated bootstrap service mounts root/unseal material. |
| `VAULT_KV_MOUNT` | `secret` | KV-v2 mount for provider and platform secrets. |
| `VAULT_TRANSIT_MOUNT` | `transit` | Transit mount used to wrap and unwrap user-content DEKs. |
| `VAULT_USER_CONTENT_KEK_KEY_NAME` | `openscribe-user-content-kek` | Transit key used for user-content DEKs. |
| `LOCAL_VAULT_WAIT_TIMEOUT_SECONDS` | `90` | Maximum local bootstrap wait for Vault. |
| `LOCAL_VAULT_WAIT_RETRY_INTERVAL_SECONDS` | `1` | Local Vault bootstrap retry interval. |
| `PROVIDER_CREDENTIAL_FINGERPRINT_SECRET` | development fallback when unset | HMAC key used only for non-reversible STT duplicate-credential fingerprints. Set a stable secret in production so fingerprints do not depend on compatibility keys or the development fallback. |

The local bootstrap stores a root token and unseal key and is suitable only for a controlled local or single-host development environment. Production should pre-provision Vault mounts and keys and inject least-privilege runtime credentials. PostgreSQL, Vault storage, and Vault bootstrap material form one recoverable encrypted-content set and must be backed up consistently.

## Transactional email

| Variable | Default | Purpose |
| --- | --- | --- |
| `MAIL_TRANSPORT` | `disabled` | `disabled`, `stdout`, or `resend`. `stdout` is restricted to local/test environments. |
| `MAIL_FROM_ADDRESS` | `no-reply@example.com` in sample/Compose | Sender address; required when mail is enabled. |
| `MAIL_FROM_NAME` | `OpenScribe` | Sender display name. |
| `MAIL_REPLY_TO` | unset | Optional reply-to address. |
| `RESEND_API_KEY` | unset | Plaintext Resend key; use only in controlled local development or inject it as a deployment secret. |
| `RESEND_API_KEY_VAULT_REF` | unset | Vault reference for a Resend key. |

`APP_PUBLIC_URL` is also required when mail is enabled so setup and recovery links point at the correct instance.

## Request rate limits, quotas, and retention

| Variable | Default | Purpose |
| --- | --- | --- |
| `LIVE_CHUNK_UPLOAD_RATE_LIMIT` | `1/second` | Live audio chunk request rate limit. |
| `WHOLE_FILE_UPLOAD_BURST_RATE_LIMIT` | `1/5 seconds` | Whole-file burst request limit. |
| `WHOLE_FILE_UPLOAD_DAILY_RATE_LIMIT` | `100/day` | Whole-file daily request limit. |
| `LLM_GENERATION_BURST_RATE_LIMIT` | `20/3 minutes` | LLM generation burst limit. |
| `LLM_GENERATION_DAILY_RATE_LIMIT` | `200/day` | LLM generation daily limit. |
| `LIVE_CHUNK_HOURLY_DURATION_LIMIT_SECONDS` | `3600` | Hourly live-audio duration safeguard. |
| `WHOLE_FILE_HOURLY_UPLOAD_BYTES` | `209715200` | Hourly whole-file byte safeguard (200 MiB). |
| `WHOLE_FILE_HOURLY_DURATION_LIMIT_SECONDS` | `14400` | Hourly whole-file duration safeguard (4 hours). |
| `MAX_RETENTION_DAYS` | `90` | Maximum team default retention accepted by management services. Minimum is fixed at one day. |

Authentication limits are fixed in code: login `5/5 minutes`, MFA `10/10 minutes`, account-security changes `5/5 minutes`, and public account requests `3/hour`.

## Audio ingestion and generation deadlines

| Variable | Default | Purpose |
| --- | --- | --- |
| `WHOLE_FILE_MAX_UPLOAD_BYTES` | `209715200` | Maximum individual upload size (200 MiB). |
| `LIVE_CHUNK_MAX_UPLOAD_BYTES` | `25165824` | Maximum individual live audio chunk (24 MiB). The browser rolls WAV chunks at 22 MiB and retains transport margin. |
| `WHOLE_FILE_MAX_DURATION_SECONDS` | `14400` | Maximum normalized individual duration (4 hours). |
| `AUDIO_FFPROBE_TIMEOUT_SECONDS` | `15` | Audio duration probe timeout. |
| `AUDIO_FFMPEG_TIMEOUT_SECONDS` | `1800` | Audio normalization timeout. |
| `STT_TRANSCRIPTION_TIMEOUT_SECONDS` | `14400` | Timeout for a synchronous provider transcription call. |
| `LIVE_CHUNK_PROCESSING_STALE_AFTER_SECONDS` | `600` | Age after which a processing live-chunk job may be reconciled as stale. |
| `INGESTION_RESERVATION_VALIDITY_SECONDS` | `900` | Initial provider quota reservation validity for ingestion. |
| `INGESTION_PROVIDER_DEADLINE_SECONDS` | at least `STT_TRANSCRIPTION_TIMEOUT_SECONDS + 300`; default `14700` | Hard provider-attempt deadline. Values below the STT timeout plus five minutes are raised to that minimum. |
| `GENERATION_WAIT_FOR_TRANSCRIPT_TIMEOUT_SECONDS` | `120` | Maximum period a queued generation waits for transcript ingestion before failing. |

The Docker image installs `ffmpeg` and `ffprobe`; both are required for whole-file inspection and normalization.

Application readers reject uploads beyond these limits without building an unbounded in-process buffer. Configure a matching request-body limit at the reverse proxy/CDN as well, because it receives the request before the application.

## Provider rollout controls

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENABLE_GEMINI_ENTERPRISE_PROVIDER` | `true` | When false, hides and rejects new Gemini Enterprise setup. Existing persisted Gemini configs remain available to authorized runtime paths. |
| `CONSULTATION_SPLITTING_ENABLED` | `false` | Deployment gate for the separate-consultation-notes preference, analysis, confirmation, bundled generation, optional bundled verification, and new manual partial-recovery actions. Keep false until the planned evaluation is reviewed. When false, the workspace hides the preference, reports effective consultation splitting as false, and new split routes return `403 consultation_split_disabled` before transcript or batch lookup; the owner preference may still persist for a later enabled rollout. Already durable worker and lifecycle work may finish. |

Google SDK identity is configured through standard Google variables rather than OpenScribe secrets. Do not place credential JSON in `.env`. For the optional Docker ADC override, set `GOOGLE_ADC_HOST_FILE` in the host shell and include `docker-compose.adc.yml`; it mounts one file read-only and sets `GOOGLE_APPLICATION_CREDENTIALS` inside the container. See [docker.md](docker.md) and [gemini-enterprise-setup.md](gemini-enterprise-setup.md).

## Dependency installation

`requirements.txt` pins the runtime `python-multipart`, `idna`, Authlib, Celery, Kombu, and Redis versions and installs the pinned `en_core_web_sm` 3.8.0 wheel directly. Celery 5.6.3, Kombu 5.7.0, and redis-py 6.4.0 are pinned as a compatible Redis transport stack; keep these pins together and run the focused Redis transport integration check when changing them. Authlib handles OAuth/OIDC protocol and JOSE validation; do not replace it with custom token parsing. Do not run a separate `spacy download` command after installing requirements. The Docker smoke workflow runs `pip-audit` against `requirements.txt`.

## Persistent Docker runtime

| Variable | Default | Purpose |
| --- | --- | --- |
| `DOCKER_APP_BIND` | `127.0.0.1` | Host interface on which Compose publishes the web port. |
| `DOCKER_SEED_TEST_ACCOUNTS` | `false` | Seed reusable local accounts during application-container startup. Keep disabled on persistent or shared instances. |
| `CELERY_WORKER_MODE` | `combined` | Container and host development topology: `combined` consumes all three queues in one worker; `isolated` starts separate control, generation, and ingestion workers. |
| `CELERY_WORKER_CONCURRENCY` | `1` | Positive integer concurrency for the combined worker. |
| `CELERY_CONTROL_CONCURRENCY` | `1` | Positive integer concurrency for isolated control work. |
| `CELERY_GENERATION_CONCURRENCY` | `2` | Positive integer concurrency for isolated generation work. |
| `CELERY_INGESTION_CONCURRENCY` | `1` | Positive integer concurrency for isolated ingestion work. |
| `CONTAINER_STARTUP_TIMEOUT_SECONDS` | `90` | Wait for PostgreSQL and Redis before bootstrap. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxy IPs whose forwarded headers Uvicorn accepts. Do not use `*` unless direct origin access is blocked. |

See [docker.md](docker.md) for migration, startup, persistence, backup, and reverse-proxy instructions.

## Local demo bootstrap

The isolated demo Compose file sets these values. They are not normal deployment settings.

| Variable | Demo value | Purpose |
| --- | --- | --- |
| `DEMO_TEAM_NAME` | `OpenScribe Demo Team` | Name of the seeded team. |
| `DEMO_ADMIN_EMAIL` | `admin@openscribe.local` | Fixed system-administrator login. |
| `DEMO_LEADER_EMAIL` | `leader@openscribe.local` | Fixed team-leader login. |
| `DEMO_CLINICIAN_EMAIL` | `clinician@openscribe.local` | Fixed clinician login and owner of the synthetic consultation. |
| `DEMO_PASSWORD` | `OpenScribeLocal27` | Fixed password for all three local accounts. |
| `DEMO_BOOTSTRAP_ENABLED` | `true` | Explicitly permits the demo seed. The demo Compose file sets this only for its one-shot seed service. |
| `DEMO_BOOTSTRAP_MARKER` | `/app/.local/demo/bootstrap-complete` | Optional marker path used by tests or alternate local packaging. The demo Compose file uses the default path in its seed-state volume. |

The seed refuses to run unless `APP_ENV` is local or development and `DEMO_BOOTSTRAP_ENABLED` is true. The demo Compose file supplies both values, so its normal start command needs no extra flags. The seed writes its marker only after accounts, encrypted synthetic content, Presidio redaction, and the example draft succeed. The marker records the seeded team ID. Later starts confirm that the marker belongs to the current PostgreSQL data set, then leave the database unchanged. See [local-demo.md](local-demo.md).

## Host development only

These variables are consumed by `start-dev.sh` and are not application runtime policy:

- `DEV_START_CELERY`
- `DEV_START_BRAVE`
- `DEV_ALLOW_REMOTE_BIND`
- `DEV_FORWARDED_ALLOW_IPS` (defaults to `127.0.0.1`; set an exact proxy address only when the proxy is the sole path to the host server)
- `DEV_ALLOW_REMOTE_SERVICE_EXPOSURE`
- `DEV_RESTART_EXISTING_PROCESSES`
- `DEV_PURGE_CELERY_QUEUE`
- `DEV_SEED_TEST_ACCOUNTS`
- `DEV_TEST_TEAM_NAME`
- `DEV_TEST_ADMIN_EMAIL`, `DEV_TEST_ADMIN_PASSWORD`
- `DEV_TEST_LEADER_EMAIL`, `DEV_TEST_LEADER_PASSWORD`
- `DEV_TEST_USER_EMAIL`, `DEV_TEST_USER_PASSWORD`

`OWASP_LIFECYCLE_*` and `HALLUCINATION_CHECK_DEBUG_UI` are security/testing helpers. Leave them blank or disabled during normal runtime use.

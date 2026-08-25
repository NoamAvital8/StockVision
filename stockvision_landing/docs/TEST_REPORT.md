# StockVision Verification Report

Date: 25 August 2026

Baseline: uncommitted `main` working tree; commit and push require approval

## Automated Verification Results

The complete local suite was rerun against the current uncommitted change set:

```text
python -m pytest -q
695 passed, 9 skipped, 2 warnings in 263.44s (0:04:23)
```

Current affected-feature evidence completed from the repository root:

| Scope | Result |
|---|---|
| `python -m pytest -q tests/test_forum_video_service.py` | 26 passed in 7.41s |
| Focused forum, account-retention, moderation, and migration run | 55 passed, 4 skipped, 1 warning in 34.95s |
| Focused human-verification and abuse-control run | 77 passed |
| Broader authentication/security regression run | 163 passed |

An isolated localhost browser smoke also loaded Cloudflare's official dummy
widget through the real provider script. Without submitting an account, the
widget produced a response token, the page changed its status to the completed
state, the registration button became enabled, and the browser reported no
console warning or error. The checked-in Compose and `.env.example` fallbacks
remain fail-closed; the ignored local `.env` supplies explicit dummy mode for
this localhost-only check. A separate live call through the application service
also received and accepted Cloudflare's official dummy `Siteverify` response;
it created no account and sent no email.

The nine complete-suite skips comprise five PostgreSQL-only concurrency or
migration cases, three opt-in live SMTP cases, and one opt-in live prediction
case. Both warnings are existing `datetime.utcnow()` deprecation warnings in
the saved prediction-status path. The asserted transaction and row invariants
passed.
Docker Compose configuration resolves to exactly the web image, prediction
worker image, and PostgreSQL image, but a current build/start smoke could not
run because the local Docker Desktop Linux engine was stopped.

Previous PostgreSQL evidence remains recorded separately: the then-current
account/forum-retention set passed 19 cases against disposable PostgreSQL 17,
including an intentionally downgraded legacy ownership schema. The new video
schema, retained-reaction migration, and optional ClamAV path still require the
current PostgreSQL/Compose acceptance described below.

## Feature Acceptance Evidence

| Feature / risk | Automated evidence | Result |
|---|---|---|
| Permanent account deletion | Authenticated account page, current-password and exact-username confirmation, user and IP limits, credential/private-record cleanup, immediate old-login rejection, reusable identity, administrator audit-reference nulling, retained anonymous public activity, and final-admin protection | Pass |
| Anonymous support retention | Fresh-schema and legacy migration tests prove nullable `user_id` plus `ON DELETE SET NULL`; deletion retains original report text/time, renders the exact label `משתמש שנמחק`, removes former username/email, and lets admins close/note the report without queuing an impossible notification | Pass |
| Anonymous forum retention | Fresh and legacy schemas retain posts, comments/replies, images/videos, likes and dislikes; nullable SET-NULL ownership removes the old account identity, every relevant template renders `משתמש שנמחק`, and discussion can continue without notifying a missing author | Pass |
| Price rules on any active stock | Route and service tests create a non-watchlist rule | Pass |
| Registration human verification | Visible widget wiring; submit disabled until the success callback; error/expiration/timeout handling; token required before account/email creation; mocked server-side Cloudflare Siteverify; action/hostname binding; official always-pass dummy keys only in explicit test mode; HTTP 400/503 and readiness contracts | Pass |
| One rule per stock/direction and maximum 10 | Service, database-constraint, route conflict and migration tests | Pass |
| Exact Hebrew direction labels | Notification-form rendering test | Pass |
| Email versus installed-web-app choice | Route/service subscription ownership and VAPID readiness tests | Pass |
| Real crossing, no repeated level | Ordered observation, crossing and idempotency tests | Pass |
| Correct BUY classification and ranking | Threshold-relative score tests map every strategy cutoff to 50%; BUY/WAIT derives from `meta_score >= cutoff` despite contradictory saved Booleans; regression reproduces a higher raw WAIT score and verifies the valid BUY ranks above it across list/detail/home/publication paths | Pass |
| Watchlist-only BUY transition | Publication lifecycle and prior-signal-state tests derive BUY from raw score/cutoff and reject repeated state | Pass |
| Removed-stock cleanup and owner notice | Multi-owner event/deletion test plus injected rollback failure | Pass |
| Durable email/Web Push delivery | Completion, retry/backoff, stale claim and expired endpoint tests | Pass |
| Forum posts, nested comments and reactions | Model, route, migration, notification and account-retention tests | Pass |
| Correct forum notification recipient | Direct-post, immediate-parent, self-suppression and unrelated-reply tests | Pass |
| Forum administration | A verified administrator can delete any post or comment, including anonymous content; deleting a non-leaf comment preserves and re-roots its replies; ordinary users remain ownership- and leaf-restricted | Pass |
| Forum abuse/security controls | Authentication, CSRF, durable 10-discussions/24-hours and 10-comments/discussion quotas, independent user/IP attempt limits, shared user/IP reaction limits, malformed-request throttling, deletion resistance, validation, XSS and ownership tests | Pass |
| Forum image upload and pre-submit controls | Real PNG/JPG/JPEG/GIF/WEBP encodings, exact MIME serving, replacement/removal UI wiring, invalid/empty/mismatched/oversized/bomb uploads, and defined storage-failure status tests | Pass |
| Forum MP4 upload and containment | 26 focused cases cover the 1 MiB/30-second H.264 `yuv420p`-family contract, optional AAC, complete decode, stream/dimension/rate/frame/packet limits, quarantine, atomic publication, timeout/resource-bounded helper process, one-image-or-video rule, generated filenames and defined failures | Pass |
| Optional video malware scan | Mock clamd `INSTREAM` tests cover clean, known-signature detection, unavailable/malformed scanner, invalid configuration, required-without-host and readiness behavior. This is known-signature risk reduction and is not represented as proof that a file is virus-free | Pass (mocked) |
| Forum media lifecycle | Only database-referenced generated names are served; post deletion removes media best-effort; startup reconciliation removes stale quarantines and old unreferenced videos after a grace period | Pass |
| Persistent bug-report workflow | Shared SMTP recipient fallback, exact plain-text email content, 10-4,000-character bounds, idempotency, maximum five open reports per user including a PostgreSQL concurrent boundary, owner-only history, XSS/SQL-shaped input, natural-key migration, retained records and defined failures | Pass |
| User support-request deletion | CSRF-protected owner action removes the shared row from both user history and the administrator open table; missing and foreign IDs return the same HTTP 404 and retain data | Pass |
| Administrator report resolution | Open-report table, admin-only closure, optional 1,000-character plain-text resolution note, nullable resolution state/timestamp, missing/repeated closure errors, atomic rollback, and email/Web-Push owner notification | Pass |
| Hebrew browser errors and LTR email entry | Ordinary HTML 404 uses the shared Hebrew error page while preserving status; JSON envelope remains stable; registration email uses LTR direction and the database-aligned 255-character maximum | Pass |
| Israel-local presentation | UTC-at-rest conversion plus Israel-local HTML, ISO and chart-label rendering across support, notifications, forum and stock pages, including daylight-saving boundaries | Pass |
| Real homepage market data | Single coalesced Yahoo batch, allow-listed instruments, date-only trading labels, real indicators/latest-day volume, age-validated model score, source-age checks, TTL cache, partial/unavailable/stale states, and assertions that legacy mock constants never render | Pass |
| Responsive home/support UI | Visitor-only registration CTA, prominent unique-features heading, dynamic market cards, mobile viewport/breakpoints, and layout tests | Pass |
| Legacy database upgrade | Old notification constraints retain the newest direction; support/forum ownership becomes nullable/SET NULL; reaction tables gain surrogate IDs and nullable owners without losing counts; the forum post schema gains optional video plus the single-media invariant | Pass in focused SQLite; current PostgreSQL rerun pending |
| IP and identity rate limiting | Authentication uses IP plus normalized HMAC-pseudonymized email/username keys; authenticated state changes use user plus IP scopes; tests cover address rotation, multiple users behind one address and non-disclosure of raw PII | Pass |
| Trusted proxy policy | Zero trusted hops ignores spoofed `X-Forwarded-For`; configured one/two-hop paths select the expected address; invalid values fail startup instead of silently trusting headers | Pass |
| Three-service boundary | Compose/parser tests assert web, prediction worker, PostgreSQL, one port and one snapshot writer; PyAV remains web-only and optional external ClamAV does not add a fourth required image | Pass |
| Existing auth/email/admin/watchlist/prediction behavior | Complete local regression suite plus affected focused runs | Pass |

## Prior Operational Smoke Evidence

Before the current uncommitted change set, an isolated Compose project was
built and started with its own project name and volume so it could not affect
the normal development stack. These observations remain useful historical
evidence but do not replace a current image build/start after adding PyAV and
forum video handling.

| Check | Observed result |
|---|---|
| PostgreSQL container | Healthy; required public and private tables present |
| Web container | Healthy; `/health/live`, `/status`, `/forum` and manifest respond |
| Bug-report live configuration | Existing PostgreSQL table upgraded in place; shared SMTP and fallback recipient both resolve without exposing values |
| Local browser visual smoke | Isolated app loaded real Yahoo-backed homepage values; 1440 px and 390 px viewports had no horizontal overflow; visible Turnstile appeared above registration submit without solving or submitting it. Current client callback behavior is proven by deterministic tests, not this earlier observation |
| Homepage market-data smoke | Live cards use the configured Yahoo-backed service when available; provider failure renders explicit unavailable/stale states and never invented values |
| Prediction-worker container | Healthy in disabled-provider smoke mode; dedicated role and image |
| Network policy | Backend network is internal; only loopback web port published |
| Web Push configuration | VAPID public/private key pair validates inside the web image |
| Prediction image | Dependency check and bundled two-pair model load succeed with CPU XGBoost runtime |
| Registration email | Verification message arrived at the configured testing mailbox |
| Account recovery email | Forgot-password reset message arrived at the configured testing mailbox |
| Forum MP4 and ClamAV | Not part of this earlier smoke. A current web-image decode and, when selected for deployment, private-scanner acceptance run remain required |

No credential value is included in this report or committed configuration.

## CI Verification Configuration

`.github/workflows/ci.yml` runs the full pytest suite for pushes and pull
requests, then builds and validates all three images. The container job checks
role separation, internal networking, only-web exposure, dependency integrity,
non-root execution, model loading, the Israel timezone database, support-note
and forum-quota schema upgrades, nullable/delete-to-null support and forum
ownership, health/readiness, an enabled official-dummy Turnstile widget without
a provider request, the homepage's explicit offline state without legacy mock
constants,
public/register rendering, and PostgreSQL persistence after database-container
replacement. The ordinary pytest discovery includes the new media, retention,
moderation, CAPTCHA-client and rate-limit cases; dependency checks will also
verify the web-only PyAV installation. ClamAV protocol tests use a controlled
mock daemon and do not add a fourth image. Teardown runs even after failure.

Because this working tree has not been committed or pushed, no CI run is yet
claimed for it. The next approved push must pass the workflow before release.

## Production Acceptance Still Required

- Mobile Web Push on supported phone/browser combinations over trusted HTTPS.
- Sustained/soak and abusive-load tests at the selected infrastructure size.
- Shared rate-limit storage before horizontal web scaling.
- Private, firewalled ClamAV acceptance with current signatures, a known test
  signature, timeout/outage fail-closed behavior, and signature-update
  monitoring. ClamAV cannot establish that a file is virus-free.
- Adversarial media-parser and aggregate upload-storage tests in the target
  Linux container and production storage topology.
- PostgreSQL backup restoration and database failover drills.
- Central monitoring/alert delivery and notification-backlog/provider-outage drills.
- Gated Azure deployment and known-good rollback drill.
- Credential rotation and repository/image/history secret scan before exposure.

These open operational items are treated explicitly in
`StockVision_Risk_Management.docx`; they are not represented as completed
controls.

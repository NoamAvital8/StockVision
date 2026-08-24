# StockVision Verification Report

Date: 24 August 2026

Baseline: local `forum-code` working tree before commit

## Automated result

Command, run from the repository root:

```powershell
python -m pytest -q
```

Result:

```text
630 passed, 8 skipped, 3 warnings in 182.68s (0:03:02)
```

Four skipped cases are explicitly marked opt-in live-service checks. Three more
exercise simultaneous forum/support quota-boundary requests and one verifies a
legacy PostgreSQL forum-author migration; those four are intentionally limited
to the PostgreSQL CI run. The new forum migration case and affected account/
forum set also passed in isolated local PostgreSQL 17 runs.
The current account/forum-retention acceptance set was also rerun against a
separate disposable PostgreSQL 17 container: 19 passed in 35.31s. A deliberately
downgraded legacy PostgreSQL author schema then passed its in-place migration
case separately.
The final affected account/forum/migration/security set passed separately:
94 passed and 2 PostgreSQL-only concurrency cases skipped in 49.66s.
The three warnings are non-failing SQLAlchemy warnings raised while deliberately
exercising duplicate or concurrent forum reactions: two identity-key conflicts
and one zero-row concurrent delete. None changed the asserted database
invariants or route behavior.

## Feature acceptance evidence

| Feature / risk | Automated evidence | Result |
|---|---|---|
| Permanent account deletion | Authenticated account page, current-password and exact-username confirmation, three/hour route limit, credential/private-data/reaction cleanup, immediate old-login rejection, reusable identity, administrator audit-reference nulling, and final-admin protection | Pass |
| Anonymous support retention | Fresh-schema and legacy migration tests prove nullable `user_id` plus `ON DELETE SET NULL`; deletion retains original report text/time, admin UI removes former username/email, and admins can close/note the anonymous report without queuing an impossible notification | Pass |
| Anonymous forum retention | Fresh and legacy schemas use nullable `author_id` plus `ON DELETE SET NULL`; account deletion retains posts, comments/replies and images with a deleted-account label, removes identity/reactions, and permits continued discussion without notifying the missing author | Pass |
| Price rules on any active stock | Route and service tests create a non-watchlist rule | Pass |
| Registration human verification | Visible widget wiring, required token before account/email creation, mocked server-side Cloudflare Siteverify request, action/hostname binding, token/error classification, official-dummy-key guard, HTTP 400/503 contracts and readiness tests | Pass |
| One rule per stock/direction and maximum 10 | Service, database-constraint, route conflict and migration tests | Pass |
| Exact Hebrew direction labels | Notification-form rendering test | Pass |
| Email versus installed-web-app choice | Route/service subscription ownership and VAPID readiness tests | Pass |
| Real crossing, no repeated level | Ordered observation, crossing and idempotency tests | Pass |
| Correct BUY classification and ranking | Threshold-relative score tests map every strategy cutoff to 50%; BUY/WAIT derives from `meta_score >= cutoff` despite contradictory saved Booleans; regression reproduces a higher raw WAIT score and verifies the valid BUY ranks above it across list/detail/home/publication paths | Pass |
| Watchlist-only BUY transition | Publication lifecycle and prior-signal-state tests derive BUY from raw score/cutoff and reject repeated state | Pass |
| Removed-stock cleanup and owner notice | Multi-owner event/deletion test plus injected rollback failure | Pass |
| Durable email/Web Push delivery | Completion, retry/backoff, stale claim and expired endpoint tests | Pass |
| Forum posts, nested comments and likes | Model and route integration tests | Pass |
| Correct forum notification recipient | Direct-post, immediate-parent, self-suppression and unrelated-reply tests | Pass |
| Forum abuse/security controls | Authentication, CSRF fixture, durable 10-discussions/24-hours and 10-comments/discussion quotas, shared reaction limits, malformed-request limits, deletion resistance, concurrent PostgreSQL boundary tests, validation, XSS and ownership tests | Pass |
| Forum image upload and pre-submit controls | Real PNG/JPG/JPEG/GIF/WEBP encodings, exact MIME serving, replacement/removal UI wiring, invalid/empty/mismatched/oversized/bomb uploads, and defined storage-failure status tests | Pass |
| Persistent bug-report workflow | Shared SMTP recipient fallback, exact plain-text email content, 10-4,000-character bounds, idempotency, maximum five open reports per user including a PostgreSQL concurrent boundary, owner-only history, XSS/SQL-shaped input, natural-key migration, retained records and defined failures | Pass |
| User support-request deletion | CSRF-protected owner action removes the shared row from both user history and the administrator open table; missing and foreign IDs return the same HTTP 404 and retain data | Pass |
| Administrator report resolution | Open-report table, admin-only closure, optional 1,000-character plain-text resolution note, nullable resolution state/timestamp, missing/repeated closure errors, atomic rollback, and email/Web-Push owner notification | Pass |
| Hebrew browser errors and LTR email entry | Ordinary HTML 404 uses the shared Hebrew error page while preserving status; JSON envelope remains stable; registration email uses LTR direction and the database-aligned 255-character maximum | Pass |
| Israel-local presentation | UTC-at-rest conversion plus Israel-local HTML, ISO and chart-label rendering across support, notifications, forum and stock pages, including daylight-saving boundaries | Pass |
| Real homepage market data | Single coalesced Yahoo batch, allow-listed instruments, date-only trading labels, real indicators/latest-day volume, age-validated model score, source-age checks, TTL cache, partial/unavailable/stale states, and assertions that legacy mock constants never render | Pass |
| Responsive home/support UI | Visitor-only registration CTA, prominent unique-features heading, dynamic market cards, mobile viewport/breakpoints, and layout tests | Pass |
| Legacy database upgrade | Old notification constraints retain the newest direction; old support and forum-author tables rebuild without row loss and gain nullable delete-to-null ownership | Pass |
| Three-service boundary | Compose/parser tests assert web, prediction worker, PostgreSQL, one port and one snapshot writer | Pass |
| Existing auth/email/admin/watchlist/prediction behavior | Complete regression suite | Pass |

## Operational smoke evidence

An isolated Compose project was built and started with its own project name and
volume so it could not affect the normal development stack.

| Check | Observed result |
|---|---|
| PostgreSQL container | Healthy; required public and private tables present |
| Web container | Healthy; `/health/live`, `/status`, `/forum` and manifest respond |
| Bug-report live configuration | Existing PostgreSQL table upgraded in place; shared SMTP and fallback recipient both resolve without exposing values |
| Local browser visual smoke | Isolated app loaded real Yahoo-backed homepage values; 1440 px and 390 px viewports had no horizontal overflow; visible Turnstile appeared above registration submit without solving or submitting it |
| Homepage market-data smoke | Live cards use the configured Yahoo-backed service when available; provider failure renders explicit unavailable/stale states and never invented values |
| Prediction-worker container | Healthy in disabled-provider smoke mode; dedicated role and image |
| Network policy | Backend network is internal; only loopback web port published |
| Web Push configuration | VAPID public/private key pair validates inside the web image |
| Prediction image | Dependency check and bundled two-pair model load succeed with CPU XGBoost runtime |
| Registration email | Verification message arrived at the configured testing mailbox |
| Account recovery email | Forgot-password reset message arrived at the configured testing mailbox |

No credential value is included in this report or committed configuration.

## CI evidence

`.github/workflows/ci.yml` runs the full pytest suite for pushes and pull
requests, then builds and validates all three images. The container job checks
role separation, internal networking, only-web exposure, dependency integrity,
non-root execution, model loading, the Israel timezone database, support-note
and forum-quota schema upgrades, nullable/delete-to-null support and forum
ownership,
health/readiness, an enabled official-dummy
Turnstile widget without a provider request, the homepage's explicit offline
state without legacy mock constants, public/register rendering, and PostgreSQL
persistence after database-container
replacement. Teardown runs even after failure.

## Production acceptance still required

- Mobile Web Push on supported phone/browser combinations over trusted HTTPS.
- Sustained/soak and abusive-load tests at the selected infrastructure size.
- Shared rate-limit storage before horizontal web scaling.
- PostgreSQL backup restoration and database failover drills.
- Central monitoring/alert delivery and notification-backlog/provider-outage drills.
- Gated Azure deployment and known-good rollback drill.
- Credential rotation and repository/image/history secret scan before exposure.

These open operational items are treated explicitly in
`StockVision_Risk_Management.docx`; they are not represented as completed
controls.

# StockVision Verification Report

Date: 26 August 2026

Baseline: `codex/last-fine-tuning-branch` working tree before the final commit

## Automated Verification Results

The complete local suite was run after the final source changes. The focused
chat result recorded underneath is supporting evidence, not a substitute for
the complete regression result.

```text
python -m pytest -q
Final full regression result: 775 passed, 11 skipped, 0 warnings in 526.59 seconds from 786 collected cases.
```

No test failed and the final execution emitted no warning. The 11 skips are
explicit opt-in or environment-specific checks, including live-provider/SMTP
and PostgreSQL-only paths; none represents a silently failing required test.
After the full run exposed a harmless concurrent-delete ORM warning, the four
reaction mappers were aligned with the routes' documented idempotent toggle
contract. The exact eight-client concurrency case then passed five consecutive
runs without a warning.

Affected-feature evidence table for the current working tree:

| Scope | Result |
|---|---|
| Final forum/proposal positive, negative, isolation, rollback, and rate-limit cases | 22 passed in 55.92s (`test_completion_features.py` and `test_admin_and_symbol_requests.py`) |
| Concurrent same-user post-like stress repetition | 5 consecutive runs passed with 8 simultaneous clients each and no warning |
| `python -m pytest -q tests/test_forum_video_service.py` | 26 passed in 7.41s |
| Focused human-verification and abuse-control run | 77 passed |
| Broader authentication/security regression run | 163 passed |
| Final focused private-chat routes, polling, media, notification, read-race and quota-boundary run | 57 passed, 2 skipped in 31.11s; both skipped cases require `TEST_DATABASE_URL` for their PostgreSQL-only lock and concurrent-boundary assertions, which were then exercised directly in Compose |
| Continuous-deployment and container-architecture checks | Included in the successful full suite; production Compose is also parsed separately before submission |

An isolated localhost browser smoke also loaded Cloudflare's official dummy
widget through the real provider script. Without submitting an account, the
widget produced a response token, the page changed its status to the completed
state, the registration button became enabled, and the browser reported no
console warning or error. The checked-in Compose and `.env.example` fallbacks
remain fail-closed; the ignored local `.env` supplies explicit dummy mode for
this localhost-only check. A separate live call through the application service
also received and accepted Cloudflare's official dummy `Siteverify` response;
it created no account and sent no email.

The chat-enabled Compose build resolved to exactly the web image,
prediction-worker image, and PostgreSQL image, and all three services reached
healthy state. An authenticated two-account browser smoke against that
PostgreSQL stack sent and persisted a direct message, raised the recipient's
generic unread badge, displayed the stored history without a page refresh, and
cleared unread state after the recipient opened the conversation. Desktop and
390-by-844 phone viewports had no horizontal overflow, and the browser console
reported no warning or error.

The current direct-message write and read-acknowledgement paths therefore ran
against PostgreSQL 17, including the production `FOR UPDATE` query shape. The
focused local run used SQLite and skipped its two PostgreSQL-only runtime
cases; CI sets `TEST_DATABASE_URL` and runs both deterministic cases against its
ephemeral PostgreSQL service. Older account/forum migration evidence remains
recorded separately and does not stand in for the current chat checks.

## Feature Acceptance Evidence

| Feature / risk | Automated evidence | Result |
|---|---|---|
| Permanent account deletion | Authenticated account page, current-password and exact-username confirmation, user and IP limits, credential/private-record cleanup, immediate old-login rejection, reusable identity, administrator audit-reference nulling, retained anonymous public activity, final-admin protection, and cascade deletion of private conversations/messages/chat media/chat events when either participant leaves. Recipient deletion may retain only a surviving sender/time quota row with no recipient, body, media or message reference | Pass (focused regression) |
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
| Forum posts, nested comments and reactions | Model, route, migration, notification and account-retention tests, including comment/reply image XOR video, visible reactor identities, exact received/given rollups, live durable reaction events, and safe cold-start content | Pass |
| Correct forum notification recipient | Direct-post, immediate-parent, self-suppression and unrelated-reply tests | Pass |
| Live reaction notification feed | Authenticated cursor validation, owner isolation, bounded newest-first bootstrap, incremental polling, no-overlap/backoff client behavior, self suppression, Web-Push-only delivery when subscribed, and notification-write rollback | Pass |
| Personal forum activity | Exact database-counted own-post/comment and received/given like/dislike totals with latest contribution history; private authenticated route | Pass |
| Safe cold-start forum | Empty non-test runtime receives three deterministic demonstration profiles plus posts/comments/reactions; profiles use `.invalid` email, unusable passwords and unverified status, and repeated startup is idempotent | Pass |
| Forum administration | A verified administrator can delete any post or comment, including anonymous content; deleting a non-leaf comment preserves and re-roots its replies; ordinary users remain ownership- and leaf-restricted | Pass |
| Forum abuse/security controls | Authentication, CSRF, durable 10-discussions/24-hours and 10-comments/discussion quotas, independent user/IP attempt limits, shared user/IP reaction limits, malformed-request throttling, deletion resistance, validation, XSS and ownership tests | Pass |
| Forum image upload and pre-submit controls | Post/comment/reply PNG/JPG/JPEG/GIF/WEBP encodings, exact MIME serving, replacement/removal UI wiring, invalid/empty/mismatched/oversized/bomb uploads, image-XOR-video enforcement, and defined storage-failure status tests | Pass |
| Forum MP4 upload and containment | 26 focused cases cover the 1 MiB/30-second H.264 `yuv420p`-family contract, optional AAC, complete decode, stream/dimension/rate/frame/packet limits, quarantine, atomic publication, timeout/resource-bounded helper process, one-image-or-video rule, generated filenames and defined failures | Pass |
| Optional video malware scan | Mock clamd `INSTREAM` tests cover clean, known-signature detection, unavailable/malformed scanner, invalid configuration, required-without-host and readiness behavior. This is known-signature risk reduction and is not represented as proof that a file is virus-free | Pass (mocked) |
| Forum media lifecycle | Only post- or comment-referenced generated names are served; comment deletion and post cascades remove their media best-effort; startup reconciliation removes stale quarantines and old unreferenced videos after a grace period | Pass |
| Private direct-message authorization and history | One canonical conversation per pair; sender/receiver-only HTML, JSON history, unread/read state and media; administrator status grants no bypass; persistent ordered history with 50-message initial/before-ID pages and up to 100 after-ID results; self/unrelated/anonymous/forged or over-32-bit ID paths disclose nothing | Pass (focused regression and PostgreSQL browser smoke) |
| Live chat feedback and notification | Active conversation polls incrementally about every two seconds after the latest ID without refresh, overlapping requests or duplicate display; hidden/offline states pause or back off; visible non-chat pages poll generic unread state about every 15 seconds, update the badge and show an in-page notice when the newest unread message ID advances even if the count stays flat, or when unread count rises after SQLite safely reuses a cascaded message ID; sidebar markers retain numeric state behind `99+`; a visible-ID boundary prevents an empty-snapshot read race; one committed message creates an idempotent Web-Push-only event for a subscribed recipient without body text or email fallback, while history remains available when Push is unavailable | Pass (focused regression and PostgreSQL browser smoke) |
| Direct-message content and media | Required non-whitespace 1-2,000-character escaped body; one optional static image XOR MP4; 1 MiB per attachment; image content/pixel checks, animated-image rejection, malformed/truncated-image parser failure mapping and Unicode filename coverage; 30-second H.264/AAC bounded full decode, quarantine and optional ClamAV scan; random names and participant-only no-store serving; defined 400/404/409/413/415/422/429/503 paths and failure cleanup | Pass (focused regression) |
| Direct-message abuse and retry controls | Base send limits are 30/minute and 100/hour per user plus 150/minute and 500/hour per IP; attachment attempts are additionally limited to 10/hour per user and 50/hour per IP; a cheap quota precheck precedes media parsing/scanning; PostgreSQL row locking serializes the canonical conversation and authoritative durable 200-successful-sends/user/rolling-24-hour ledger; deletion/restart resistance and a 36-character sender retry token prevent quota or message/Push duplication; private SQL values are not copied to error logs; a two-connection PostgreSQL test races the 200th and 201st attempts | Pass (focused regression; PostgreSQL lock path exercised in Compose, concurrent boundary runs when `TEST_DATABASE_URL` is PostgreSQL) |
| Persistent bug-report workflow | Shared SMTP recipient fallback, exact plain-text email content, 10-4,000-character bounds, idempotency, maximum five open reports per user including a PostgreSQL concurrent boundary, owner-only history, XSS/SQL-shaped input, natural-key migration, retained records and defined failures | Pass |
| User support-request deletion | CSRF-protected owner action removes the shared row from both user history and the administrator open table; missing and foreign IDs return the same HTTP 404 and retain data | Pass |
| Administrator report resolution | Open-report table, admin-only closure, optional 1,000-character plain-text resolution note, nullable resolution state/timestamp, missing/repeated closure errors, atomic rollback, and email/Web-Push owner notification | Pass |
| Hebrew browser errors and LTR email entry | Ordinary HTML 404 uses the shared Hebrew error page while preserving status; JSON envelope remains stable; registration email uses LTR direction and the database-aligned 255-character maximum | Pass |
| Israel-local presentation | UTC-at-rest conversion plus Israel-local HTML, ISO and chart-label rendering across support, notifications, forum and stock pages, including daylight-saving boundaries | Pass |
| Real homepage market data | Single coalesced Yahoo batch, allow-listed instruments, date-only trading labels, real indicators/latest-day volume, age-validated model score, source-age checks, TTL cache, partial/unavailable/stale states, and assertions that legacy mock constants never render | Pass |
| Market/news overview | Reuses the cached real index/Bitcoin/VIX snapshot and independently normalizes bounded Yahoo headlines; only credential-free absolute HTTPS links survive and provider failure renders stale-real or explicit unavailable state without fake news | Pass |
| Persistent preferences | Authenticated dark/light/system theme and live-forum-notification opt-out persist per user; malformed enum, checkbox, file, database-failure and user/IP rate-limit paths return defined HTTP outcomes without partial writes | Pass |
| Symbol-request decision history | Pending/approved/rejected states, bounded administrator rejection reason, timestamps, request history, duplicate-pending conflict and rejected-request resubmission are preserved instead of deleting the request | Pass |
| Responsive home/support UI | Visitor-only registration CTA, prominent unique-features heading, dynamic market cards, mobile viewport/breakpoints, and layout tests | Pass |
| Legacy database upgrade | Old notification constraints retain the newest direction; support/forum ownership becomes nullable/SET NULL; reaction tables gain surrogate IDs and nullable owners without losing counts; posts and comments gain optional media plus single-media invariants; symbol requests gain durable decision state/reason/timestamps; chat adds canonical participant pairs, bounded messages, unread indexes, a send ledger and cascading private ownership | Pass locally; current schema also bootstrapped successfully on PostgreSQL Compose |
| IP and identity rate limiting | Authentication uses IP plus normalized HMAC-pseudonymized email/username keys; authenticated forum/chat state changes use user plus IP scopes; base chat sends use 30/minute and 100/hour per user plus 150/minute and 500/hour per IP, attachments add 10/hour per user and 50/hour per IP, and polling has separate higher read budgets; tests cover address rotation, multiple users behind one address and non-disclosure of raw PII | Pass (focused regression) |
| Trusted proxy policy | Zero trusted hops ignores spoofed `X-Forwarded-For`; configured one/two-hop paths select the expected address; invalid values fail startup instead of silently trusting headers | Pass |
| Three-service boundary | Compose/parser tests assert web, prediction worker, PostgreSQL, one port and one snapshot writer; PyAV remains web-only and optional external ClamAV does not add a fourth required image | Pass |
| Existing auth/email/admin/watchlist/prediction behavior | Complete local regression suite plus affected focused runs | Pass |

## Operational Smoke Evidence

The chat-enabled Compose stack was built with the normal three-image boundary.
The private-chat row below is current. Other rows include earlier operational
evidence that remains valid but does not replace the production-only acceptance
work listed at the end of this report.

| Check | Observed result |
|---|---|
| PostgreSQL container | Healthy; required public and private tables present |
| Web container | Healthy in the chat-enabled build; `/health/live`, `/status`, `/forum` and manifest respond |
| Bug-report live configuration | Existing PostgreSQL table upgraded in place; shared SMTP and fallback recipient both resolve without exposing values |
| Local browser visual smoke | A chat sender and recipient used the real local PostgreSQL-backed web app. Delivery, generic unread badge, persisted history and read acknowledgement worked; normal desktop and 390-by-844 phone views had no horizontal overflow, warning or console error. An earlier isolated check also loaded real Yahoo-backed homepage values and the visible Turnstile widget |
| Homepage market-data smoke | Live cards use the configured Yahoo-backed service when available; provider failure renders explicit unavailable/stale states and never invented values |
| Prediction-worker container | Healthy in disabled-provider smoke mode; dedicated role and image |
| Network policy | Backend network is internal; only loopback web port published |
| Web Push configuration | VAPID public/private key pair validates inside the web image |
| Prediction image | Dependency check and bundled two-pair model load succeed with CPU XGBoost runtime |
| Registration email | Verification message arrived at the configured testing mailbox |
| Account recovery email | Forgot-password reset message arrived at the configured testing mailbox |
| Forum MP4 and ClamAV | Not part of this earlier smoke. A current web-image decode and, when selected for deployment, private-scanner acceptance run remain required |
| Private chat | Current two-account PostgreSQL smoke verified authenticated send, persistence, incremental display, unread badge and read acknowledgement without printing message content. Participant-only authorization, media, Push-event privacy and account-deletion cleanup are covered by focused deterministic tests |

No credential value is included in this report or committed configuration.

## CI Verification Configuration

`.github/workflows/ci.yml` runs the full pytest suite for pushes and pull
requests, then builds and validates all three images. The container job checks
role separation, internal networking, only-web exposure, dependency integrity,
non-root execution, model loading, the Israel timezone database, support-note
and forum-quota schema upgrades, nullable/delete-to-null support and forum
ownership, private chat conversation/message/send-ledger constraints,
health/readiness, an enabled official-dummy Turnstile widget without a provider
request, the homepage's explicit offline state without legacy mock constants,
public/register rendering, and PostgreSQL persistence after database-container
replacement. Ordinary pytest discovery must include private-chat privacy,
polling, media, account-deletion, notification and rate-limit cases in addition
to the existing media, retention, moderation and CAPTCHA coverage. Polling uses
browser `fetch`, Flask and the existing Pillow/PyAV/Web Push stack. The existing
Yahoo Finance dependency is now consistently bounded as `yfinance>=0.2.54,<2`
in all three requirement manifests because it serves both historical market
data and the proposal's headline search; no additional package was introduced.
ClamAV protocol tests use a controlled mock daemon and do not add a fourth
image. Teardown runs even after failure.

The workflow now also defines a protected `main`-only Azure VM CD job that
depends on both test and container jobs and remains skipped until
`AZURE_VM_DEPLOY_ENABLED=true`. It rebuilds the exact tested revision into two
GHCR images, deploys their content-addressed registry digests, uses a pinned
SSH host key, and runs the image-only
three-service production bundle. The VM script serializes deployments, verifies
mode-600 runtime configuration, takes a pre-deploy PostgreSQL custom dump,
waits for service health, verifies `/status` readiness, records the SHA only on
success, preserves every named volume, and restores the previous recorded
application digests on an unhealthy update. `tests/test_continuous_deployment.py`
and the CI production-Compose parsing step cover those repository-level
invariants. No Azure execution is claimed until the protected environment and
VM are configured and the gate is deliberately enabled.

Because this report is generated before the final commit and push, no remote CI
run is claimed for this branch yet. The pushed branch must pass the workflow
before release.

## Production Acceptance Still Required

- Mobile Web Push on supported phone/browser combinations over trusted HTTPS.
- Sustained/soak and abusive-load tests at the selected infrastructure size.
- Shared rate-limit storage before horizontal web scaling.
- Private, firewalled ClamAV acceptance with current signatures, a known test
  signature, timeout/outage fail-closed behavior, and signature-update
  monitoring. ClamAV cannot establish that a file is virus-free.
- Adversarial media-parser and aggregate upload-storage tests in the target
  Linux container and production storage topology.
- Sustained active-chat and global-unread polling at the intended users/tabs,
  including shared-limit behavior, query plans, bandwidth/backoff, unread
  latency, notification backlog and private-attachment capacity.
- Real two-device chat/Web Push acceptance over trusted HTTPS, including
  offline recovery, duplicate/retry suppression, read state and notification
  privacy.
- PostgreSQL backup restoration and database failover drills.
- Central monitoring/alert delivery and notification-backlog/provider-outage drills.
- Real-Azure acceptance of the checked-in gated deployment, trusted TLS,
  deliberately failed release and known-good rollback drill.
- Credential rotation and repository/image/history secret scan before exposure.

These open operational items are treated explicitly in
`StockVision_Risk_Management.docx`; they are not represented as completed
controls.

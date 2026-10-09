# StockVision Verification Report

Date: 9 October 2026

Baseline: deployed release `112be72fbfd0bcbca2daa4d71a53f933eea45e06`; successful GitHub Actions run `33520505554`; current post-release test-audit working tree

## Remediation Verification Results

Focused remediation checks were run on 28 August 2026:

```text
python -m pytest -q tests/test_classifier_api.py tests/test_error_handling.py tests/test_health_endpoints.py tests/test_notification_dispatcher.py tests/test_container_architecture.py
49 passed in 10.71s
```

The local Docker/PostgreSQL stack was rebuilt with
`docker compose up --build -d --wait` and all three containers reached healthy
state. Live HTTP checks confirmed `/status` returned 200 while PostgreSQL was
available, a normal PNG classifier upload returned 200, and the prior abusive
9000x9000, 10000x10000, 50000x1 and 1x50000 PNG classifier uploads now return
HTTP 413. Stopping PostgreSQL produced a controlled `/status` HTTP 503 and the
stack recovered to `/status` HTTP 200 after the database restarted.

The first `/status` probe after stopping PostgreSQL still took about 3.3
seconds in Docker because the stopped service name is resolved by Docker's
internal DNS before the Postgres client timeout can apply. The checked-in
`DB_CONNECT_TIMEOUT_SECONDS=2` setting prevents longer TCP connection hangs,
but it does not remove Docker's resolver floor for a stopped service name.

Fresh prediction-worker logs no longer show the yfinance TzCache directory
warning after the writable `/app/yfinance-cache` configuration. The remaining
worker startup warning is the pre-existing `SECRET_KEY` warning for the
prediction role.

## Automated Verification Results

The complete local suite was run after the final source changes. The focused
chat result recorded underneath is supporting evidence, not a substitute for
the complete regression result.

```text
python -m pytest -q
Final full regression result: 865 passed, 8 skipped, 0 warnings in 290.20 seconds from 873 collected cases.
```

No test failed and no warning was emitted. The eight local skips are exactly
seven PostgreSQL-only locking, concurrency, or migration cases plus one real
Yahoo/model inference case. GitHub Actions run `33520505554` supplied
PostgreSQL and passed all seven database-specific cases; that release run
completed 867 cases with four skips and one SQLAlchemy identity-map warning.
Three of those four skips were credential-dependent SMTP cases that have now
been removed from the submitted collection because they could not run on an
arbitrary clone. The one retained provider case was executed separately and
passed as recorded below. No skipped case is represented as a pass.

Affected-feature evidence table for the current working tree:

| Scope | Result |
|---|---|
| API-key messaging and temporary self-chat | 6 focused cases passed, covering one digest-only active key, one-time display, rotation/revocation, bearer authentication, text sends to another user and self, exact idempotent retry, invalid requests, self-only permanent deletion, seven-day expiry for new messages only, physical cleanup, retained content-free quota timestamps, and an in-place legacy SQLite migration |
| Forum video/scanner service | 27 cases passed within the combined media regression |
| Dedicated comment/reply media and health regression | 65 passed in 37.62s |
| Reaction pages, chat-demo cold seed, and container wiring | 25 passed in 11.52s; real browser checks also covered owner links, post/comment lists, deleted-user display, desktop layout, 390×844 layout, and a clean console |
| Focused forum, account-retention, moderation, and migration run | Historical focused run: 55 passed, 4 skipped; the concurrent-reaction advisory is now handled by the concurrency-aware mapping and guarded as an error, and the current full suite is warning-free |
| Focused human-verification and abuse-control run | 77 passed |
| Broader authentication/security regression run | 163 passed |
| Final focused private-chat routes, polling, media, notification, read-race and quota-boundary run | 57 passed, 2 skipped in 31.11s; both skipped cases require `TEST_DATABASE_URL` for their PostgreSQL-only lock and concurrent-boundary assertions, which were then exercised directly in Compose |
| Continuous-deployment and container-architecture checks | 12 passed; production Compose also parsed successfully in strict production mode |
| Administrator stock-request rejection | 10 focused administration/request cases passed; the `מחק` action, grouped deletion, no-activation invariant, non-admin denial, and repeated/missing HTTP 404 path are covered |
| Dynamic approved-stock prediction | 161 affected admin, symbol, stock, notification and prediction cases passed with 2 explicit environment skips. New focused cases prove the prediction role reads post-startup catalog changes, rebuilds warm state before the next scan, includes the approved symbol in inference with startup fallback, prunes removed-symbol scores, and retains the last good set during a database read failure |
| Real Yahoo/model prediction | `RUN_LIVE_PREDICTION_TEST=1 python -m pytest -q tests/test_live_prediction_service.py::test_two_symbol_live_prediction_cycle` completed with 1 passed in 16.15s. It downloaded live data, loaded both saved model pairs, predicted AAPL and MSFT, and produced no non-finite feature fills |
| Test portability audit | Three private-credential SMTP pytest cases were removed rather than left permanently skipped. Deterministic email tests still cover construction, verification/reset lifecycle, dispatch, failure recovery, cooldown and queues; every deployment separately requires a real self-addressed SMTP acceptance before recording the release |
| Verification-email recovery and deployment gate | 54 focused account-email, recovery, deployment, dispatcher, and health cases passed; failed delivery releases its exact token/cooldown reservation, immediate retry succeeds, CLI success/failure is sanitized, and deployment runs the real SMTP command before recording release state |
| Verification resend and scrollable navigation | 37 focused recovery, dispatcher, and responsive-navigation cases passed. Verified accounts create no token or email and receive explicit generic guidance; full/stopped queues return HTTP 503; a 1366x560 administrator browser showed a 465 px internally scrollable menu containing 593 px of options and reached logout at the maximum scroll position |

An isolated localhost browser smoke also loaded Cloudflare's official dummy
widget through the real provider script. Without submitting an account, the
widget produced a response token, the page changed its status to the completed
state, the registration button became enabled, and the browser reported no
console warning or error. The checked-in Compose and `.env.example` fallbacks
remain fail-closed; the ignored local `.env` supplies explicit dummy mode for
this localhost-only check. A separate live call through the application service
also received and accepted Cloudflare's official dummy `Siteverify` response;
it created no account and sent no email.

An isolated local administrator browser additionally exercised the authenticated
hamburger menu at 1366x560. The panel stayed within the 560 px viewport,
reported `overflow-y: auto` and a stable scrollbar gutter, and scrolled from
zero to its 128 px maximum so the final logout button became visible.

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
| API-key messaging and self-chat retention | One active key per verified account with digest-only persistence and once-only reveal; immediate rotation/revocation; bearer-authenticated text-only sends reuse chat validation, idempotency, per-key/IP limits and the durable account quota; self-messages are read immediately and create no Push event; temporary mode affects only new rows, hides them at exactly seven days and physically removes them plus media on the five-minute cleanup cycle; individual/clear-all deletion is self-only and retains no body or media | Pass (focused and full regression) |
| Permanent account deletion | Authenticated account page, current-password and exact-username confirmation, user and IP limits, credential/private-record cleanup, immediate old-login rejection, reusable identity, administrator audit-reference nulling, retained anonymous public activity, final-admin protection, and cascade deletion of private conversations/messages/chat media/chat events when either participant leaves. Recipient deletion may retain only a surviving sender/time quota row with no recipient, body, media or message reference | Pass (focused regression) |
| Anonymous support retention | Fresh-schema and legacy migration tests prove nullable `user_id` plus `ON DELETE SET NULL`; deletion retains original report text/time, renders the exact label `משתמש שנמחק`, removes former username/email, and lets admins close/note the report without queuing an impossible notification | Pass |
| Anonymous forum retention | Fresh and legacy schemas retain posts, comments/replies, images/videos, likes and dislikes; nullable SET-NULL ownership removes the old account identity, every relevant template renders `משתמש שנמחק`, and discussion can continue without notifying a missing author | Pass |
| Price rules on any active stock | Route and service tests create a non-watchlist rule; crossing tests prove the active rule row is deleted atomically after its durable event/outbox is created, notification history remains, and later observations cannot create another event without a new rule | Pass |
| Registration human verification | Visible widget wiring; submit disabled until the success callback; error/expiration/timeout handling; token required before account/email creation; mocked server-side Cloudflare Siteverify; action/hostname binding; official always-pass dummy keys only in explicit test mode; HTTP 400/503 and readiness contracts | Pass |
| One rule per stock/direction and maximum 10 | Service, database-constraint, route conflict and migration tests | Pass |
| Exact Hebrew direction labels | Notification-form rendering test | Pass |
| Email versus installed-web-app choice | Route/service subscription ownership and VAPID readiness tests | Pass |
| Real crossing, no repeated level | Ordered observation, crossing and idempotency tests | Pass |
| Correct BUY classification and ranking | Threshold-relative score tests map every strategy cutoff to 50%; BUY/WAIT derives from `meta_score >= cutoff` despite contradictory saved Booleans; regression reproduces a higher raw WAIT score and verifies the valid BUY ranks above it across list/detail/home/publication paths | Pass |
| Newly approved-stock model coverage | The prediction role receives a fresh database-backed active-symbol source at each five-minute boundary. Tests activate a symbol after application startup, prove it triggers exactly one warm-state rebuild and reaches inference with the warmup fallback, then prove unchanged scans avoid rewarming. Deactivated symbols are removed from the persisted snapshot and transient catalog read failures retain the last known-good set | Pass (focused regression) |
| Watchlist-only BUY transition | Publication lifecycle and prior-signal-state tests derive BUY from raw score/cutoff and reject repeated state | Pass |
| Removed-stock cleanup and owner notice | Multi-owner event/deletion test plus injected rollback failure | Pass |
| Durable email/Web Push delivery | Completion, retry/backoff, stale claim and expired endpoint tests | Pass |
| Verification-email failure recovery | A rejected SMTP attempt removes the unusable token and only its matching cooldown reservation; an immediate second request creates and delivers one new token, while successful/repeated requests retain the five-minute generic anti-enumeration response. Verified-account resends produce no token/message and show explicit generic guidance; bounded-queue rejection returns visible HTTP 503 feedback instead of false success | Pass (focused regression) |
| Forum posts, nested comments and reactions | Model, route, migration, notification and account-retention tests | Pass |
| Personal reaction-detail pages | Own-post/comment counts are clickable in both the personal area and ordinary forum view. All four post/comment × like/dislike combinations prove that an added reactor appears, a toggled-off reactor disappears, and permanent account deletion retains the row under the exact label `משתמש שנמחק`; anonymous access redirects and another author or invalid path receives HTTP 404 without identity disclosure | Pass (focused regression) |
| Opt-in chat demonstration users | Explicit startup configuration with a normal-policy password creates exactly two verified accounts without a checked-in password; repeated startup is idempotent, both accounts log in and exchange/read a real private message, while missing/weak passwords, partial/conflicting identities and database failure are rejected without partial rows | Pass (focused regression) |
| Correct forum notification recipient | Direct-post, immediate-parent, self-suppression and unrelated-reply tests | Pass |
| Forum administration | A verified administrator can delete any post or comment, including anonymous content; deleting a non-leaf comment preserves and re-roots its replies; ordinary users remain ownership- and leaf-restricted | Pass |
| Forum abuse/security controls | Authentication, CSRF, durable 10-discussions/24-hours and 10-comments/discussion quotas, independent user/IP attempt limits, shared user/IP reaction limits, malformed-request throttling, deletion resistance, validation, XSS and ownership tests | Pass |
| Forum image upload and pre-submit controls | Posts, comments and replies accept one optional image XOR video. Real PNG/JPG/JPEG/GIF/WEBP encodings, exact MIME serving, invalid/empty/mismatched/executable-disguised/oversized/bomb uploads, and defined 400/413/415/422/503 failure paths are covered | Pass |
| Forum MP4 upload and containment | 26 focused cases cover the 1 MiB/30-second H.264 `yuv420p`-family contract, optional AAC, complete decode, stream/dimension/rate/frame/packet limits, quarantine, atomic publication, timeout/resource-bounded helper process, one-image-or-video rule, generated filenames and defined failures | Pass |
| Optional forum-media malware scan | Mock clamd `INSTREAM` tests cover clean post/comment images and videos, known-signature detection, unavailable/malformed scanner, invalid configuration, required-without-host and readiness behavior. This is known-signature risk reduction and is not represented as proof that a file is virus-free | Pass (mocked) |
| Forum media lifecycle | Only database-referenced generated names are served; comment deletion and post-cascade deletion remove media best-effort; startup reconciliation removes stale quarantines and old unreferenced post/comment videos after a grace period | Pass |
| Private direct-message authorization and history | One canonical conversation per pair; sender/receiver-only HTML, JSON history, unread/read state and media; administrator status grants no bypass; persistent ordered history with 50-message initial/before-ID pages and up to 100 after-ID results; self/unrelated/anonymous/forged or over-32-bit ID paths disclose nothing | Pass (focused regression and PostgreSQL browser smoke) |
| Live chat feedback and notification | Active conversation polls incrementally about every two seconds after the latest ID without refresh, overlapping requests or duplicate display; hidden/offline states pause or back off; visible non-chat pages poll generic unread state about every 15 seconds, update the badge and show an in-page notice when the newest unread message ID advances even if the count stays flat, or when unread count rises after SQLite safely reuses a cascaded message ID; sidebar markers retain numeric state behind `99+`; a visible-ID boundary prevents an empty-snapshot read race; one committed message creates an idempotent Web-Push-only event for a subscribed recipient without body text or email fallback, while history remains available when Push is unavailable | Pass (focused regression and PostgreSQL browser smoke) |
| Direct-message content and media | Required non-whitespace 1-2,000-character escaped body; one optional static image XOR MP4; 1 MiB per attachment; image content/pixel checks, animated-image rejection, malformed/truncated-image parser failure mapping and Unicode filename coverage; 30-second H.264/AAC bounded full decode, quarantine and optional ClamAV scan; random names and participant-only no-store serving; defined 400/404/409/413/415/422/429/503 paths and failure cleanup | Pass (focused regression) |
| Direct-message abuse and retry controls | Base send limits are 30/minute and 100/hour per user plus 150/minute and 500/hour per IP; attachment attempts are additionally limited to 10/hour per user and 50/hour per IP; a cheap quota precheck precedes media parsing/scanning; PostgreSQL row locking serializes the canonical conversation and authoritative durable 200-successful-sends/user/rolling-24-hour ledger; deletion/restart resistance and a 36-character sender retry token prevent quota or message/Push duplication; private SQL values are not copied to error logs; a two-connection PostgreSQL test races the 200th and 201st attempts | Pass (focused regression; PostgreSQL lock path exercised in Compose, concurrent boundary runs when `TEST_DATABASE_URL` is PostgreSQL) |
| Persistent bug-report workflow | A dedicated authenticated full-page form replaces the clipped sidebar control; shared SMTP recipient fallback, exact plain-text email content, 10-4,000-character bounds, idempotency, maximum five open reports per user including a PostgreSQL concurrent boundary, owner-only history, XSS/SQL-shaped input, natural-key migration, retained records and defined failures | Pass |
| User support-request deletion | CSRF-protected owner action removes the shared row from both user history and the administrator open table; missing and foreign IDs return the same HTTP 404 and retain data | Pass |
| Administrator report resolution | Open-report table, admin-only closure, optional 1,000-character plain-text resolution note, nullable resolution state/timestamp, missing/repeated closure errors, atomic rollback, and email/Web-Push owner notification | Pass |
| Administrator stock-request rejection | A CSRF-protected `מחק` action deletes every pending row in the selected symbol group without activating the symbol. Rendering, grouped deletion, user-slot release, admin-only authorization, and repeated/missing HTTP 404 behavior are covered | Pass (10 focused administration/request cases) |
| Hebrew browser errors and LTR email entry | Ordinary HTML 404 uses the shared Hebrew error page while preserving status; JSON envelope remains stable; registration email uses LTR direction and the database-aligned 255-character maximum | Pass |
| Israel-local presentation | UTC-at-rest conversion plus Israel-local HTML, ISO and chart-label rendering across support, notifications, forum and stock pages, including daylight-saving boundaries | Pass |
| Real homepage market data | Single coalesced Yahoo batch, allow-listed instruments, date-only trading labels, real indicators/latest-day volume, age-validated model score, source-age checks, TTL cache, partial/unavailable/stale states, and assertions that legacy mock constants never render | Pass |
| Responsive home/support UI | Visitor-only registration CTA, centered signed-out home tab with right-side login/register actions, signed-in hamburger navigation without the how-it-works tab and with a red account-deletion entry, viewport-height-limited internal menu scrolling with visible scrollbar/keyboard/touch support, prominent unique-features heading, dynamic market cards, standalone-title news-only `חדשות` page, mobile viewport/breakpoints, and layout tests | Pass (including 1366x560 administrator browser smoke) |
| TA image-classifier API | Exact checklist coverage for valid PNG/JPEG response shape/score range, success/failure counters, text disguised as upload, empty file, wrong file field, invalid declared MIME, real GIF bytes disguised as PNG, malformed images, and excessive pixel/side-length geometry including 9000x9000, 10000x10000, 50000x1 and 1x50000 PNG files | Pass (focused regression) |
| Legacy database upgrade | Old notification constraints retain the newest direction; support/forum ownership becomes nullable/SET NULL; reaction tables gain surrogate IDs and nullable owners without losing counts; forum posts and comments gain optional image/video columns plus single-media invariants; chat adds canonical participant pairs, bounded messages, unread indexes, a send ledger and cascading private ownership | Pass locally; current schema also bootstrapped successfully on PostgreSQL Compose |
| IP and identity rate limiting | Authentication uses IP plus normalized HMAC-pseudonymized email/username keys; authenticated forum/chat state changes use user plus IP scopes; base chat sends use 30/minute and 100/hour per user plus 150/minute and 500/hour per IP, attachments add 10/hour per user and 50/hour per IP, and polling has separate higher read budgets; tests cover address rotation, multiple users behind one address and non-disclosure of raw PII | Pass (focused regression) |
| Trusted proxy policy | Zero trusted hops ignores spoofed `X-Forwarded-For`; configured one/two-hop paths select the expected address; invalid values fail startup instead of silently trusting headers | Pass |
| Database outage handling | PostgreSQL connections use bounded connect timeout and pre-ping; request-time database connectivity loss returns controlled HTTP 503 JSON/HTML with `Retry-After`; notification dispatcher logs one expected outage warning and one recovery message instead of repeated tracebacks | Pass (focused regression; live Docker/PostgreSQL recheck returned controlled `/status` 503 and recovered to 200) |
| Three-service boundary | Compose/parser tests assert web, prediction worker, PostgreSQL, DB timeout environment, yfinance cache location, one port and one snapshot writer; PyAV remains web-only and optional external ClamAV does not add a fourth required image | Pass |
| Existing auth/email/admin/watchlist/prediction behavior | Complete local regression suite plus affected focused runs | Pass |

## Operational Smoke Evidence

The chat-enabled Compose stack was built with the normal three-image boundary.
Local smoke evidence remains valid and is supplemented by the current production
release checks listed below.

| Check | Observed result |
|---|---|
| PostgreSQL container | Healthy; required public and private tables present |
| Web container | Healthy in the chat-enabled build; `/health/live`, `/status`, `/forum` and manifest respond |
| Bug-report live configuration | Existing PostgreSQL table upgraded in place; shared SMTP and fallback recipient both resolve without exposing values |
| Local browser visual smoke | A chat sender and recipient used the real local PostgreSQL-backed web app. Delivery, generic unread badge, persisted history and read acknowledgement worked; normal desktop and 390-by-844 phone views had no horizontal overflow, warning or console error. An isolated 1366x560 administrator session verified internal hamburger-menu overflow and access to logout after scrolling. An earlier isolated check also loaded real Yahoo-backed homepage values and the visible Turnstile widget |
| Homepage market-data smoke | Live cards use the configured Yahoo-backed service when available; provider failure renders explicit unavailable/stale states and never invented values |
| Prediction-worker container | Healthy on the Hetzner release; dedicated role and image; current snapshot contains predictions and Signal Scores for all 221 of 221 active symbols |
| Network policy | Backend network is internal; web binds only to `127.0.0.1:5000`; external 22/80/443 are reachable while 5000/5432/3310 are closed |
| Web Push configuration | VAPID public/private key pair validates inside the web image |
| Prediction image | Dependency check and bundled two-pair model load succeed with CPU XGBoost runtime |
| Registration email | Verification message arrived at the configured testing mailbox |
| Account recovery email | Forgot-password reset message arrived at the configured testing mailbox |
| Production account-email incidents | Live `/status` reported configured/healthy email and in-container self-addressed SMTP submissions were accepted. The 31 August incident was a hidden five-minute cooldown. On 1 September production received the reported resend POST, but the selected account was already verified, so no second verification token or message was correctly created. The new UI explains that state and logs a sanitized category; no address, token, or SMTP secret is recorded here |
| Forum MP4 and ClamAV | MP4 decoding and scanner fail-closed behavior are covered deterministically. ClamAV is an optional production control and is not represented as enabled on this release |
| Private chat | Current two-account PostgreSQL smoke verified authenticated send, persistence, incremental display, unread badge and read acknowledgement without printing message content. Participant-only authorization, media, Push-event privacy and account-deletion cleanup are covered by focused deterministic tests |
| Hetzner release | Three services healthy; `/status` ready; release SHA and image revision labels match; protected runtime/release files are mode 600; same-release pre-deploy PostgreSQL dump exists |
| Public HTTPS | `https://stockvision.duckdns.org` returns 200; HTTP redirects to HTTPS; HSTS, CSP and related security headers are present |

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
browser `fetch`, Flask and the existing Pillow/PyAV/Web Push stack, so no new
runtime dependency is required; both requirements manifests now document that
the pinned media libraries are shared by posts, comments and private chat.
ClamAV protocol tests use a controlled mock daemon and do not add a fourth
image. Teardown runs even after failure.

The workflow also defines a protected `main`-only Hetzner VM CD job that
depends on both test and container jobs. The repository gate is enabled for the
accepted environment. It rebuilds the exact tested revision into two
GHCR images, deploys their content-addressed registry digests, uses a pinned
SSH host key, and runs the image-only
three-service production bundle. The VM script serializes deployments, verifies
mode-600 runtime configuration, takes a pre-deploy PostgreSQL custom dump,
waits for service health, verifies `/status` readiness, requires a self-addressed
message through the live shared SMTP sender, records the SHA only on success,
preserves every named volume, and restores the previous recorded application
digests on an unhealthy or email-rejected update. `tests/test_continuous_deployment.py`
and the CI production-Compose parsing step cover those repository-level
invariants. GitHub Actions run `33520505554` passed all three jobs: 867 tests
passed with four skips and one reviewed SQLAlchemy identity-map warning against
PostgreSQL, the three-service container architecture passed, and release
`112be72fbfd0bcbca2daa4d71a53f933eea45e06` deployed successfully to Hetzner.

## Remaining Production Hardening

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
- Central monitoring/alert delivery, mailbox-placement/bounce monitoring beyond
  SMTP acceptance, and notification-backlog/provider-outage drills.
- Deliberately unhealthy release and known-good automatic rollback drill on the
  real VM; the rollback path is implemented and statically tested but was not
  intentionally triggered during this audit.
- Maintain credential rotation and repository/image/history secret-scan records.

These open operational items are treated explicitly in Section 5 of
`StockVision_Final_Project_Report.pdf`; they are not represented as completed
controls.

# StockVision Test Plan

The default suite is deterministic: each application fixture uses an isolated
database, live market access is disabled, and SMTP/Web Push/provider calls are
mocked at their service boundaries. Tests cover normal flows, ownership and
authorization failures, validation edges, retries, rollback, concurrency, and
container architecture.

Run all tests from the repository root:

```powershell
python -m pytest -q
```

## Feature-to-test map

| Area | Main files | Positive coverage | Negative/error coverage |
|---|---|---|---|
| Account lifecycle and deletion | `test_auth_integration.py`, `test_account_recovery_integration.py`, `test_account_email_dispatcher.py`, `test_account_deletion.py`, `test_chat_media_and_deletion.py` | Hashed registration, verification, login/logout, resend/reset, committed-event delivery, authenticated password/username-confirmed hard account deletion, immediate rejection of deleted credentials, private-record removal, reusable identity, retained/anonymized reports, discussions, comments, images, likes and dislikes under the exact label `משתמש שנמחק`, and cascade removal of private conversations/messages/chat media/chat events when either participant is deleted. Recipient deletion may retain only an unexpired surviving sender's quota timestamp with no recipient, body, media or message reference | Invalid/duplicate input, unverified login, expired/reused token, enumeration resistance, SMTP failures, cooldown races, queue bounds, deletion non-text/mismatch/wrong-password (400/403), final-admin conflict (409), persistence rollback (503), retained reactions cannot attach to a newly registered reuse of the old identity, private chat is never converted into anonymous public history, and email-dependent routes refuse service (503) when SMTP is unavailable |
| Registration human verification | `test_human_verification_service.py` | Visible Cloudflare Turnstile widget/CSP, client success callback and submit gating, server-side Siteverify POST, remote-IP forwarding, action/hostname claim binding, successful account creation, healthy enabled readiness, official always-pass dummy keys in explicit local test mode, and proof that verification completes before the email is queued | Client error/expired/timeout callbacks disable submission; non-text/empty/oversized/rejected token returns 400; invalid secret/provider timeout/non-200/malformed or oversized response returns 503; missing enabled configuration fails readiness; local validation precedes provider access; rejected proof creates no user/email; dummy keys are rejected outside explicit test mode |
| Account-email security | `test_unit_account_email_service.py`, `test_admin_identity_security.py` | Trusted links, certificate-verified STARTTLS, verified-ID administration | Invalid SMTP config, legacy email grant rejection, unknown/unverified users |
| Real SMTP delivery (opt-in only) | `test_live_account_email_service.py` | Skipped everywhere by default (matches `RUN_LIVE_PREDICTION_TEST`); set `RUN_LIVE_EMAIL_TEST=1` with real credentials in `stockvision_landing/.env` to (1) send one real, self-addressed message through the SMTP account directly, (2) register through the real `/register` route with no SMTP mocking, capture the real token carried in that email via a spy on the sender, submit it to `/verify-email/<token>`, and confirm the account is verified and can log in, and (3) do the same for `/forgot-password` → `/reset-password/<token>`, confirming the old password is rejected and the new one is accepted afterward | N/A — this is a real-network operational check, not a mocked unit test |
| Watchlist | `test_watchlist_integration.py` | Add/remove/idempotency/persistence and BUY scope | Invalid symbol, missing/not-owned item, anonymous access |
| Stocks and predictions | `test_stock_routes_and_apis.py`, `test_live_prediction_service.py`, `test_unit_live_prediction_service.py`, `test_unit_stock_service.py` | Search, history, detail, prediction state/publication, threshold-relative Signal Score with a common 50% BUY boundary, and correct cross-strategy ordering | Invalid input, unavailable data, provider failures, stale/corrupt snapshots, non-finite/out-of-range scores, contradictory persisted BUY flags, and the reported higher-raw-WAIT/lower-raw-BUY comparison regression |
| TA image-classifier API | `test_classifier_api.py` | Valid PNG upload returns a JSON label, decoded image metadata and score in `[0, 1]`; success and failure counters change only on their matching outcomes | Text bytes disguised as image, empty file, wrong multipart field name, invalid declared MIME (`application/octet-stream`), and real GIF bytes disguised as PNG are rejected with defined JSON errors |
| Price notification rules | `test_notification_service.py`, `test_notification_routes.py` | Any active stock, Hebrew directions, one-per-direction uniqueness, 10-rule cap, email/push choice, crossings, target price accepted with zero/one/two decimal digits (trailing zeros do not count as extra precision), `/notifications` overview lists every rule across every stock and never another user's rule | Duplicate direction, inactive stock, bad target, target price rejected outright above two decimal digits (both at the service layer and through the real route), missing/foreign subscription, unauthorized deletion, unsafe endpoint |
| Support-request self-deletion and localized browser errors | `test_bug_report_integration.py`, `test_error_handling.py`, `test_auth_integration.py` | Owner sees the delete action; deleting removes the record from both the user and administrator tables; registration email input is LTR with the full 255-character capacity; browser errors render in Hebrew with their original status | Missing and foreign report deletion both return HTTP 404 without deleting data; English Werkzeug error headings are not exposed in browser HTML; JSON API envelopes remain stable |
| Durable notification delivery | `test_notification_dispatcher.py`, `test_chat_integration.py` | Email/push delivery, completion and stale-claim recovery; chat queues one Web-Push-only event for a subscribed recipient while authenticated polling supplies unread state for every recipient | Transient retry/backoff, permanent expired-push revocation, no chat email fallback or private body in the Push payload, and no-subscription chat still persists for later polling/history |
| Lifecycle and BUY events | `test_notification_lifecycle.py`, `test_notification_service.py` | Publication derives BUY from raw score/cutoff, evaluates price and BUY transitions, and queues stock-removal events per owner | Contradictory stored BUY Boolean, repeat BUY/idempotency, out-of-order price, transactional removal rollback, legacy-schema migration |
| Forum discussions, reactions and moderation | `test_forum_models.py`, `test_forum_integration.py`, `test_forum_security_hardening.py`, `test_forum_seed_service.py`, `test_account_deletion.py` | Discussions, nested replies, mutually exclusive likes/dislikes, safe idempotent cold-start examples backed by disabled demo profiles, scoped notifications, persistence, cross-user visibility, administrator delete-any post/comment including anonymous and non-leaf content, retained replies re-rooted after parent moderation, anonymous post/comment/reaction retention, nullable/SET-NULL ownership migrations, 10 discussions per rolling 24 hours, and 10 comments per user/discussion | Seed rollback, existing-community preservation and permanent-marker behavior; eleventh discussion/comment returns 429 without partial state; quotas are isolated, deletion-resistant, time-correct, and PostgreSQL-serialized; auth, validation, XSS, cross-post parent, ordinary ownership/non-leaf deletion, duplicate/concurrent/mixed-endpoint reactions, shared user and IP limits, SQL-shaped text, database failures and notification rollback |
| Forum post media | `test_forum_integration.py`, `test_forum_video_service.py`, `test_forum_models.py`, `test_database_service.py`, `test_health_endpoints.py` | Exactly one optional image or MP4; image preview and Pillow validation; 1 MiB/30-second H.264 `yuv420p`-family video with optional AAC; full packet/frame decode in a timeout/resource-bounded subprocess; quarantine and atomic publication; optional private ClamAV `INSTREAM`; generated-name, reference-only MIME serving; deletion cleanup; startup reconciliation; SQLite and PostgreSQL single-media schema paths | Both media fields, empty/oversized/mismatched/corrupt/truncated/unsupported codec or stream, excessive duration/dimensions/frame rate/packets/frames, parser timeout/crash/configuration failure, ClamAV detection/timeout/malformed reply/invalid port/required-without-host, orphan serving, stale quarantine/orphan cleanup, path traversal and storage/database rollback produce defined failures without publication |
| Private direct messaging and live history | `test_chat_models.py`, `test_chat_integration.py`, `test_chat_client_scripts.py` | One canonical conversation per user pair; authenticated user discovery; participant-only ordered history with 50-message initial/before-ID pages and up to 100 after-ID messages; non-overlapping two-second visible-page polling without refresh or duplicates; hidden/offline backoff; 15-second generic global unread polling keyed by newest-message high-water ID plus unread-count growth when SQLite reuses a cascaded ID; numeric sidebar badge state independent of its capped `99+` presentation; visible-ID-bounded read receipts; one idempotent body-free Web-Push-only event for the subscribed recipient; 36-character retry token; and persistence across later requests | Anonymous, unrelated-user and administrator-only access cannot read text, metadata, JSON history, unread state or media; an empty-snapshot acknowledgement cannot mark a raced unseen message read; self-message, invalid/nonexistent recipient, forged or over-32-bit conversation/message/cursor ID, malformed page size, stolen CSRF, retry-token content conflict (409), XSS/SQL-shaped body, notification failure and database rollback remain controlled without cross-user disclosure, duplicate messages or private SQL parameters in logs |
| Direct-message content, media and abuse controls | `test_chat_integration.py`, `test_chat_media_and_deletion.py`, `test_chat_models.py`, `test_web_security_controls.py` | Required non-whitespace 1-2,000-character body; optional image XOR video; 1 MiB image and video limits; content-verified/pixel-bounded static images with Unicode filename support, animated-image rejection and controlled malformed/truncated parser failures; the existing 30-second H.264/AAC bounded video decode, quarantine and optional ClamAV path; random private names; participant-only MIME serving; base send limits of 30/minute and 100/hour per user plus 150/minute and 500/hour per IP; attachment limits of 10/hour per user and 50/hour per IP; cheap quota precheck before media work; separate higher poll limits; and a PostgreSQL-row-locked durable 200 successful sends/user/rolling 24-hour ledger | Defined 400/404/409/413/415/422/429/503 paths cover empty/non-text body, missing private resources, retry conflicts, overlong body, image-plus-video, empty/oversized/mismatched/corrupt/truncated/animated/unsupported media, limiter/quota breaches, and unavailable scanner/storage/database; a real two-connection PostgreSQL 200th/201st boundary test, deletion/restart resistance, multi-user same-IP and one-user rotated-IP throttling, stale quarantine/orphan cleanup, transaction cleanup and account cascade deletion produce no orphan publication, message or Push event |
| Global error handling | `test_error_handling.py` | Consistent `{"error": ..., "message": ...}` envelope for JSON-preferring clients across 403/404/429 and a shared Hebrew HTML error page for browsers | Browser errors preserve their defined status and do not expose Werkzeug's English default headings |
| Administration and symbol requests | `test_admin_security_integration.py`, `test_admin_and_symbol_requests.py`, `test_bug_report_integration.py`, `test_support_resolution_and_time.py`, `test_forum_integration.py` | Catalog management, provider verification, promotion, grouped open bug reports, atomic fixed action, optional note/owner notification, and administrator deletion of every forum post/comment | Forbidden actions, invalid/unverifiable/duplicate symbol, provider outage, non-admin report closure or cross-author forum deletion, missing/already-fixed report, non-text/oversized note (400/413), escaped code-shaped note and full state/outbox rollback |
| Bug reports | `test_bug_report_integration.py`, `test_unit_report_service.py`, `test_bug_report_migration.py`, `test_support_resolution_and_time.py`, `test_account_deletion.py`, `test_web_security_controls.py` | Authenticated shared-SMTP delivery with exact text and Israel submission time, idempotency, `(user_id, created_at)` natural key, five-open-request boundary, persistent owner-only history, anonymous retained history after account deletion, Israel-local DST-aware open/close presentation, optional resolution note, email/Web-Push closure notification, and legacy-record-preserving nullable/SET-NULL migration | Short/non-text/oversized report, sixth open report (409), duplicate/user isolation/closure-frees-slot, invalid note, code-shaped report/note stored and escaped as data, unsafe redirect, route rate limit, SMTP/configuration failure, cross-user visibility, unauthorized closure, transactional notification failure, and safe closure without a notification when the owner no longer exists |
| Home real market data and responsive UI | `test_home_market_service.py`, `test_home_responsive_ui.py`, `test_market_content_service.py` plus browser viewport checks | One coalesced allowlisted six-ticker Yahoo Finance batch, real AAPL price/chart/RSI/MACD/SMA/latest-day volume, real NASDAQ/S&P 500/Dow/Bitcoin/VIX cards, standalone-title news-only `חדשות` page with newest-first full-width market-news feed, runtime cache TTL, fresh cache, date-only trading labels, stale-real fallback, Israel fetch times, age-validated latest worker model confidence, visitor-only CTA, centered signed-out home tab with right-side login/register actions, signed-in hamburger menu without the how-it-works tab and with red account-deletion entry, heading and desktop/tablet/phone reflow | Empty/malformed/partial/old/provider-failure data produces explicit unavailable/stale state with no numeric fallback; missing newest volume and missing model time are unavailable; old model result is labeled saved/stale; invalid TTL safely defaults; old mock constants/Fear & Greed absent; logged-in CTA, viewport, breakpoint and overflow regressions guarded |
| Israel-time presentation | `test_support_resolution_and_time.py`, `test_unit_stock_service.py` | Naive UTC and aware timestamps convert through `Asia/Jerusalem`; winter UTC+2 and summer UTC+3, support/forum/email/stock/Plotly surfaces and offset-bearing `<time>` values | Non-datetime/format values raise defined type errors; templates cannot regress to direct raw-UTC `strftime`; browser locale cannot change the configured Israel zone |
| Database bootstrap and migration | `test_database_seed.py`, `test_database_service.py`, `test_forum_models.py`, `test_chat_models.py`, `test_account_deletion.py` | Public-only seed import, foreign keys, serialized startup, optional forum-video column/single-media invariant, nullable author/report ownership, legacy reaction-table conversion to surrogate IDs plus nullable SET-NULL users without count loss, and private conversation/message/send-ledger tables with participant, body/media and cascade constraints | Corrupt/incomplete seed, private-row rejection, no runtime overwrite, duplicate legacy reactions or participant pairs, invalid sender/recipient/body/media rows, rollback, idempotent rerun, and post-migration foreign-key/invariant validation |
| Health and startup | `test_smoke.py`, `test_health_endpoints.py` | App creation, all tables/pages/assets, liveness/readiness components, explicit optional/enabled Turnstile state, and explicit optional/configured/required forum/chat-video scanner state | Missing schema/SMTP/Turnstile keys, required scanner without host, configured scanner outage, stopped required worker, and failed predictor |
| Web security and abuse controls | `test_existing_security_regressions.py`, `test_web_security_controls.py`, `test_forum_integration.py`, `test_chat_integration.py` | Sessions, headers, cookie flags, CSRF, independent user plus IP limits, normalized HMAC-pseudonymized submitted-identity keys, exact trusted-proxy hop handling, participant-only chat authorization, and durable chat/forum creation budgets | Injection-style login, forged session, missing/stolen CSRF, wrong methods, sanitized errors, admin/unrelated-user chat IDOR, one identity across rotated addresses, many users behind one address, spoofed forwarded address at zero trusted hops, invalid hop count, send/poll floods and oversized message/media requests |
| System/E2E and load | `test_system_e2e.py`, `test_baseline_load.py`, `test_chat_integration.py` | Full journey over a real local HTTP server, concurrent reads, two-user private-message persistence and incremental no-refresh retrieval | Malformed concurrent requests stay controlled; post-logout protection; unrelated/admin chat access and abusive send/poll load remain bounded |
| Three-image architecture | `test_container_architecture.py` | Web/worker/PostgreSQL separation, worker entrypoint, single-writer snapshot, and PyAV present only in web requirements | Web image forbidden inference artifacts; only one published port; optional external ClamAV configuration cannot add a fourth required Compose service |
| Continuous deployment | `test_continuous_deployment.py`, production Compose validation in CI | Main-only protected-environment gate after both CI jobs, two content-addressed GHCR image digests associated with the commit SHA, pinned-host-key SSH, mode-600 VM environment, pre-deploy PostgreSQL dump, serialized deployment, health/readiness acceptance, named-volume retention and automatic prior-image rollback | Pull requests/disabled environments cannot deploy; no dynamic host-key trust, embedded runtime secret, local image build, public database/worker port, fourth application service or volume-destructive teardown; first-release and database rollback limitations are explicit |

## Test levels required by the course

- Unit: services, models, validation, mail construction, prediction utilities.
- Integration: Flask routes plus database transactions, authorization and
  notification/forum outboxes.
- System/E2E: real local HTTP server user journey and Docker startup smoke in CI.
- Stress/baseline load: concurrent readiness/prediction/invalid requests and
  atomic throttling/startup tests.
- Security: authentication gates, CSRF, rate limits, cookies/headers, XSS,
  ownership/IDOR, token secrecy, request-size limits, hostile-media parsing,
  scanner failures, private-message/media isolation and sanitized responses.

The default suite runs against in-memory SQLite for speed. CI additionally
runs the entire suite a second way, against a real ephemeral PostgreSQL
service container (set `TEST_DATABASE_URL` to opt into this locally), since
some constraints — for example `VARCHAR` column width — are enforced
differently by SQLite and PostgreSQL and only the latter matches production.
The chat suite also compiles the locking query for PostgreSQL and exercises
the real row-lock path when `TEST_DATABASE_URL` is present.

No requirements-file update was needed for chat: polling uses browser `fetch`,
and the server reuses Flask, SQLAlchemy, Flask-Limiter, Pillow/PyAV and the
existing Web Push stack.

## Docker/CI operational tests

GitHub Actions also performs checks that are intentionally outside ordinary
pytest fixtures:

1. build `web`, `prediction-worker`, and PostgreSQL images;
2. validate Compose role/network/port constraints;
3. run dependency and non-root image checks;
4. load the bundled model inside the prediction image;
5. start the stack and wait for health/readiness;
6. verify the Israel timezone database plus support-note, forum-quota and
   private-chat schema upgrades in both application images;
7. request public/auth pages, assert enabled Turnstile readiness plus a visible
   official-dummy widget, verify the offline Yahoo-backed homepage contract and
   absence of legacy mock constants without contacting either provider; and
8. replace the PostgreSQL container and prove named-volume persistence.

For `main`, a separate gated job then publishes the exact commit-tagged web and
prediction images and deploys their content-addressed digests in the image-only
production Compose bundle to the
protected Azure VM environment. Static tests and CI Compose parsing verify the
gate, dependency chain, host-key pinning, three-service boundary, backup,
readiness and rollback commands. The job is skipped until the production
environment variable `AZURE_VM_DEPLOY_ENABLED=true` is deliberately configured.

## Production-only tests still required before public deployment

- Sustained load and soak testing at the intended user count against the chosen
  production web server and managed PostgreSQL plan.
- Mobile Web Push acceptance on each supported browser/OS over trusted HTTPS.
- SMTP deliverability, bounce, quota and provider-failover exercises.
- PostgreSQL backup restoration and worker/web restart drills.
- Private ClamAV integration with current signatures, a known test signature,
  outage/fail-closed behavior, firewall validation, and monitoring.
- Adversarial media-parser and aggregate upload-storage testing in the target
  Linux container and production storage design.
- Sustained active-conversation and global-unread polling tests at the intended
  user/tab count, including database query plans, bandwidth, backoff, shared
  limiter behavior, notification backlog and private-media capacity.
- Two-device chat/Web Push acceptance over trusted HTTPS, including offline
  history recovery, duplicate/retry suppression and lock-screen privacy review.
- Acceptance of the checked-in CD workflow on the real Azure VM: trusted TLS,
  deliberately failed release, known-good rollback, environment approval,
  monitoring and alert-routing exercises.

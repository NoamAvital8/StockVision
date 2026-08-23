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
| Account lifecycle | `test_auth_integration.py`, `test_account_recovery_integration.py`, `test_account_email_dispatcher.py` | Hashed registration, verification, login/logout, resend, reset and committed-event delivery | Invalid/duplicate input, unverified login, expired/reused token, enumeration resistance, SMTP failures, cooldown races, queue bounds, and refusing registration/resend/forgot-password outright (503) when SMTP is not configured rather than creating a permanently-unverifiable account or promising an email that can never arrive |
| Registration human verification | `test_human_verification_service.py` | Cloudflare Turnstile widget/CSP, server-side Siteverify POST, remote-IP forwarding, action/hostname claim binding, successful account creation and healthy enabled readiness | Non-text/empty/oversized/rejected token (400), invalid secret/provider timeout/non-200/malformed or oversized response (503), missing enabled configuration makes readiness fail, local validation precedes provider access, and no rejected path creates a user |
| Account-email security | `test_unit_account_email_service.py`, `test_admin_identity_security.py` | Trusted links, certificate-verified STARTTLS, verified-ID administration | Invalid SMTP config, legacy email grant rejection, unknown/unverified users |
| Real SMTP delivery (opt-in only) | `test_live_account_email_service.py` | Skipped everywhere by default (matches `RUN_LIVE_PREDICTION_TEST`); set `RUN_LIVE_EMAIL_TEST=1` with real credentials in `stockvision_landing/.env` to (1) send one real, self-addressed message through the SMTP account directly, (2) register through the real `/register` route with no SMTP mocking, capture the real token carried in that email via a spy on the sender, submit it to `/verify-email/<token>`, and confirm the account is verified and can log in, and (3) do the same for `/forgot-password` → `/reset-password/<token>`, confirming the old password is rejected and the new one is accepted afterward | N/A — this is a real-network operational check, not a mocked unit test |
| Watchlist | `test_watchlist_integration.py` | Add/remove/idempotency/persistence and BUY scope | Invalid symbol, missing/not-owned item, anonymous access |
| Stocks and predictions | `test_stock_routes_and_apis.py`, `test_live_prediction_service.py`, `test_unit_live_prediction_service.py` | Search, history, detail, prediction state/publication | Invalid input, unavailable data, provider failures, stale/corrupt snapshots |
| Price notification rules | `test_notification_service.py`, `test_notification_routes.py` | Any active stock, Hebrew directions, one-per-direction uniqueness, 10-rule cap, email/push choice, crossings, target price accepted with zero/one/two decimal digits (trailing zeros do not count as extra precision), `/notifications` overview lists every rule across every stock and never another user's rule | Duplicate direction, inactive stock, bad target, target price rejected outright above two decimal digits (both at the service layer and through the real route), missing/foreign subscription, unauthorized deletion, unsafe endpoint |
| Durable notification delivery | `test_notification_dispatcher.py` | Email/push delivery, completion and stale-claim recovery | Transient retry/backoff, permanent expired-push revocation |
| Lifecycle and BUY events | `test_notification_lifecycle.py`, `test_notification_service.py` | Publication evaluates price and BUY transitions; stock removal queues per-owner events | Repeat BUY/idempotency, out-of-order price, transactional removal rollback, legacy-schema migration |
| Forum | `test_forum_models.py`, `test_forum_integration.py`, `test_forum_security_hardening.py` | Discussions, nested replies, likes/dislikes, scoped notifications, Web Push selection, persistence, optional PNG/JPG/JPEG/GIF/WEBP upload and correct MIME serving, pre-submit image preview/replacement/removal controls, and cross-user visibility - a post one user creates, and a reaction count change one user makes, both verified visible to a second, independently logged-in user via two separate client sessions against the same app | Auth, validation, XSS escaping, cross-post parent, ownership/deletion, self-notification, duplicate likes/dislikes, like-dislike mutual exclusivity (either direction, posts and comments), real concurrent-request race on the same toggle, rate limits on every write route (post/comment creation, all four reaction toggles, both deletion routes), SQL-injection payloads, empty/disguised/unsupported/content-mismatched/oversized image uploads, image decompression bombs, storage permission failures with defined HTTP 503, upload path traversal |
| Global error handling | `test_error_handling.py` | Consistent `{"error": ..., "message": ...}` envelope for JSON-preferring clients across 403/404/429 | Ordinary browser requests keep the unmodified default HTML error page |
| Admin and symbol requests | `test_admin_security_integration.py`, `test_admin_and_symbol_requests.py`, `test_bug_report_integration.py` | Catalog management, provider verification, promotion, grouped open bug reports, atomic fixed action and owner notification | Forbidden actions, invalid/unverifiable/duplicate symbol, provider outage, non-admin closure, missing/already-fixed report and outbox rollback |
| Bug reports | `test_bug_report_integration.py`, `test_unit_report_service.py`, `test_bug_report_migration.py`, `test_web_security_controls.py` | Authenticated shared-SMTP delivery with exact text, idempotency, `(user_id, created_at)` natural key, persistent owner-only history, nullable resolution timestamps, email/Web-Push closure notification, and legacy-record-preserving migration | Short/non-text/oversized report, code-shaped text stored and escaped as data, unsafe redirect, per-user rate limit, SMTP/configuration failure, cross-user visibility, unauthorized closure, and transactional notification failure |
| Home and responsive UI | `test_home_responsive_ui.py` plus browser viewport checks | Visitor-only registration CTA, prominent unique-features heading, desktop/tablet/phone breakpoints and mobile support-table reflow | Logged-in registration-CTA regression, missing viewport or breakpoint regression |
| Database bootstrap | `test_database_seed.py`, `test_database_service.py` | Public-only seed import, foreign keys, serialized multiprocess startup | Corrupt/incomplete seed, private-row rejection, no runtime overwrite |
| Health and startup | `test_smoke.py`, `test_health_endpoints.py` | App creation, all tables/pages/assets, liveness/readiness component states, explicit optional/enabled Turnstile state | Missing schema/SMTP/Turnstile keys, stopped required worker, failed predictor |
| Web security | `test_existing_security_regressions.py`, `test_web_security_controls.py` | Sessions, headers, cookie flags, CSRF and rate limits | Injection-style login, forged session, missing/stolen CSRF, wrong methods, sanitized errors, request flood |
| System/E2E and load | `test_system_e2e.py`, `test_baseline_load.py` | Full journey over a real local HTTP server and concurrent reads | Malformed concurrent requests stay controlled; post-logout protection |
| Three-image architecture | `test_container_architecture.py` | Web/worker/PostgreSQL separation, worker entrypoint and single-writer snapshot | Web image forbidden inference artifacts; only one published port |

## Test levels required by the course

- Unit: services, models, validation, mail construction, prediction utilities.
- Integration: Flask routes plus database transactions, authorization and
  notification/forum outboxes.
- System/E2E: real local HTTP server user journey and Docker startup smoke in CI.
- Stress/baseline load: concurrent readiness/prediction/invalid requests and
  atomic throttling/startup tests.
- Security: authentication gates, CSRF, rate limits, cookies/headers, XSS,
  ownership/IDOR, token secrecy, request-size limits and sanitized failures.

The default suite runs against in-memory SQLite for speed. CI additionally
runs the entire suite a second way, against a real ephemeral PostgreSQL
service container (set `TEST_DATABASE_URL` to opt into this locally), since
some constraints — for example `VARCHAR` column width — are enforced
differently by SQLite and PostgreSQL and only the latter matches production.

## Docker/CI operational tests

GitHub Actions also performs checks that are intentionally outside ordinary
pytest fixtures:

1. build `web`, `prediction-worker`, and PostgreSQL images;
2. validate Compose role/network/port constraints;
3. run dependency and non-root image checks;
4. load the bundled model inside the prediction image;
5. start the stack and wait for health/readiness;
6. request public/auth pages, assert explicit Turnstile readiness mode, and
   submit a registration smoke flow; and
7. replace the PostgreSQL container and prove named-volume persistence.

## Production-only tests still required before public deployment

- Sustained load and soak testing at the intended user count against the chosen
  production web server and managed PostgreSQL plan.
- Mobile Web Push acceptance on each supported browser/OS over trusted HTTPS.
- SMTP deliverability, bounce, quota and provider-failover exercises.
- PostgreSQL backup restoration and worker/web restart drills.
- Deployment rollback, TLS, monitoring and alert-routing exercises in Azure.

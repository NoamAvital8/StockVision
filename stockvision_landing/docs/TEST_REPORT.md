# StockVision Verification Report

Date: 23 August 2026

Baseline: local `forum-code` working tree before commit

## Automated result

Command, run from the repository root:

```powershell
python -m pytest -q
```

Result:

```text
540 passed, 4 skipped, 3 warnings in 149.17s
```

The four skipped cases are explicitly marked opt-in live-service checks. The
three warnings are non-failing SQLAlchemy identity/delete-state warnings raised
while deliberately exercising duplicate and concurrent forum reactions. None
changed the asserted database invariants or route behavior.

## Feature acceptance evidence

| Feature / risk | Automated evidence | Result |
|---|---|---|
| Price rules on any active stock | Route and service tests create a non-watchlist rule | Pass |
| Registration human verification | Mocked server-side Cloudflare Siteverify request, action/hostname binding, token/error classification, widget/CSP secrecy, HTTP 400/503 contracts and readiness tests | Pass |
| One rule per stock/direction and maximum 10 | Service, database-constraint, route conflict and migration tests | Pass |
| Exact Hebrew direction labels | Notification-form rendering test | Pass |
| Email versus installed-web-app choice | Route/service subscription ownership and VAPID readiness tests | Pass |
| Real crossing, no repeated level | Ordered observation, crossing and idempotency tests | Pass |
| Watchlist-only BUY transition | Publication lifecycle and prior-signal-state tests | Pass |
| Removed-stock cleanup and owner notice | Multi-owner event/deletion test plus injected rollback failure | Pass |
| Durable email/Web Push delivery | Completion, retry/backoff, stale claim and expired endpoint tests | Pass |
| Forum posts, nested comments and likes | Model and route integration tests | Pass |
| Correct forum notification recipient | Direct-post, immediate-parent, self-suppression and unrelated-reply tests | Pass |
| Forum abuse/security controls | Authentication, CSRF fixture, rate limit, validation, XSS and ownership tests | Pass |
| Forum image upload and pre-submit controls | Real PNG/JPG/JPEG/GIF/WEBP encodings, exact MIME serving, replacement/removal UI wiring, invalid/empty/mismatched/oversized/bomb uploads, and defined storage-failure status tests | Pass |
| Persistent bug-report workflow | Shared SMTP recipient fallback, exact plain-text email content, 10-4,000-character bounds, idempotency, per-user rate limit, owner-only history, XSS/SQL-shaped input, natural-key migration, retained records and defined failures | Pass |
| Administrator report resolution | Open-report table, admin-only closure, nullable resolution state/timestamp, missing/repeated closure errors, atomic rollback, and email/Web-Push owner notification | Pass |
| Responsive home/support UI | Visitor-only registration CTA, prominent unique-features heading, mobile viewport/breakpoints, and browser checks at 1440/768/390 px with no horizontal overflow | Pass |
| Legacy database upgrade | Old SQLite constraint/table rebuilt with newest direction retained | Pass |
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
| Responsive browser smoke | Home grid reflows from five to two to one columns at desktop/tablet/phone widths; no console errors or horizontal overflow |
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
non-root execution, model loading, health/readiness (including Turnstile's
explicit enabled mode), public/register smoke, and PostgreSQL persistence after
database-container replacement. Teardown runs even after failure.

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

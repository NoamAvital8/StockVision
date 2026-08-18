# StockVision Test Plan

The normal suite is deterministic: live predictions are disabled, market data
and SMTP are mocked where needed, and each application fixture uses an isolated
in-memory SQLite database.

Run every test from the repository root:

```powershell
python -m pytest -q
```

## Implemented sections

| Section | File | Positive coverage | Negative/error coverage |
|---:|---|---|---|
| 1 | `test_auth_integration.py` | Hashed registration, login, logout, verified session | `400` invalid input, `401` bad credentials, `403` unverified login, `409` duplicate account |
| 2 | `test_watchlist_integration.py` | Add, remove, idempotency, persistence, dashboard display | `400` malformed symbol, `404` missing/not-owned item, `302` anonymous redirect |
| 3 | `test_stock_routes_and_apis.py` | History, prediction, detail, and search responses | `400` invalid API input, `404` unavailable stock, `503` data-service failure |
| 4 | `test_admin_security_integration.py` | US-catalog symbol management, Yahoo verification, and user promotion | `400` invalid input, `403` forbidden action, `404` missing resource, `409` conflict, `422` unsupported/unverifiable symbol, `503` provider outage |
| 5 | `test_bug_report_integration.py` | Authenticated mocked report delivery and safe redirect | `400` short report, `413` oversized report, `502` SMTP failure, `503` missing configuration |
| 6 | `test_system_e2e.py` | Full user journey over a real local HTTP server | Real HTTP `400` for malformed API input and protected redirect after logout |
| 7 | `test_baseline_load.py` | Concurrent health and prediction reads | Concurrent malformed requests remain controlled `400` responses |
| 8 | `test_existing_security_regressions.py` | Password secrecy, valid sessions, safe API errors | `401` injection-style login, `302` forged session, `405` wrong method, sanitized `503` |
| 9 | `test_web_security_controls.py` | Valid CSRF sessions, per-user limits, secure cookies and headers | `400` missing/stolen CSRF token, `405` GET logout, `429` rate limits |
| 10 | `test_account_recovery_integration.py`, `test_account_email_dispatcher.py` | Verification, resend, reset, new hash, session invalidation, event-driven delivery | Empty/weak passwords, expired/reused tokens, generic and asynchronous unknown-email response, bounded queue, atomic cooldown race, SMTP failure, and `429` limits |
| 11 | `test_unit_account_email_service.py` | Trusted link origin, certificate-verified STARTTLS, SMTP message construction | Invalid SMTP values map to defined configuration errors |
| 12 | `test_admin_identity_security.py` | Verified user-ID grants and CLI bootstrap | Unverified/unknown users rejected; unclaimed legacy email grants removed |
| 13 | `test_health_endpoints.py` | Database, account-email worker, disabled/starting/healthy prediction, and independent liveness states | Missing schema/SMTP, stopped required worker, or failed enabled predictor returns readiness `503` |
| 14 | `test_database_seed.py`, `test_database_service.py` | Catalog/foreign-key integrity, atomic first-run copying, and four-process serialized startup | Corrupt/incomplete databases and private token/throttle rows are rejected; runtime user data is never overwritten |
| 15 | `test_unit_notification_service.py`, `test_notification_integration.py` | Rule creation, one-shot Observer-pattern price evaluation, list/mark-read, cascade deletes on watchlist removal and symbol deactivation, full save-to-read lifecycle | `invalid_target_price`/`invalid_condition_type`/`invalid_position_status`/`duplicate_notification`/`notification_limit_reached` errors, 10-per-user cap, `404` for another user's notification, `302` anonymous redirects |

## Deferred until the controls exist

- Request/upload size limits outside the current bug-report field.
- Multi-container model/database failure tests.
- Large production stress tests against Gunicorn and PostgreSQL.

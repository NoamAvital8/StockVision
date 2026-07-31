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
| 1 | `test_auth_integration.py` | Registration, login, logout, authenticated session | `400` invalid input, `401` bad credentials, `409` duplicate account, `302` anonymous redirect |
| 2 | `test_watchlist_integration.py` | Add, remove, idempotency, persistence, dashboard display | `400` malformed symbol, `404` missing/not-owned item, `302` anonymous redirect |
| 3 | `test_stock_routes_and_apis.py` | History, prediction, detail, and search responses | `400` invalid API input, `404` unavailable stock, `503` data-service failure |
| 4 | `test_admin_security_integration.py` | US-catalog symbol management, Yahoo verification, and user promotion | `400` invalid input, `403` forbidden action, `404` missing resource, `409` conflict, `422` unsupported/unverifiable symbol, `503` provider outage |
| 5 | `test_bug_report_integration.py` | Authenticated mocked report delivery and safe redirect | `400` short report, `413` oversized report, `502` SMTP failure, `503` missing configuration |
| 6 | `test_system_e2e.py` | Full user journey over a real local HTTP server | Real HTTP `400` for malformed API input and protected redirect after logout |
| 7 | `test_baseline_load.py` | Concurrent health and prediction reads | Concurrent malformed requests remain controlled `400` responses |
| 8 | `test_existing_security_regressions.py` | Password secrecy, valid sessions, safe API errors | `401` injection-style login, `302` forged session, `405` wrong method, sanitized `503` |
| 9 | `test_web_security_controls.py` | Valid CSRF sessions, per-user limits, secure cookies and headers | `400` missing/stolen CSRF token, `405` GET logout, `429` rate limits |

## Deferred until the controls exist

- Request/upload size limits outside the current bug-report field.
- Multi-container model/database failure tests.
- Large production stress tests against Gunicorn and PostgreSQL.

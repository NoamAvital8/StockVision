# StockVision Smoke-Test Specification

Checks the app comes up at all, before anything feature-specific is tested.

| Test | What it checks |
|---|---|
| `test_create_app_returns_a_configured_flask_app` | `create_app()` doesn't raise, and test config actually took effect |
| `test_database_tables_are_created` | `db.create_all()` produced every expected account, stock, notification/outbox/subscription, and forum table |
| `test_live_prediction_thread_is_not_started_when_disabled` | Background prediction thread stays off when `LIVE_PREDICTIONS_ENABLED=False`, so tests never hit the network |
| `test_home_page_loads` | `/` returns 200 |
| `test_login_page_loads` | `/login` returns 200 |
| `test_register_page_loads` | `/register` returns 200 |
| `test_stocks_page_loads` | `/stocks` returns 200 |
| `test_status_endpoint_loads` | Disabled-prediction `/status` returns HTTP 200 with a healthy database plus explicit account-email, Turnstile, and optional forum-video-antivirus readiness components |
| `test_static_stylesheet_is_served` | `/static/css/style.css` returns 200 (static file serving works) |

Container startup smoke is performed separately in CI after building all three
images. It checks PostgreSQL health, web readiness, prediction-worker health,
public pages, enabled Turnstile readiness with Cloudflare's official dummy keys
in explicit test mode, private backend networking, only-web port exposure, and
persistence across database-container replacement. ClamAV is deliberately not
a fourth Compose image: when no private scanner is configured, `/status`
reports the video-antivirus component as optional and ready. Required-scanner
failure behavior is covered by `tests/test_health_endpoints.py`.

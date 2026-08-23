# Smoke tests — `tests/test_smoke.py`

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
| `test_status_endpoint_loads` | Disabled-mode `/status` returns HTTP 200 with a healthy database, optional account-email component, and explicit optional/ready Turnstile component |
| `test_static_stylesheet_is_served` | `/static/css/style.css` returns 200 (static file serving works) |

Container startup smoke is performed separately in CI after building all three
images. It checks PostgreSQL health, web readiness, prediction-worker health,
public pages, explicit disabled Turnstile readiness mode, registration, private
backend networking, only-web port exposure, and persistence across
database-container replacement.

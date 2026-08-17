# Smoke tests — `tests/test_smoke.py`

Checks the app comes up at all, before anything feature-specific is tested.

| Test | What it checks |
|---|---|
| `test_create_app_returns_a_configured_flask_app` | `create_app()` doesn't raise, and test config actually took effect |
| `test_database_tables_are_created` | `db.create_all()` produced every expected table, including `stock_notification`, `account_token`, and `account_email_throttle` |
| `test_live_prediction_thread_is_not_started_when_disabled` | Background prediction thread stays off when `LIVE_PREDICTIONS_ENABLED=False`, so tests never hit the network |
| `test_home_page_loads` | `/` returns 200 |
| `test_login_page_loads` | `/login` returns 200 |
| `test_register_page_loads` | `/register` returns 200 |
| `test_stocks_page_loads` | `/stocks` returns 200 |
| `test_status_endpoint_loads` | Disabled-mode `/status` returns HTTP 200 with a healthy database and optional account-email component |
| `test_static_stylesheet_is_served` | `/static/css/style.css` returns 200 (static file serving works) |

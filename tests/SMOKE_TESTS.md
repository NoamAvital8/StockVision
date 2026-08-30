# StockVision Smoke-Test Specification

Checks the app comes up at all, before anything feature-specific is tested.

| Test | What it checks |
|---|---|
| `test_create_app_returns_a_configured_flask_app` | `create_app()` doesn't raise, and test config actually took effect |
| `test_database_tables_are_created` | `db.create_all()` produced every expected account, stock, notification/outbox/subscription, forum, private-conversation, direct-message and chat-send-ledger table |
| `test_live_prediction_thread_is_not_started_when_disabled` | Background prediction thread stays off when `LIVE_PREDICTIONS_ENABLED=False`, so tests never hit the network |
| `test_home_page_loads` | `/` returns 200 |
| `test_login_page_loads` | `/login` returns 200 |
| `test_register_page_loads` | `/register` returns 200 |
| `test_stocks_page_loads` | `/stocks` returns 200 |
| `test_chat_requires_authentication` | `/chat` does not expose a private conversation surface to an anonymous visitor |
| `test_chat_page_loads_for_authenticated_user` | A signed-in user can load `/chat`, its private conversation/contact shell and the bounded compose form |
| `test_status_endpoint_loads` | Disabled-prediction `/status` returns HTTP 200 with a healthy database plus explicit account-email, Turnstile, and optional forum/chat-video-antivirus readiness components |
| `test_static_stylesheet_is_served` | `/static/css/style.css` returns 200 (static file serving works) |
| `test_chat_static_assets_are_served` | The private-chat stylesheet plus active-conversation and unread-notification scripts are served without exposing message data in static HTML |

Container startup smoke is performed separately in CI after building all three
images. It checks PostgreSQL health, web readiness, prediction-worker health,
public pages, enabled Turnstile readiness with Cloudflare's official dummy keys
in explicit test mode, private backend networking, only-web port exposure, and
persistence across database-container replacement. The authenticated smoke also
checks the private chat schema, chat page, participant gate and bounded
history/unread JSON responses. The local two-account PostgreSQL browser smoke
additionally verifies persisted delivery, a generic unread badge, opening the
received history and read acknowledgement without a page refresh. Neither
smoke prints message bodies, SQL parameters or attachment names. ClamAV is
deliberately not a fourth Compose image: when no private scanner is configured, `/status`
reports the video-antivirus component as optional and ready. Required-scanner
failure behavior is covered by `tests/test_health_endpoints.py`.

The Hetzner deployment bundle has a separate deployment smoke boundary. CI
parses its image-only Compose model with production security defaults and the
CD script accepts a release only after all containers are healthy and `/status`
reports `status=OK` and `ready=true`. The workflow restores the prior recorded
content-addressed application-image digests on a failed update. GitHub Actions
run `33301142951` exercised the gate and deployed release
`7834c1fd74e3ec0c555989875eafdd0d54d9ac24`; live checks verified Caddy HTTPS,
three healthy services, ready `/status`, protected configuration/release state,
a same-release pre-deploy database dump, and the external port boundary.
Off-host restore, alert delivery and a deliberately unhealthy rollback drill
remain recurring production-hardening exercises.

# StockVision

StockVision is a Hebrew RTL stock-research web application built with Flask,
SQLAlchemy, and a live intraday machine-learning ensemble. It provides
authentication, personal watchlists, historical charts, technical indicators,
live model scores, symbol requests, and administrator tools.

The application is intended for research and learning only. Its output is not
investment advice.

## Implemented Features

- Registration with verified email ownership, login, logout, and protected user pages.
- One-use email-verification and forgot/reset-password links with defined expiry.
- Werkzeug password hashing, password-reset session invalidation, and Flask-Login sessions.
- Persistent personal watchlists and a watchlist dashboard.
- Authenticated one-shot price-target notifications for stocks in the user's
  watchlist only: the save form, an Observer-pattern evaluator driven by the
  live-prediction cycle, a 10-per-user cap, and an in-app notifications page
  with unread tracking. Email delivery is not connected yet.
- Case-insensitive stock search by company name or symbol, plus detailed stock pages.
- Historical candlestick charts with selectable time ranges.
- Technical indicators, including RSI, CCI, ATR, moving averages, volume
  indicators, Fibonacci signals, and chart-pattern features.
- Ten base-model predictions and two linear meta-model predictions.
- Live BUY/WAIT scores for two take-profit/stop-loss configurations.
- Five-minute live prediction refreshes aligned with the NYSE calendar.
- Persistent last-known prediction snapshot.
- User requests that require a verified company-name/symbol pair.
- Administrator approval/removal of US catalog symbols, including recent Yahoo
  history verification, and administrator promotion.
- Authenticated bug reports delivered through SMTP when configured.
- Database-backed bug-report idempotency and delivery-state tracking.
- CSRF protection on every state-changing form and POST-only logout.
- Per-IP and per-user rate limits for authentication, mutations, reports, and APIs.
- Secure session-cookie settings and browser security headers.
- Separate JSON readiness and process-liveness health endpoints.
- A local official US symbol/name catalog refreshed from Nasdaq Trader.

## Current Architecture

The current local architecture uses one self-contained Docker image:

- A Flask/Jinja web application.
- A background prediction thread inside the web process.
- A bounded, event-driven account-email worker that sleeps until a verification
  or password-recovery request is queued.
- A writable SQLite database and prediction snapshot in `/app/instance`.
- Model checkpoints, runtime Python modules, symbol data, and historical CSVs
  packaged inside the image.
- An immutable, sanitized catalog seed copied into a new runtime database only
  on first startup.
- Yahoo Finance for recent market data.

Docker Compose binds the website only to `127.0.0.1:5000`. A named
`stockvision-data` volume persists the SQLite database and prediction snapshot.
The container does not depend on source-code or model bind mounts from the host.

This is the current development architecture, not the planned final production
architecture. Before final submission, the web server, model service, and
database should be separated into internal services so that only the web
container is exposed.

## Prerequisites

Recommended:

- Docker Desktop with the Linux container engine running.

For direct Python development:

- Python 3.11.
- A virtual environment.
- Internet access for live Yahoo Finance data.

The full live prediction startup loads the model artifacts and downloads
five-minute data for the configured stocks. Initial startup can therefore take
about one minute or longer depending on the computer and network.

Both calendar packages in `web/requirements.txt` are intentional.
`exchange_calendars` schedules the website's five-minute prediction cycles,
while `pandas-market-calendars` is used by the feature-engineering pipeline to
calculate future NYSE trading days. Installing the complete requirements file
is therefore necessary even when only one package appears in a particular
service module.

## Environment Setup

The committed `.env.example` documents every supported local setting. Create a
private `.env` beside `docker-compose.yml`:

```powershell
cd .\stockvision_landing
Copy-Item .env.example .env
```

Replace `SECRET_KEY` with a long random value. One way to generate a value is:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Paste the generated value into `.env`. Never commit the real `.env`; Git is
configured to ignore `.env` and `.env.*` while retaining `.env.example`.

StockVision loads `stockvision_landing/.env` for both Docker Compose and direct
`python main.py` execution. Existing shell variables take precedence over
values in the file.

### Main settings

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | Signs Flask sessions. Required for stable sessions across restarts. |
| `APP_BASE_URL` | Trusted public origin used in verification/reset links. Use HTTPS in production. |
| `EMAIL_VERIFICATION_REQUIRED` | Require new registrations to verify email ownership; defaults to `1` and requires complete SMTP settings for readiness. |
| `LIVE_PREDICTIONS_ENABLED` | Set to `0` to run the website without the background model service. |
| `LIVE_PREDICTION_SYMBOLS` | Optional space- or comma-separated debugging subset, such as `AAPL MSFT`. |
| `LIVE_PREDICTION_RUN_ON_START` | Set to `0` to wait for the next market schedule instead of immediately predicting. |
| `LIVE_PREDICTION_TORCH_THREADS` | PyTorch inference thread count. |
| `LIVE_PREDICTION_YAHOO_THREADS` | Yahoo download worker count. |
| `LIVE_PREDICTION_YAHOO_CHUNK_SIZE` | Symbols downloaded in each Yahoo request group. |
| `MASSIVE_API_KEY` | Optional credential for Massive data-building and backtesting scripts. |
| `RATELIMIT_STORAGE_URI` | Rate-limit storage; use shared Redis instead of `memory://` for multi-instance production. |
| `RATELIMIT_KEY_PREFIX` | Namespace used for StockVision rate-limit counters. |
| `HTTPS_SECURITY_ENABLED` | Set to `1` behind production HTTPS to enable Secure cookies and HSTS. |

### Account email

Registration verification and password recovery use the shared SMTP settings
below. Gmail normally requires an app password. A missing SMTP configuration
does not expose a token: the account remains unverified and the user can retry
from the resend page after configuration is corrected.

| Variable | Purpose |
|---|---|
| `SMTP_HOST` | SMTP server, normally `smtp.gmail.com`. |
| `SMTP_PORT` | STARTTLS port, normally `587`. |
| `SMTP_USERNAME` | SMTP login username. |
| `SMTP_PASSWORD` | SMTP password or app password. |
| `SMTP_FROM_EMAIL` | Optional From address; an empty value uses the SMTP username. |
| `SMTP_STARTTLS` | Enable certificate-verified STARTTLS; defaults to `1`. |
| `SMTP_TIMEOUT_SECONDS` | SMTP connection timeout; defaults to `20`. |

Account links are random 256-bit values. Only their SHA-256 digests are stored
in SQLite. Verification links expire after 24 hours and password-reset links
after one hour; both are single-use. POST limits are 3/hour for registration,
5/minute for login, 3/15 minutes for forgot-password, 3/hour for verification
resends, 5/15 minutes for password-reset attempts, and 10/minute for email
verification attempts. Each account can receive at most one same-purpose email
every five minutes even when requests arrive from different IP addresses.

The public request routes enqueue the same token-free event for known and
unknown email addresses and return immediately, so SMTP latency does not reveal
whether an account exists. A bounded worker wakes only for queued events,
atomically reserves the per-account cooldown, creates the raw token in worker
memory, stores only its digest, and sends the message. This in-process queue is
not crash-durable; if the process stops before delivery, retry the request after
the five-minute cooldown.

When `EMAIL_VERIFICATION_REQUIRED=1`, `/status` treats both complete secure SMTP
configuration and the running account-email worker as required dependencies.
Missing credentials or a stopped worker therefore returns HTTP 503 instead of a
false healthy response.

### Bug-report email

Bug-report delivery is disabled when the SMTP username, password, or recipient
is empty. Configure these values only in the private `.env`:

| Variable | Purpose |
|---|---|
| `BUG_REPORT_EMAIL_TO` | Destination for submitted reports. |
| `BUG_REPORT_SMTP_USERNAME` | SMTP login username. |
| `BUG_REPORT_SMTP_PASSWORD` | SMTP password or app password. |
| `BUG_REPORT_FROM_EMAIL` | Optional From address; defaults to the SMTP username. |
| `BUG_REPORT_SMTP_HOST` | SMTP server, normally `smtp.gmail.com`. |
| `BUG_REPORT_SMTP_PORT` | SMTP STARTTLS port, normally `587`. |

## Run with Docker

From the `stockvision_landing` directory:

```powershell
docker compose up --build
```

Open:

```text
http://127.0.0.1:5000
```

Stop the application with `Ctrl+C`, followed by:

```powershell
docker compose down
```

This preserves accounts, watchlists, notifications, and prediction state in
the named `stockvision-data` volume. The following command also deletes that
volume and therefore permanently removes its local application data:

```powershell
docker compose down -v
```

Code, model, or seed changes require rebuilding the image. Live prediction
still requires outbound Yahoo Finance access; “self-contained” means the image
does not require repository folders mounted from the host. The image's Docker
health check calls `/status`, so a required database, account-email, or
prediction failure changes the container state to unhealthy.

For a quick website-only startup without live predictions or outbound account
email, set these values in `.env` before starting:

```dotenv
LIVE_PREDICTIONS_ENABLED=0
EMAIL_VERIFICATION_REQUIRED=0
```

Keep email verification set to `1` for the real account flow and configure all
of the `APP_BASE_URL` and `SMTP_*` values instead.

## Run Directly with Python

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r .\stockvision_landing\web\requirements.txt
python .\stockvision_landing\web\main.py
```

Open `http://127.0.0.1:5000`.

## Refresh the Symbol Catalog

The application validates every new company-name/symbol pair against the local
catalog. Refresh it from Nasdaq Trader before accepting new symbol requests:

```powershell
cd .\stockvision_landing\web
$env:LIVE_PREDICTIONS_ENABLED="0"
python -m flask --app main:app refresh-symbol-catalog
```

Nasdaq occasionally publishes the same security name for multiple share
classes. The importer excludes every row in those ambiguous name groups so the
database can enforce a unique symbol and a unique company name without choosing
one share class arbitrarily.

The distributable seed at `web/seed/stockvision_seed.db` contains the public
catalog and 220 managed symbols only. It intentionally contains no users,
password hashes, administrator grants, watchlists, notifications, symbol
requests, or bug reports. The writable `web/instance/stockvision.db` used by
direct Python execution is ignored by Git and must never be committed. Startup
validates database integrity and catalog coverage, installs a missing seed with
an atomic file replacement, and serializes copy, migration, and seeding work
across application processes.

## Run the Tests

Install the Python requirements, then run this command from the repository
root:

```powershell
python -m pytest -q
```

The normal test fixtures set `TESTING=True`, use an in-memory SQLite database,
and disable the live background service. The regular suite should not download
Yahoo data.

At the time this README was updated, the local baseline was:

```text
381 passed, 1 skipped
```

The skipped test is the opt-in real live-prediction cycle. It requires network
access and the runtime model artifacts. Run it intentionally with:

```powershell
$env:RUN_LIVE_PREDICTION_TEST="1"
python -m pytest -q tests\test_live_prediction_service.py
```

The test count will change as integration, security, stress, and end-to-end
coverage is added.

## Main Routes

| Route | Access | Purpose |
|---|---|---|
| `/` | Public | Landing page. |
| `/login` | Public | Email/password login. |
| `/register` | Public | Create an account and request email verification. |
| `/resend-verification` | Public | Request another verification link without exposing account existence. |
| `/verify-email/<token>` | Public | Confirm a one-use verification link. |
| `/forgot-password` | Public | Request password recovery with a generic response. |
| `/reset-password/<token>` | Public | Set a new password through a valid one-use link. |
| `/logout` | Signed in, POST | End the current session with CSRF protection. |
| `/dashboard` | Signed in | Personal watchlist dashboard. |
| `/stocks` | Public | Browse, search, and rank available stocks. |
| `/stocks/<symbol>` | Public | Stock chart, indicators, and model predictions. |
| `/stocks/<symbol>/notifications/new` | Signed in | Render the notification form for a stock in the user's watchlist only. |
| `/stocks/<symbol>/notifications/new` | Signed in, POST | Persist a one-shot price-target notification rule for that stock. |
| `/notifications` | Signed in | List the current user's triggered notifications. |
| `/notifications/<id>/read` | Signed in, POST | Mark one of the current user's notifications as read. |
| `/api/notifications` | Signed in | Return the current user's triggered notifications and unread count as JSON. |
| `/stocks/search` | Public | Redirect a submitted symbol search. |
| `/watchlist/<symbol>/add` | Signed in | Add a stock to the personal watchlist. |
| `/watchlist/<symbol>/remove` | Signed in | Remove a stock from the watchlist. |
| `/symbols/request` | Signed in | Request support for a new symbol. |
| `/reports/bug` | Signed in | Submit an SMTP bug report. |
| `/admin/` | Administrator | Manage symbols, requests, and administrators. |
| `/api/stocks/<symbol>/history` | Public | Return chart candles as JSON. |
| `/api/predictions` | Public | Return all current live predictions. |
| `/api/predictions/summary` | Public | Return ranked live prediction summaries. |
| `/api/predictions/<symbol>` | Public | Return one symbol's prediction state. |
| `/status` | Public | Readiness; returns 503 for a broken database, required email dependency, or enabled predictor. |
| `/health/live` | Public | Process liveness independent of prediction readiness. |

## Authentication and Local Data

Passwords are stored as Werkzeug hashes, never as plain text. New and reset
passwords must contain 8-128 characters, including uppercase, lowercase, a
digit, and a special character, with no whitespace. New registrations cannot
log in until their email is verified. Existing accounts are marked verified
when the legacy database schema is upgraded.

Administrator authorization is bound to a verified user ID, never merely to an
email string. No public default administrator is created. Bootstrap the first
administrator from `stockvision_landing/web` after that account is registered
and verified:

```powershell
$env:LIVE_PREDICTIONS_ENABLED="0"
python -m flask --app main:app grant-admin verified-user@example.com
```

During the one-time legacy schema upgrade, all old email-only administrator
rows are deliberately removed rather than guessed from email history. Run the
command above to restore the intended verified administrator by user ID.

An administrator can promote other verified users from `/admin/`. An
administrator cannot remove their own grant.

The direct-Python development database is:

```text
stockvision_landing/web/instance/stockvision.db
```

Deleting that ignored runtime file removes local accounts, watchlists,
notifications, symbol requests, and administrator changes. On the next start,
StockVision recreates it from the sanitized public seed. Docker stores the same
mutable state in its named volume instead.

## Notification Rules

- A user may open notification settings only for a stock already present in
  that user's own watchlist. The server enforces this rule even when the route
  is opened directly.
- Notifications use an absolute target price, not a percentage change or a
  BUY/WAIT model recommendation.
- Each record stores whether the price must cross above or below its target,
  the last observed price, the time it was triggered, and the time the user
  read it in-app (`read_at`).
- Notifications are one-shot. After `triggered_at` is stored, the notification
  must never trigger again. There is no `is_enabled` field; to be notified
  again the user must create a new rule.
- Exact duplicates are rejected per user, symbol, direction, and target price.
- A user may hold at most 10 notification rules at a time; the save endpoint
  rejects an 11th with a clean error rather than a database trigger.
- Deleting a user through the application deletes that user's watchlist and
  notification records.
- Removing a stock from a user's watchlist deletes that user's notifications
  for it; an integration test proves this does not affect another user's
  notifications for the same symbol.
- Deactivating a symbol site-wide (administrator action) deletes every user's
  watchlist entries and notifications for it, since the site stops tracking
  its price.
- The `/notifications` page lists every rule the current user defined, most
  recently defined first, each shown with its own status: pending rules show
  "טרם הופעלה" (not triggered yet), triggered rules show the fired message
  and time. Only triggered, unread rules add to the nav-bar badge and get a
  mark-as-read button. `GET /api/notifications` returns the same data as
  JSON (each row has a `triggered` flag), and `POST /notifications/<id>/read`
  marks one triggered rule read; both are scoped to the signed-in user only.

### Observer flow

The notification evaluator uses the Observer Pattern instead of a polling
worker. After each live-prediction cycle, `LivePredictionService` calls every
registered observer with only that cycle's updated close prices. The
registered `NotificationEvaluator` queries pending (`triggered_at IS NULL`)
rules for just those symbols, using the existing index on `stock_symbol`, and
compares each rule's target against the previous and new price. A rule's
first observation only records a baseline, so a rule created after the price
already passed its target does not fire immediately; a later crossing sets
`triggered_at` exactly once.

## Troubleshooting

### Docker cannot connect to its engine

Start Docker Desktop and wait until the Linux container engine reports that it
is running, then retry `docker compose up --build`.

### Port 5000 is already in use

Stop the process currently using port 5000 before starting StockVision.

### Startup appears stuck

The first live startup loads twelve model artifacts and downloads market data.
For UI-only development, set `LIVE_PREDICTIONS_ENABLED=0`.

### Predictions show PENDING

Check `/status`. It probes the public database tables and, when verified-email
registration is required, secure SMTP configuration plus the dispatcher thread.
Intentional web-only operation returns HTTP 200 with prediction
`health="disabled"`; model loading/warmup returns HTTP 503 with `STARTING`; a
failed database, email dependency, or enabled prediction worker returns HTTP
503 with `ERROR`. `/health/live` continues returning HTTP 200 as long as Flask
itself can answer requests.

### Verification or password-reset email is not sent

Confirm `APP_BASE_URL` and every required `SMTP_*` value in the private `.env`.
Gmail normally requires an app password. The raw account token is not stored or
shown when delivery fails; use the resend/forgot page again after correcting
the configuration and waiting for the five-minute account cooldown.

### Bug reports are not sent

Confirm all SMTP values are present in the private `.env`. Gmail accounts
normally require an app password rather than the account's regular password.

## Known Gaps Before Final Submission

- Split the backend into at least two Docker images; the planned design should
  use separate web, model API, and database services.
- Replace SQLite with a production database such as PostgreSQL.
- Configure shared Redis rate-limit storage and HTTPS security in Azure, and
  add a production WSGI server.
- Implement the required online forum, media posts/comments, reactions,
  direct messaging, persistent chat history, and live notifications.
- Add email delivery for triggered price-target notifications (in-app
  delivery is implemented).
- Schedule the existing Nasdaq symbol-directory refresh and complete
  feature/model onboarding for newly requested stocks.
- Add large production stress and multi-service failure tests.
- Add public Azure deployment and automatic deployment after successful CI.
- Publish model/benchmark comparisons and complete the final risk assessment,
  feature-test report, demonstration video, and presentation.

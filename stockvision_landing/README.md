# StockVision

StockVision is a Hebrew RTL stock-research web application built with Flask,
SQLAlchemy, and a live intraday machine-learning ensemble. It provides
authentication, personal watchlists, historical charts, technical indicators,
live model scores, symbol requests, and administrator tools.

The application is intended for research and learning only. Its output is not
investment advice.

## Implemented Features

- Registration, login, logout, and protected user pages.
- Werkzeug password hashing and Flask-Login sessions.
- Persistent personal watchlists and a watchlist dashboard.
- Authenticated notification setup for stocks in the user's watchlist only,
  plus a persistent one-shot price-notification data model. The form, observer,
  and email delivery are not connected yet.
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
- JSON health, stock-history, and prediction endpoints.
- A local official US symbol/name catalog refreshed from Nasdaq Trader.

## Current Architecture

The current local architecture uses one Docker image:

- A Flask/Jinja web application.
- A background prediction thread inside the web process.
- A local SQLite database in `web/instance/stockvision.db`.
- Model checkpoints mounted from the repository's `model_artifacts` directory.
- Historical CSV files mounted from the repository's `stockdata` directory.
- Yahoo Finance for recent market data.

Docker Compose binds the website only to `127.0.0.1:5000`. The SQLite database
and prediction snapshot persist in the mounted `web/instance` directory.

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
| `PRIMARY_ADMIN_EMAIL` | Registered email that receives the initial administrator role. |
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

For a quick website-only startup, set this in `.env` before starting:

```dotenv
LIVE_PREDICTIONS_ENABLED=0
```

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

The repository's database snapshot contains the public catalog and managed
symbols only. It intentionally contains no user accounts, password hashes,
watchlists, symbol requests, or bug reports. Do not recommit a database after
using it for local accounts; refresh and sanitize a distributable snapshot
first.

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
325 passed, 1 skipped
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
| `/register` | Public | Local account creation. |
| `/logout` | Signed in, POST | End the current session with CSRF protection. |
| `/dashboard` | Signed in | Personal watchlist dashboard. |
| `/stocks` | Public | Browse, search, and rank available stocks. |
| `/stocks/<symbol>` | Public | Stock chart, indicators, and model predictions. |
| `/stocks/<symbol>/notifications/new` | Signed in | Configure a notification preview for a stock in the user's watchlist only. |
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
| `/status` | Public | Application and prediction-service health. |

## Authentication and Local Data

Passwords are stored as Werkzeug hashes, never as plain text. Protected
watchlist, report, dashboard, and administrator operations use Flask-Login.
Administrator routes additionally verify that the current user's email exists
in the administrator table.

On first startup, `PRIMARY_ADMIN_EMAIL` is added to the administrator table.
Register or log in with that configured email to access `/admin/`. Additional
registered users can be promoted from the administrator page.

The development database is:

```text
stockvision_landing/web/instance/stockvision.db
```

Deleting that file removes local accounts, watchlists, symbol requests, and
administrator changes. Model checkpoints and source stock CSV files are stored
elsewhere in the repository.

## Notification Rules

- A user may open notification settings only for a stock already present in
  that user's own watchlist. The server enforces this rule even when the route
  is opened directly.
- Notifications use an absolute target price, not a percentage change or a
  BUY/WAIT model recommendation.
- Each record stores whether the price must cross above or below its target,
  the last observed price, and the time it was triggered.
- Notifications are one-shot. After `triggered_at` is stored, the notification
  must never trigger again. There is no `is_enabled` field.
- Exact duplicates are rejected per user, symbol, direction, and target price.
- Deleting a user through the application deletes that user's watchlist and
  notification records.
- The current notification page remains a non-persistent preview and does not
  send email. Saving rules, the 10-notification-per-user limit, and deletion of
  a stock's notifications when it leaves the watchlist are later service steps.
- The watchlist-removal step must include an integration test proving that all
  notifications for the removed user/symbol pair are deleted without affecting
  another user.

### Planned Observer flow

The notification evaluator will use the Observer Pattern rather than a polling
worker. After the live-price service publishes a newly completed price, it will
notify the evaluator about only the changed symbols. The evaluator will compare
that price with pending notification records, create at most one delivery event
for a target crossing, and ignore records that already have `triggered_at`.
This observer connection is planned but is not implemented yet.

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

Check `/status`. The market may be closed, Yahoo may be temporarily
unavailable, or the warmup may still be running. The service retains its last
successful snapshot when possible.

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
- Add email/web alerts for significant watchlist recommendations.
- Schedule the existing Nasdaq symbol-directory refresh and complete
  feature/model onboarding for newly requested stocks.
- Add large production stress and multi-service failure tests.
- Add public Azure deployment and automatic deployment after successful CI.
- Publish model/benchmark comparisons and complete the final risk assessment,
  feature-test report, demonstration video, and presentation.

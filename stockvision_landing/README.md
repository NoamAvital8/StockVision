# StockVision Landing

Local Flask/Jinja StockVision application with authentication, stock pages, and
the live intraday model ensemble.

## Live Predictions

Starting the website also starts a background prediction service. It:

- loads the ten base models and two meta-models once;
- fetches 60 days of five-minute Yahoo history for the 220 stocks and shared assets;
- precomputes the feature state before the newest completed candle;
- runs one initial completed-candle prediction after startup;
- scans every five minutes exactly on the completed-candle boundary;
- follows the real NYSE calendar, including holidays and early closes;
- ignores Yahoo's still-forming five-minute candle;
- saves the last good snapshot in `web/instance/live_predictions.json`.

The stock detail page polls its prediction API every 10 seconds, so new scores
appear without reloading the chart.

## Current Scope

- Hebrew RTL landing page.
- Local registration, login, logout, and protected dashboard placeholder.
- Email-based administrator access and persistent symbol requests.
- Administrator tools for symbols, request review, and promoting registered users.
- Password hashing with Werkzeug.
- User sessions with Flask-Login.
- Local SQLite database with Flask-SQLAlchemy.
- Static market strip and landing-page dashboard mockup.
- `/status` JSON health route.
- Local-only Docker Compose setup.

Google login is not implemented yet. Stock APIs, backend stock models, alerts, real watchlist UI, and advanced dashboard pages are also not implemented yet.

## Local Database

The app uses SQLite and stores the database in the Flask instance folder:

```text
web/instance/stockvision.db
```

Tables are created automatically on startup for this local project. The Docker Compose volume mounts `./web:/app`, so the database file persists locally between rebuilds.

## Run Locally

```powershell
cd .\stockvision_landing\web
python .\main.py
```

Open:

```text
http://127.0.0.1:5000
```

The first startup needs roughly one minute for model loading, Yahoo warmup, and
the initial inference cycle. Later scheduled cycles reuse the warm state.

Useful optional environment settings:

```powershell
$env:LIVE_PREDICTION_SYMBOLS="AAPL MSFT"  # Debug subset
$env:LIVE_PREDICTIONS_ENABLED="0"         # Website without background inference
```

The live schedule defaults are defined in code: predictions run every five
minutes at second `0`. No schedule variables are needed when starting the site.

Docker remains available from `stockvision_landing`:

```powershell
docker compose up --build
```

## Bug Report Email

Authenticated users can submit bug reports from the navigation bar. Reports are sent with SMTP when these environment variables are configured:

```text
BUG_REPORT_EMAIL_TO=stockspredictions8@gmail.com
BUG_REPORT_SMTP_USERNAME=stockspredictions8@gmail.com
BUG_REPORT_SMTP_PASSWORD=<local email password or app password>
```

Keep the password in a local `.env` file or your shell environment. `.env` is ignored by Git.

## Routes

- `/` - landing page.
- `/login` - email/password login.
- `/register` - local user registration.
- `/logout` - logout and redirect home.
- `/dashboard` - protected placeholder page.
- `/admin/` - administrator-only symbol, request, and user management.
- `/symbols/request` - submit a symbol request as a signed-in regular user.
- `/api/predictions` - latest predictions for all successfully inferred symbols.
- `/api/predictions/<symbol>` - latest prediction and service status for one symbol.
- `/status` - application and live-prediction health state.

## Authentication Notes

Users register with username, email, password, and password confirmation. Passwords are stored as hashes only; plain text passwords are not stored.

`noamavital23@gmail.com` is seeded as the primary administrator. Additional
registered users can be promoted by email from the administrator page.

The watchlist table exists for future use, but no watchlist UI is implemented yet.

## Local-Only Note

Docker Compose exposes the app only on:

```text
127.0.0.1:5000:5000
```

This keeps the project local/private for now.

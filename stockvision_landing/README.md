# StockVision Landing

Local Flask/Jinja landing page for StockVision with a simple email/password authentication flow.

## Current Scope

- Hebrew RTL landing page.
- Local registration, login, logout, and protected dashboard placeholder.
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
cd "C:\Users\iiila\Downloads\studytion\Software Development for Machine Learning\Proj\stockvision_landing"
docker compose up --build
```

Open:

```text
http://127.0.0.1:5000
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
- `/status` - returns `{"version": "1.0", "status": "OK"}`.

## Authentication Notes

Users register with username, email, password, and password confirmation. Passwords are stored as hashes only; plain text passwords are not stored.

The watchlist table exists for future use, but no watchlist UI is implemented yet.

## Local-Only Note

Docker Compose exposes the app only on:

```text
127.0.0.1:5000:5000
```

This keeps the project local/private for now.

# StockVision

StockVision is a stock research and prediction web application developed as a Technion course project. It combines historical market data, machine learning models and a live prediction service with a Hebrew web interface.

## Overview

- Data processing, feature engineering, model training and backtesting in Python.
- Ten base-model predictions and two meta-model scores, refreshed every five minutes during the trading session.
- Flask web application with stock charts, technical indicators, watchlists and price notifications.
- Separate web, prediction worker and PostgreSQL services managed with Docker Compose.
- Automated tests and CI through GitHub Actions.

The project is intended for research and learning, not investment advice.

## Run locally

1. Copy `stockvision_landing/.env.example` to `stockvision_landing/.env` and set
   the required secrets. Cloudflare's documented test keys may be used only in
   the explicit local test mode described in the full README.
2. Start the stack from the repository root:

   ```powershell
   docker compose up --build
   ```

3. Open `http://127.0.0.1:5000`.

For configuration, Hetzner deployment, security controls, feature documentation,
and troubleshooting, see [the full application README](stockvision_landing/README.md).

## Test

Tests require Python 3.11. From a fresh clone, install the versioned test
dependencies once and then run the deterministic suite:

```powershell
python -m pip install -r .\stockvision_landing\web\requirements.txt
python -m pytest -q
```

The feature-to-test map is in [tests/TEST_PLAN.md](tests/TEST_PLAN.md), and the
latest verification record is in
[stockvision_landing/docs/TEST_REPORT.md](stockvision_landing/docs/TEST_REPORT.md).

## Final report

The submission report is saved as
[stockvision_landing/docs/StockVision_Final_Project_Report.pdf](stockvision_landing/docs/StockVision_Final_Project_Report.pdf).
It contains the application and feature explanation, detailed test evidence for
each feature, and the integrated backend risk assessment required by
`Proj_Guidelines.pdf`.

## Implementation notes

StockVision is a three-service stock-prediction web application: Flask web,
prediction worker, and PostgreSQL. The repository-root `compose.yaml` delegates
to the versioned Compose definition under `stockvision_landing`, so the standard
first-run command works from this directory. Dynamic requests are protected by
application-wide account and IP budgets in addition to stricter per-action
limits and durable database quotas. Administrators can approve pending stock
requests or reject a grouped request with the Hebrew `מחק` action, which
deletes every pending request for that symbol without activating it.
The prediction worker reloads administrator-managed symbols at each scheduled
five-minute scan, warms newly approved stocks, and publishes their model output
and Signal Score without requiring an application restart.
Account verification and password-reset email use a five-minute per-account
cooldown. A failed SMTP attempt releases only its own cooldown reservation so
the user can retry immediately, and production deployment now proves that SMTP
accepts a self-addressed account-email check before recording a release. The
verification-resend page explicitly explains that an already verified account
does not receive another message, and a rejected dispatcher event now returns
HTTP 503 instead of a false success. The authenticated hamburger menu is
height-limited and vertically scrollable, keeping every user and administrator
action reachable at short viewport heights or increased browser zoom.
Each verified user can create one revocable API key from the account page and
use it to send text messages through `POST /api/v1/messages`. Private chat also
supports a personal self-conversation, permanent self-message deletion, and an
optional mode that expires only newly created self-messages after seven days.

## Original course submission checklist

- Submit the repository link:
  <https://github.com/NoamAvital8/StockVision>.
- Before submission, confirm that `EladKal6` and `cnoam` have accepted
  collaborator access. Pending invitations do not appear in the accepted
  collaborator list.
- Submit the demonstration video through the course submission form. The video
  is a separate submission artifact and is not stored in this repository.
- Submit the poster through the separate faculty-website submission link
  specified by the course staff. The poster is not part of this repository
  submission.
- Submit only after the latest `main` workflow is green in
  [GitHub Actions](https://github.com/NoamAvital8/StockVision/actions).

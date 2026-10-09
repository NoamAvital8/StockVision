# StockVision

StockVision is a Hebrew RTL stock-research web application built with Flask,
PostgreSQL, and a live machine-learning prediction worker. It includes verified
accounts, watchlists, price and BUY-signal notifications, a threaded forum,
private direct messaging, historical charts, technical indicators, and
administrator-managed symbols.

The project is for research and learning. Its output is not investment advice.

## What is implemented

- Registration with server-validated Cloudflare Turnstile human verification,
  email verification, login/logout, and forgot/reset password.
- Authenticated self-service account deletion with current-password and exact
  username confirmation. Credentials and private account/notification data are
  removed; reports, discussions, comments, likes, and dislikes remain without
  username or email attribution and are shown as `משתמש שנמחק`.
- Hashed passwords, one-use expiring tokens, reset-session invalidation, CSRF
  protection, secure cookies, browser security headers, application-wide IP and
  account/user request budgets, and tighter per-action limits for sensitive
  authentication, support, stock, forum, and chat operations.
- Searchable administrator-managed US stock catalog and detailed stock pages.
  A user requests an inactive stock by symbol alone; the server selects the
  canonical primary US listing and records its official security name. Each
  account may hold at most 10 pending stock requests.
- Personal watchlists used specifically for BUY-signal notifications.
- Up to 10 active one-shot price rules per user on any active supported stock.
- At most one `above` and one `below` rule for the same user and stock.
- Email or installed-web-app delivery for price rules; browser delivery is only
  offered after a valid push subscription exists.
- BUY-transition notifications for watchlisted stocks through Web Push when
  subscribed, with email fallback. Multiple BUY transitions from one prediction
  run are grouped into one per-user digest containing the affected stock count.
- Durable notification events and per-channel delivery outbox with idempotency,
  retry/backoff, and stale-claim recovery.
- Automatic rule cleanup and user notification when an administrator removes a
  stock from the site.
- Public threaded forum with authenticated posts, replies, mutually exclusive
  likes/dislikes, and either one optional image or one deliberately small MP4
  attachment on both posts and comments. Media uses content validation, bounded
  decoding, optional malware scanning, reference-only serving and cleanup;
  forum routes also provide rate limiting, safe HTML rendering, author deletion,
  and administrator moderation of every post and comment. A user may create at
  most 10 discussions in a rolling 24 hours and write at most 10 comments in
  one discussion; database ledgers keep deletion from resetting the quota.
- Forum notifications: a direct post comment notifies only the post author; a
  reply notifies only the immediate parent-comment author. Self-notifications
  are suppressed.
- Authenticated personal area with total received likes/dislikes, separate
  authored-post and authored-comment tabs, and owner-only reaction-detail
  pages reached from each item's like/dislike count. These pages show current
  reactor usernames; retained reactions from deleted accounts use the exact
  anonymous label `משתמש שנמחק`.
- Private one-to-one chat between authenticated users, with participant-only
  history and media access, incremental no-refresh polling, unread badges and
  in-page notices, and Web Push for subscribed recipients. A message requires
  1-2,000 text characters and may include either one image or one constrained
  MP4 video; each attachment is capped at 1 MiB.
- One revocable API key per verified account. Only its SHA-256 digest is stored,
  the complete key is displayed once, and the text-only
  `POST /api/v1/messages` endpoint reuses chat validation, idempotency and
  durable send quotas. The recipient may be another verified user or the key
  owner.
- A private self-conversation with permanent per-message and clear-all deletion.
  Users can enable a temporary mode in which only new self-messages expire
  seven days after creation; existing messages remain permanent. Deletion
  removes message text and media immediately; a content-free send timestamp can
  remain for at most the rolling 24-hour quota window so deletion cannot reset
  abuse limits.
- Chat sends have independent base limits of 30/minute and 100/hour per user
  plus 150/minute and 500/hour per IP. Attachment attempts also have tighter
  limits of 10/hour per user and 50/hour per IP. A PostgreSQL-serialized ledger
  caps successful sends at 200 per user in a rolling 24-hour window. Private
  conversations, messages, notification events, and attached media are removed
  when either participant deletes the account. The deleted user's quota rows are removed;
  an unexpired surviving sender quota timestamp may remain without message or
  recipient content so recipient deletion cannot reset that sender's cap.
- A dedicated authenticated bug-report page with shared-SMTP team email, per-user
  history, a maximum of five simultaneously open requests per user,
  administrator resolution with an optional plain-text note, Israel-local
  closure timestamps, and durable owner notifications. Fixed records are
  retained.
- Real homepage prices, index values, cryptocurrency/VIX data, chart history,
  and technical indicators loaded in one cached allowlisted market-data batch.
  Provider failures show an explicit unavailable or stale-real state; the UI
  never substitutes mock numbers.
- Ten base-model predictions and two meta-model scores, with a five-minute live
  refresh aligned to the NYSE calendar. BUY is always recomputed from the raw
  meta score and that strategy's deployed cutoff.
- Three-service Docker architecture: web, prediction worker, and PostgreSQL.
- Readiness/liveness endpoints, deterministic tests, and GitHub Actions CI.

## Architecture

| Service / image | Responsibility | Client exposure |
|---|---|---|
| `web` / `stockvision-web` | HTTP UI/API, authentication, forum, private chat, notification forms and dispatcher | Published on loopback port `5000` by default |
| `prediction-worker` / `stockvision-prediction-worker` | Live market refresh, model scoring, price-rule crossing and BUY-transition evaluation | No published port |
| `database` / `postgres:17-alpine` | Accounts, symbols, forum, private conversations, rules, outbox and other persistent state | No published port |

The database and worker share an internal backend network with the web service.
Only the worker also receives outbound prediction-provider connectivity. The
PostgreSQL data and prediction snapshots use named volumes.
Validated public forum and private-chat attachments share the persistent
`forum-uploads` volume but use separate directories and authorization rules.

```text
Browser / installed PWA
          |
          v
       web:5000  ---- durable events/deliveries ----> PostgreSQL
          ^                                           ^
          | read-only prediction snapshot             |
          +-------------- prediction-worker ----------+
```

## Requirements

- Docker Desktop with the Linux engine running.
- PowerShell, with the repository root as the current directory.
- SMTP credentials for real account/notification email.
- A VAPID key pair for Web Push.
- A free Cloudflare Turnstile widget (site key and secret key) when the public
  registration human check is enabled.
- Optionally, a private firewalled ClamAV `clamd` endpoint for known-signature
  forum/chat video scanning. It is an external defense-in-depth service, not a
  fourth required Compose image.

Docker Desktop must be started before `docker compose`; otherwise PowerShell
reports that `dockerDesktopLinuxEngine` cannot be found.

## Configure the environment

From the repository root:

```powershell
Copy-Item .\stockvision_landing\.env.example .\stockvision_landing\.env
```

Only do this once, for a machine that has no `.env` yet. Re-running it later
overwrites the real values already in `.env` with `.env.example`'s blank
placeholders — most importantly `SMTP_USERNAME`/`SMTP_PASSWORD` — silently
breaking verification and password-reset email on a machine that was already
working. If you need `.env.example`'s newer optional keys after an update,
add just those lines by hand instead of copying the whole file over `.env`.

Edit `stockvision_landing\.env` and set at least:

```dotenv
SECRET_KEY=replace-with-a-long-random-value
POSTGRES_PASSWORD=replace-with-a-local-database-password
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=testing-account@example.com
SMTP_PASSWORD=replace-with-an-app-password
SMTP_FROM_EMAIL=testing-account@example.com
SMTP_STARTTLS=1
# Optional: defaults to SMTP_USERNAME when left blank.
BUG_REPORT_EMAIL_TO=

# Cloudflare Turnstile registration human check (recommended for deployment).
TURNSTILE_ENABLED=1
TURNSTILE_TEST_MODE=0
TURNSTILE_SITE_KEY=replace-with-the-public-site-key
TURNSTILE_SECRET_KEY=replace-with-the-private-secret-key
TURNSTILE_EXPECTED_ACTION=register
# Use the exact public host in production; it may stay blank for local testing.
TURNSTILE_EXPECTED_HOSTNAME=

# Trust forwarded client addresses only behind exactly this many controlled
# reverse-proxy hops. Keep 0 for direct local access.
TRUSTED_PROXY_HOPS=0

# Application-wide dynamic-request budgets. Sensitive actions have additional,
# tighter route-specific limits and durable database quotas.
GLOBAL_USER_RATE_LIMIT=200 per minute
GLOBAL_USER_HOURLY_RATE_LIMIT=5000 per hour
GLOBAL_IP_RATE_LIMIT=800 per minute
GLOBAL_IP_HOURLY_RATE_LIMIT=20000 per hour

# Optional forum image/video and chat-video scanning through private clamd.
FORUM_VIDEO_MAX_BYTES=1048576
FORUM_VIDEO_PROBE_TIMEOUT_SECONDS=5
CHAT_IMAGE_MAX_BYTES=1048576
CHAT_VIDEO_MAX_BYTES=1048576
CLAMAV_HOST=
CLAMAV_PORT=3310
CLAMAV_TIMEOUT_SECONDS=3
FORUM_VIDEO_VIRUS_SCAN_REQUIRED=0
FORUM_MEDIA_VIRUS_SCAN_REQUIRED=0

# Real homepage data; 300 seconds is the default cache duration.
HOME_MARKET_DATA_ENABLED=1
HOME_MARKET_CACHE_TTL_SECONDS=300

# Add disabled demonstration users and public activity only to an empty forum.
FORUM_COLD_SEED_ENABLED=1

# Local/private Docker chat demo. These are public demo-only credentials;
# never reuse this password in production.
CHAT_DEMO_SEED_ENABLED=1
CHAT_DEMO_PASSWORD=StockVisionChatDemo2026!
```

For Gmail, `SMTP_PASSWORD` must be an app password, not the normal account
password. Generate a valid local VAPID pair without printing private values:

```powershell
python .\stockvision_landing\scripts\configure_local_vapid.py .\stockvision_landing\.env
```

The script fills these ignored local values:

```dotenv
VAPID_PUBLIC_KEY=
VAPID_PRIVATE_KEY=
VAPID_CLAIMS_SUBJECT=mailto:testing-account@example.com
```

`stockvision_landing/.env` is intentionally ignored by Git. Never commit real
passwords, app passwords, VAPID private keys, database passwords, or Flask
secrets. `.env.example` contains names and safe placeholders only.

For local UI testing without a Cloudflare account, the ignored `.env` may use
Cloudflare's documented always-pass dummy site/secret pair together with
`TURNSTILE_TEST_MODE=1`. The server accepts those keys only in that explicit
mode. Production must use a real widget pair and `TURNSTILE_TEST_MODE=0`.

```dotenv
TURNSTILE_ENABLED=1
TURNSTILE_TEST_MODE=1
TURNSTILE_SITE_KEY=1x00000000000000000000AA
TURNSTILE_SECRET_KEY=1x0000000000000000000000000000000AA
```

These are public provider test values from Cloudflare's
[testing documentation](https://developers.cloudflare.com/turnstile/troubleshooting/testing/),
not credentials. Put them only in the ignored local `.env` (CI supplies them
explicitly for its isolated smoke job). Checked-in `.env.example` and Compose
fallbacks deliberately use test mode `0` with blank keys, so an unconfigured
checkout fails closed instead of silently accepting an always-pass challenge.

Optional settings are documented in `.env.example`, including image tags, web
port, prediction cadence, market-data timeout, model paths, and the upload
limits `MAX_REQUEST_BYTES` (every request body, default 3 MB) and
`FORUM_IMAGE_MAX_BYTES` (one forum post/comment image, default 2 MB; must stay
below `MAX_REQUEST_BYTES`). `FORUM_VIDEO_MAX_BYTES` independently limits one
post/comment video to 1 MiB by default. Each post or comment accepts an image or
a video, never both.
`CHAT_IMAGE_MAX_BYTES` and `CHAT_VIDEO_MAX_BYTES` each default to 1 MiB. A chat
message always requires a 1-2,000-character body and accepts one image or one
video, never both. The durable 200-successful-sends/24-hours chat cap is a
database invariant and is deliberately not loosened through environment
configuration. Chat uses the project's existing Flask, SQLAlchemy,
Pillow/PyAV, Flask-Limiter and Web Push dependencies, so no requirements-file
change was needed.

The four `GLOBAL_*_RATE_LIMIT` settings apply both short and sustained request
ceilings to every dynamic route. Authenticated traffic is charged to both the
account and source-IP budgets, so rotating accounts on one address does not
bypass the IP ceiling. Anonymous traffic is still IP-bound. Static assets, the
PWA manifest/service worker, and liveness/readiness probes are excluded so an
asset burst or health monitor cannot consume a user's budget.

To test private chat without manually registering two accounts, enable the two
`CHAT_DEMO_*` values above before starting the web service. Cold startup creates
two verified, login-capable accounts only when neither reserved identity exists:

- `chat-demo-alice@example.invalid` (`ChatDemoAlice`)
- `chat-demo-bob@example.invalid` (`ChatDemoBob`)

Both use `StockVisionChatDemo2026!` by default. Log in as Alice in one
browser/profile and Bob in another, open `צ׳אט`, search for the other username,
and send a message. Startup is idempotent and never resets an existing demo
password. A weak/missing password, partial account set, or username/email
collision fails closed. Local Compose enables these demo accounts by default;
the Hetzner production definition remains disabled by default.

The UI includes the standard mobile viewport declaration and responsive
breakpoints for wide desktop, tablet, and narrow phone layouts. Navigation,
home feature cards, dashboards, forum/chat forms, and support tables reflow
rather than depending on one fixed screen width. Signed-out navigation keeps
the public home tab centered and the login/register actions on the right;
signed-in navigation moves the app sections, a red account
deletion entry, support report, and logout actions into a hamburger menu. The
opened panel uses the available dynamic viewport height and its own vertical
scroll area, with a reserved visible scrollbar, touch panning, contained
overscroll, and keyboard focus. This keeps the final administrator and logout
actions reachable when browser zoom or a short display cannot show the entire
menu at once.
Market news renders under a standalone `חדשות` title as a newest-first
full-width feed, without a separate source heading and without duplicating the
homepage market-index cards. Support tables become labelled stacked rows below
700 px so report text and action buttons
remain usable.

News refresh is request-driven. The first visit to `/market-overview` after
`MARKET_NEWS_CACHE_TTL_SECONDS` expires asks Yahoo Finance for new headlines;
the default interval is 600 seconds. There is no background polling when nobody
opens the page. A failed provider refresh is retried after 60 seconds on a later
request, while the last real headlines may be shown as stale for at most six
hours. The Compose files pass both news settings through to the web container.

## Run and stop with PowerShell

Run all three services from the repository root:

```powershell
docker compose -f .\stockvision_landing\docker-compose.yml up --build
```

Open <http://localhost:5000>. Leave that terminal running to see logs.

Stop from another PowerShell terminal in the same repository:

```powershell
docker compose -f .\stockvision_landing\docker-compose.yml down
```

Or press `Ctrl+C` in the foreground terminal, then run `down` to remove the
containers and networks. Normal `down` preserves named database/prediction
volumes. Only use `down --volumes` when intentionally deleting local data.

Background mode:

```powershell
docker compose -f .\stockvision_landing\docker-compose.yml up --build -d --wait
docker compose -f .\stockvision_landing\docker-compose.yml logs -f
docker compose -f .\stockvision_landing\docker-compose.yml down
```

Useful checks:

```powershell
docker compose -f .\stockvision_landing\docker-compose.yml ps
Invoke-WebRequest http://localhost:5000/health/live
Invoke-WebRequest http://localhost:5000/status
```

`/health/live` proves the web process is alive. `/status` is readiness: it also
checks schema, email-dispatcher state, local Turnstile configuration, the shared
forum/chat video-scanner state, and the configured prediction state. An
unconfigured scanner is reported as optional unless scanning is explicitly
required.

Database connectivity failures are treated as dependency outages, not generic
application crashes. PostgreSQL connections use `pool_pre_ping` and a bounded
`DB_CONNECT_TIMEOUT_SECONDS` value, defaulting to 2 seconds in Compose, so a
stopped local database fails quickly enough for health checks and user-facing
routes to return a controlled HTTP 503 with `Retry-After: 5`. Expected outage
paths in the background email/notification workers log one warning for the
outage and one recovery message, while unexpected exceptions still keep full
diagnostics.

## Real homepage market data

The landing page requests one allowlisted Yahoo Finance batch for AAPL,
NASDAQ Composite (`^IXIC`), S&P 500 (`^GSPC`), Dow Jones (`^DJI`), Bitcoin
(`BTC-USD`), and VIX (`^VIX`). It derives the visible current/previous prices,
percentage changes, AAPL history chart, RSI, MACD, 20-period moving average and
latest volume only from those returned rows. The previous hard-coded
prices, index values, chart points, indicators and Fear & Greed number have
been removed.

The normalized snapshot is cached in-process for 300 seconds by default, so a
page view does not create six sequential provider requests. A refresh failure
may retain the last real snapshot and label it stale; if no real snapshot has
ever loaded, the cards say unavailable and contain no numeric substitute.
Daily rows show their provider trading date without inventing a close time; a
row over seven calendar days old is labeled stale. The volume card requires
the newest row's volume, and a worker model result must have a real generation
time: results over 15 minutes old are explicitly labeled saved rather than
current.
`HOME_MARKET_DATA_ENABLED=0` provides the same explicit unavailable state for
deterministic CI or an intentionally offline environment. Horizontally scaled
web replicas should move this cache to a shared store or a small data service
to avoid duplicate provider batches.

## First database startup and upgrades

PostgreSQL starts with a health check. On an empty database the web process
creates the schema, imports public catalog data from the bundled SQLite seed,
and cold-seeds three disabled demonstration profiles with example forum posts,
comments, likes, dislikes, and two open support reports about a missing stock.
These profiles use reserved `.invalid` email addresses, remain unverified, have
unusable password hashes, and cannot appear in private-chat discovery. Forum
content is created only when the forum has no posts, while a permanent profile
marker prevents deleted examples from reappearing. Existing databases with the
earlier forum-only marker receive the two support examples once by deterministic
idempotency key. No email is sent for seeded reports. Tokens, notification
events, subscriptions, private conversations, and direct messages are never
copied or generated.

Separately, `CHAT_DEMO_SEED_ENABLED=1` may create the two verified accounts
documented above for an intentional local/private chat check. Local Compose
supplies the documented demo-only password and never creates a conversation or
message by itself. Hetzner remains disabled by default; do not reuse these public
demo credentials for production deployment.

Startup includes the currently required notification schema upgrade. It adds
delivery and observation fields and replaces the old duplicate constraint with
one direction per user/stock. If duplicate legacy rules exist, the newest rule
for each direction is retained.

It also upgrades existing `bug_report` tables in place with nullable `fixed`,
`closed_at`, and `resolution_note` fields and the natural unique key
`(user_id, created_at)`. Existing report text and delivery audit fields are
preserved. Forum quota-ledger tables are created/backfilled so post deletion
does not erase the 24-hour discussion count and comment deletion does not erase
the per-discussion comment count. Forum upgrades also add the optional video
column and the one-image-or-video constraint, and convert legacy reaction
tables to nullable `ON DELETE SET NULL` ownership with surrogate IDs. Existing
reaction counts survive account deletion while the active-user unique pairs
continue to prevent duplicate reactions. A short internal report surrogate ID
remains for safe administrator action URLs and notification source references.
Chat upgrades create the ordered participant-pair conversation table, private
message and successful-send-ledger tables, participant/unread/history indexes,
the 2,000-character and image-or-video constraints, and cascading ownership so
deleting either participant removes the private conversation graph.

For production, take a PostgreSQL backup before deployment and test restoration.
The local Compose volume is persistence, not a backup.

## Stock catalog requests

The authenticated request form accepts only an exact stock symbol. The server
normalizes it and resolves it against the locally stored Nasdaq Trader catalog,
which contains the canonical primary US-listed record and official security
name. Client-supplied company names are neither requested nor trusted. Malformed
symbols return HTTP 400, unknown symbols return 422, and an already-active or
duplicate requested symbol returns 409.

Each account may hold at most 10 pending symbol requests. The quota check and
insert are serialized on the user's PostgreSQL row so parallel submissions
cannot exceed the cap; the eleventh pending request returns HTTP 429. The route
also allows at most 10 attempts per account and 50 per source IP per hour.
Administrator approval removes the pending rows for that symbol, so those slots
become available again. The administrator request card also provides a `מחק`
action. It rejects the grouped offer and deletes every pending row for that
symbol without adding it to the managed stock catalog; the same user slots are
released immediately. The rejection endpoint is administrator-only,
CSRF-protected, rate-limited, and returns HTTP 404 when the pending group no
longer exists.

The dedicated prediction worker reads the active managed-symbol catalog again
at every scheduled five-minute boundary. If an administrator has approved or
removed a stock, the worker rebuilds its warm feature state for the changed set
before inference. A newly approved stock therefore receives both strategy
predictions and its threshold-relative Signal Score on the next scan without a
container restart; removed stocks are also pruned from the shared prediction
snapshot immediately.

## Notification behavior

### Price rules

On any active stock page, an authenticated user can create either:

- `המחיר עולה מעל ל-` (`above`)
- `המחיר יורד מתחת ל-` (`below`)

Rules are not limited to the watchlist. A user can have at most 10 active rules,
and only one rule of each direction for a given stock. Therefore AAPL above X
and AAPL above Y conflict, while AAPL above X and AAPL below Y can coexist.
A target price supports at most two digits after the decimal point; more than
that is rejected outright rather than silently rounded away, since keeping
only part of a mistyped price would set the rule somewhere the user never
actually asked for.

Evaluation uses crossings, not repeated level checks: an `above` event occurs
when the prior observed price was at/below the target and the new price is
above it; `below` is the inverse. Events and deliveries have stable idempotency
keys, so repeated worker publications do not produce duplicate sends.

Price rules are one-shot. When a real crossing occurs, the same database
transaction creates the durable notification event and delivery-outbox rows,
then deletes the active price-rule row. Notification history and pending or
retrying delivery state remain, but the rule disappears from `/notifications`
and cannot fire again. The user must create a new rule for a later crossing.

`/notifications` is labelled "ההתראות והפניות שלי" and lists every active rule
a user has across every stock plus only that user's persistent support-request
history. Each rule links back to its stock and is deletable from there directly.
Each support request also has a CSRF-protected delete action. Deletion is
ownership-filtered, returns HTTP 404 for both missing and foreign records, and
removes the shared database row immediately, so it disappears from the user's
history and from the administrator's open-request table together.
Creating and managing a rule for one specific stock still happens on that
stock's own page (`/notifications/stocks/<symbol>/new`), which also shows
just that stock's existing rules.

### Delivery choice

- Email is available when SMTP is configured.
- Web-app delivery is available in a supported secure browser after the user
  grants notification permission and registers a valid Web Push subscription;
  installing the site as a standalone app is optional.
- Forum, BUY, and fixed-bug-report notifications prefer Web Push for subscribed
  users and fall back to email when no active subscription exists.
- Private-chat notifications use the authenticated unread poll for every active
  browser and Web Push when the recipient has a subscription. They intentionally
  do not fall back to email, and their Push payload does not contain the private
  message body.

The dispatcher stores delivery attempts, claims work safely across processes,
retries temporary failures with bounded exponential backoff, and revokes an
expired push endpoint.

### BUY signals

The worker sends a notification when a relevant stock transitions from a
non-BUY state to BUY; publishing the same BUY state again does not create
another event. A user can receive these events through the stocks in the
watchlist or opt into every active stock with the follow-all control on
`/notifications`. The preference is durable and can be removed from the same
page. Removing an individual stock from the watchlist stops its watchlist-based
events but does not affect independent price rules or an active all-stock
subscription.

All transitions from one prediction publication are grouped by user. If 10
stocks newly receive BUY in one run, an all-stock follower receives one delivery
that reports the count and symbols rather than 10 separate pushes. A user who
both follows all stocks and has matching watchlist entries still receives only
one digest. Delivery uses Web Push when that user has an active browser
subscription and otherwise uses the existing email fallback.

Each deployed TP/SL strategy has a different raw meta-model cutoff, so raw
scores and historical precision-at-cutoff values are not directly comparable
between strategies. The stock list, stock detail and homepage therefore use a
threshold-relative **Signal Score**: every strategy's own cutoff maps to 50%,
WAIT values map below 50%, and BUY values map to 50% or above. This score is
relative signal strength, not a probability of profit. The server, APIs and
notification publication all derive BUY from `meta_score >= cutoff`; a stale
or contradictory `buy` Boolean in a saved snapshot is ignored and corrected.

### Removed stocks

Administrative removal is transactional. Stock price rules and watchlist rows
are removed, signal state is reset, and one durable explanatory event is queued
per affected owner. If any part fails, the removal rolls back.

## Bug reports and resolution

- Only authenticated users can submit the shared "דווח על באג" form. CSRF is
  required, duplicate browser submissions share a 64-character idempotency key,
  and the rate limit is 3 attempts per authenticated user per 10 minutes.
- Each user may have at most five open requests at once. A sixth returns HTTP
  409 without storing or emailing it. Closing a request frees one open slot;
  all fixed records remain in the user's history.
- Report text must contain 10-4,000 characters. Short or non-text input returns
  HTTP 400, over-limit text returns 413, and rate limiting returns 429.
- User input is stored as a parameterized database value, rendered through
  Jinja autoescaping, and delivered with a plain-text email body. HTML, script,
  and SQL-shaped text are never evaluated as code.
- Bug-report delivery reuses the same certificate-verified `SMTP_*` settings as
  account and notification email. `BUG_REPORT_EMAIL_TO` selects a team inbox;
  when blank it safely defaults to `SMTP_USERNAME`. The exact validated text
  written by the user is included in the email.
- A report is persisted before the synchronous email attempt. SMTP
  configuration/delivery failures are recorded and return defined HTTP 503/502
  responses; database storage failures return 503.
- The combined notifications/support page shows report number, opened time,
  original text, open/fixed status, closed time, and any administrator note.
  Results are isolated by user ID and paginated at 25 records because fixed
  records are retained until their owner explicitly deletes them.
- Deleting an account never deletes its support records. Their owner key is
  changed atomically to `NULL`, and the administrator table displays
  `משתמש שנמחק` without the former username or email. An administrator may
  still close the request and store a note/time, but no notification is queued
  for the nonexistent account.
- `/admin` shows all currently open user reports. The admin-only, CSRF-protected
  "טופל" action is limited to 30 requests per minute. It sets `fixed = true`,
  records `closed_at`, stores an optional escaped plain-text note of at most
  1,000 characters, and queues the user's Web Push/email notification in the
  same transaction. A non-text note returns HTTP 400 and an oversized note
  returns 413. Missing/already-fixed reports return HTTP 404/409; a persistence
  or outbox failure returns 503 and leaves the report open.
- Database timestamps remain UTC for unambiguous persistence. Every timestamp
  presented in the web UI or support email is converted through
  `Asia/Jerusalem`, including automatic daylight-saving changes; this fixes the
  former UTC display of bug-report closure times.

## Account deletion

The authenticated username in the navigation opens `/account`. Permanent
deletion requires both the current password and exact username and is limited
to three attempts per hour. Missing/non-text/mismatched confirmation returns
HTTP 400, a wrong password returns 403, and the only remaining administrator
receives 409 so the site cannot lose all administrator access. A database
failure returns 503 with rollback and retry guidance.

On success, the account, password hash, email, sessions, tokens, watchlist,
price/BUY notifications, push endpoints, user notification history, symbol
requests, private conversations/direct messages and their media, chat
notification events, and the deleted user's private quota ledgers are removed.
An unexpired quota entry belonging to a surviving sender may retain only its
sender/time accounting with a `NULL` message reference. Support requests,
forum discussions, comments/replies, likes, dislikes, and attached post media
remain, while their former `user_id`/`author_id` becomes `NULL`. Every relevant
page displays
`משתמש שנמחק` instead of the former username or email. Administrator/symbol
audit references also become `NULL`, allowing deletion without erasing managed
records. The username and email are then available for a future new account.

This is intentional “soft retention of content,” not retention of the account:
the person can no longer authenticate and no password hash, email, username,
session, token, or notification destination survives. Only the already-shared
support/forum content stays so administrators can keep track of reported bugs
and forum readers do not lose a discussion or reply chain when one participant
leaves. New comments may continue on an anonymized discussion; no notification
is attempted for the deleted author. Direct messages are private rather than
public community history, so they are not anonymized or retained: deleting
either participant deletes the conversation, its messages, attached files and
stale chat events for both sides.

All ordinary browser HTTP errors use the same Hebrew error page and preserve
their defined status code; JSON-preferring API clients retain the structured
English machine-readable envelope. Account-deletion and password validation
messages shown inside forms are Hebrew as well. Email fields are explicitly
left-to-right and support the database's full 255-character address capacity,
preventing RTL caret behavior from hiding the final characters of addresses.

## Install as a web app and enable push

1. Open StockVision in Chrome/Edge on the phone.
2. Install/Add to Home Screen.
3. Open the installed app, sign in, and grant notification permission.
4. The browser registers the root-scoped service worker and sends a VAPID-backed
   subscription to the authenticated endpoint.

Service workers and Push require a secure context. `localhost` is allowed for
local desktop development; a phone accessing another computer by LAN IP needs
HTTPS with a trusted certificate. A valid public VAPID key must be present in
both the rendered page and server configuration.

## Forum behavior

- Everyone can read posts and comment threads.
- Signed-in users can create a subject/body post and comments/replies, each
  optionally with one image or one video attachment, and toggle one
  like or one dislike on a post or comment. Setting one clears the other, so a
  user can never hold both at once on the same target. Each reaction has a
  surrogate ID plus an active-user/target unique pair; this keeps concurrent
  active reactions unique while allowing several retained anonymous reactions
  after their users are deleted.
- Content length validation, global request-size limits, CSRF, escaping, and
  separate per-user and per-IP rate limits reduce spam and malicious input.
- Discussion creation is additionally capped at 10 per user in a rolling
  24-hour window, and comments at 10 per user in each discussion. Both limits
  use durable database ledgers and return HTTP 429, so deleting content cannot
  reset the counters. The ordinary route-attempt limits remain in place to
  throttle invalid submissions before they consume substantial work.
- A combined reaction limiter bounds rapid switching across all four post and
  comment like/dislike endpoints, in addition to each endpoint's own limiter.
- A post author may delete their post. A comment author may delete only a leaf
  comment, which prevents silently deleting other users' replies. An
  administrator may delete any post or comment, including anonymous content;
  deleting a non-leaf comment retains its replies as root comments.
- Direct comments notify only the post author. Replies notify only the author
  of the immediate parent comment. The post author is not notified merely
  because someone replies inside another participant's thread.

The personal area shows aggregate received-like/dislike numbers and separate
tabs for the user's authored posts and comments. On each item—and on the normal
forum page when the signed-in viewer owns that post/comment—the displayed like
and dislike counts link to a dedicated page that only the content owner can open.
The page lists the current reacting usernames, updates immediately when a
reaction is toggled off, and renders a retained reaction from a deleted account
as `משתמש שנמחק`. Requests for another author's item return HTTP 404 so the
private list is not disclosed. An empty runtime forum is cold-seeded once with
disabled demonstration profiles, posts, comments, likes, and dislikes. The same
seed adds two open support reports about a stock missing from search; disabled
demo identities own them and the reports are never emailed. Private direct
messaging is implemented separately below.

When an account is deleted, its discussions and comments are not removed. Their
nullable author foreign keys use `ON DELETE SET NULL`, and the templates render
`משתמש שנמחק`. Likes and dislikes also remain with nullable ownership, so the
historical counts are preserved without retaining the former identity. On an
owned item's reaction-detail page, each such row is therefore shown only as
`משתמש שנמחק`, never with the former username or email.

### Post and comment media uploads

- One optional attachment per post or comment: either an image (PNG, JPG, GIF,
  or WEBP) or an MP4 video, never both. The post composer provides an inline
  preview; comment/reply forms provide explicit bounded file controls.
- The upload is rejected, not silently resized or stripped, when it fails
  validation: an empty file returns HTTP 400, an unsupported or content-
  mismatched extension returns 415, a file over `FORUM_IMAGE_MAX_BYTES`
  returns 413, and a corrupt or decompression-bomb-like file (a header
  declaring an implausible pixel count) returns 422. Nothing is written to
  disk or the database on any of these paths.
- Every request body, including the multipart upload, is additionally capped
  by `MAX_REQUEST_BYTES` at the Flask/WSGI level, before any application code
  runs.
- The file is content-validated with Pillow (not trusted by extension alone),
  then stored under a random generated filename — the original filename is
  never trusted or persisted — and served back read-only through a dedicated
  route.
- Video is limited to 1 MiB and 30 seconds by default. It must be an MP4 with
  one H.264 video stream, a `yuv420p`/`yuvj420p` pixel format, at most 1920×1080
  pixels and 60 FPS, and at most one optional AAC audio stream (48 kHz and two
  channels maximum). Container signatures, MIME type, stream count, codec
  properties, packet/frame bounds, decoded duration, and every media frame are
  checked; a truncated or corrupt tail is therefore rejected even if its first
  frame is valid.
- Video bytes first receive a random quarantine name. A timeout-bounded helper
  process fully decodes the file with one decoder thread and, on POSIX, CPU,
  address-space, file-descriptor, and core-dump limits. This provides resource,
  timeout, and parser-crash containment; it is not a complete security sandbox.
  Only a successful result is atomically renamed to its final random filename.
- When `CLAMAV_HOST` is configured, quarantined forum or chat video bytes are sent with the
  ClamAV `INSTREAM` protocol before media parsing. Any scanner timeout, error,
  malformed reply, or detected signature rejects the upload. Setting
  `FORUM_MEDIA_VIRUS_SCAN_REQUIRED=1` rejects post/comment image and video
  uploads when no host is configured. The legacy video-only flag remains
  supported. The clamd TCP endpoint has no application authentication and
  must remain private and firewalled.
- ClamAV is an optional known-signature defense. A clean result reduces risk;
  it does not prove that a video is virus-free. The default three-image local
  stack does not add a ClamAV container.
- Stored forum media is served only when a forum-post or forum-comment database
  row references the generated filename. Startup reconciliation removes stale
  quarantined files and old unreferenced generated videos after a one-hour grace
  period; deleting a comment or its parent post performs best-effort cleanup.
- The media-upload route shares the post-creation rate limit, so repeated
  invalid or malicious uploads are throttled the same way spam text posts are.
- At container startup, the web entrypoint repairs ownership of the persistent
  upload volume and then drops to the unprivileged `stockvision` user before
  starting Gunicorn. An unexpected storage write failure returns a defined
  HTTP 503 response instead of an internal-server-error page.

## Private direct messaging

- Every authenticated user can open one private conversation with another
  email-verified user. The participant pair is stored in canonical order, so
  the same two users cannot create duplicate conversations. A user cannot
  message themselves.
- Conversation pages, JSON history/unread responses, read-state mutations and
  attachment downloads authorize the current user as the sender or receiver.
  Being an administrator does not bypass this participant check. Anonymous,
  unrelated and administrator-only access cannot reveal another pair's text,
  metadata or media.
- A message requires a non-whitespace body of 1-2,000 characters. It may also
  contain either one validated image or one constrained MP4 video, never both.
  Images and videos are each capped at 1 MiB; images use content/format/pixel
  validation and reject animation to prevent multi-frame decode amplification,
  while videos use the same 30-second H.264/AAC profile, bounded
  full decode, quarantine and optional fail-closed ClamAV scan as forum video.
- Attachments use random server-generated names in private chat storage. A file
  is served only through its message and only to one of that conversation's
  participants. Failed sends remove staged files, startup reconciliation removes
  stale quarantine/unreferenced files after a grace period, and account deletion
  removes the private conversation and its referenced files.
- The first history page contains at most 50 messages. The open conversation
  then requests at most 100 messages newer than its last message ID about every
  two seconds, so new messages appear without a page refresh. Older history is
  loaded in bounded before-ID pages. Polls never overlap; they pause or back off
  while the page is hidden, offline or repeatedly failing, and do not hold a
  permanent server connection.
- A lightweight authenticated unread request runs about every 15 seconds on
  other visible pages. It updates the navigation badge and shows an in-page
  notice when the newest unread message ID advances, even if another tab made
  the total unread count stay flat, and also when unread count rises after a
  deleted SQLite row's numeric ID is safely reused. A successfully committed message also creates
  one idempotent Web Push event for a subscribed recipient; the stored history
  remains available when Push is unavailable. Chat Push has no email fallback,
  and neither its payload nor the generic unread response contains the private
  message body.
- Send attempts have independent authenticated-user and IP Flask-Limiter
  budgets: 30/minute and 100/hour per sender, plus 150/minute and 500/hour per
  IP. Requests carrying an attachment also consume tighter budgets of 10/hour
  per sender and 50/hour per IP. A cheap durable-quota precheck runs before
  image/video parsing or malware scanning. Inside the write transaction,
  PostgreSQL row locks serialize the canonical conversation and sender quota;
  the authoritative database ledger permits at most 200 successful sends per
  user in a rolling 24-hour window, so deleting a conversation, restarting a
  process or switching endpoints cannot reset the successful-send count.
  Exceeding any send budget returns HTTP 429 before committing a message or
  Push event. The active history feed has separate limits of 90/minute per user
  and 300/minute per IP; unread polling is limited to 60/minute per user and
  180/minute per IP, keeping normal polling outside the send budget.
- A 36-character client token makes a retried browser submission idempotent.
  Invalid/non-text/empty input returns 400; missing or inaccessible private
  resources return 404; a retry token reused for different content returns 409;
  too-long text or an oversized file returns 413; an unsupported type returns
  415; corrupt or unacceptable decoded media returns 422; a rate/quota breach
  returns 429; and unavailable storage/scanning/persistence returns 503. CSRF,
  escaping, ownership filtering and database transactions apply to every
  mutation. A read acknowledgement must include the last message ID actually
  rendered, so a message racing an empty history snapshot remains unread.
  Database failures are logged without SQL parameter values so a
  private message body is not copied into exception logs.

This polling design needs no WebSocket dependency. Before horizontal web
scaling, move Flask-Limiter counters to shared storage and load-test poll
traffic, database indexes, unread queries, notification backlog and private
attachment capacity at the intended user count.

## Human verification with Cloudflare Turnstile

The tool is **Cloudflare Turnstile**. Its browser widget produces a short-lived
token, but a token alone is never trusted: before creating the account, the web
server sends the token, the private secret, and the visitor IP to Cloudflare's
`Siteverify` endpoint. Registration continues only when the signed result is
successful and its `register` action and optional production hostname match.
Cloudflare states that server-side validation is mandatory because browser-only
widgets can be bypassed.

We added Turnstile because the existing `3 per hour` registration limit and
email ownership check limit abuse but do not prove the visitor is human. The
new challenge is an additional layer; CSRF protection, local form validation,
the IP and submitted-email/username identity limits, strong password rules, and
email verification all remain in place. Submitted identities are normalized
and HMAC-pseudonymized before they become limiter keys, so raw usernames and
email addresses are not stored in the limiter backend. The identity scope also
continues to throttle one account target when a client rotates addresses.

Cloudflare's **Free** Turnstile plan documents **unlimited challenges and
verification requests**, so the project does not pay per human check and does
not need any AI token budget. See Cloudflare's official
[Turnstile plans](https://developers.cloudflare.com/turnstile/plans/) and
[server-side validation](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/)
documentation.

To enable it, create a Turnstile widget in Cloudflare, add the real site and
secret keys to the ignored `stockvision_landing/.env`, and set
`TURNSTILE_ENABLED=1` and `TURNSTILE_TEST_MODE=0`. The widget is configured to
remain visibly present on the registration form. The public site key is
rendered in the page; the secret key stays server-side in the environment and
is never included in HTML or logs. Set `TURNSTILE_EXPECTED_HOSTNAME` to the
exact production hostname for claim binding. No additional Python dependency
is required because verification uses the standard-library HTTPS client.

The server validates the human token after ordinary field validation and
before it inserts a user or queues the verification email. Tests explicitly
record that order and prove that missing/rejected proof creates no user and
queues no email. Client callbacks enable the submit button only after success,
disable it again on error, expiration, or timeout, and block a form submission
without the response token. This client behavior is usability protection; the
server-side Siteverify decision remains authoritative. Official dummy keys are
rejected unless explicit local test mode is enabled, preventing an always-pass
development widget from being used silently in production.

The failure contract is explicit and fail-closed: a missing, malformed,
expired, duplicated, or rejected visitor token returns HTTP 400 without a user
record; missing keys, invalid provider data, timeout, or Cloudflare failure
returns HTTP 503 with `Retry-After: 5`. `/status` also becomes unhealthy when
Turnstile is enabled but locally misconfigured. A Cloudflare outage blocks only
new registrations; existing login and the rest of the site remain available.
CI's unit-test job disables external verification and exercises every
success/failure branch with mocked provider responses. The container smoke job
enables explicit test mode with Cloudflare's official always-pass dummy key
pair and checks that the widget is visible, without submitting registration or
calling `Siteverify`. For local Compose, place the documented public dummy pair
in the ignored `.env` and enable explicit test mode as shown above. Production
must replace both keys, set `TURNSTILE_TEST_MODE=0`, and bind the hostname.
Neither CI job sends a real secret or depends on the live service.

## Email flows

Registration queues a verification message after the database transaction
commits. Forgot-password always returns a generic response, preventing account
enumeration, and queues mail only for a matching eligible account. Tokens are
hashed in the database, expire, and are single use. Password reset invalidates
existing sessions.

Every screen that reports an account email as sent (registration's success
message, and the shared resend-verification/forgot-password confirmation
page) also tells the user to check their spam folder if it does not appear —
this matters in practice, since a receiving mail provider (a university mail
system, for example) can accept and then silently filter or quarantine a
message from an unfamiliar sender with no error ever visible to this app.
The shared confirmation page also explains the five-minute per-account,
per-purpose resend cooldown without revealing whether an address is registered.
The verification form and confirmation page also state that an already verified
account receives no additional verification message and can sign in normally.
This clarification preserves the same anti-enumeration response for known and
unknown addresses. A verified-account no-op is recorded only as a sanitized
operational category, without the address or token.
If SMTP rejects a queued message, the dispatcher deletes the unusable token and
releases only the cooldown reservation created for that exact attempt. The user
can therefore retry immediately after a genuine delivery failure; successful
delivery and ordinary repeated clicks still retain the anti-abuse cooldown.

`/register`, `/resend-verification`, and `/forgot-password` all refuse
outright (HTTP 503) when email verification is required but SMTP is not
fully configured, instead of pretending to succeed. This matters because the
dispatcher deletes a token on a failed send and only logs a warning — without
this check, a user could register (or request a reset) while SMTP was broken
and be left permanently unverified with no visible error and no working
resend, until an administrator fixed the configuration. Refusing here is safe
against account enumeration: whether SMTP is configured is a server-wide
fact, unrelated to any specific email address.

The resend-verification and forgot-password routes also check whether their
bounded dispatcher queue accepted the event. A full or stopped queue is a
server-wide condition, so both routes safely return HTTP 503 with a visible
retry message instead of rendering the generic email-sent result.

If email does not arrive:

1. Check `docker compose ... ps` and `/status`; `account_email.configured`
   must be `true`, and `EMAIL_VERIFICATION_REQUIRED` with incomplete SMTP
   settings logs a startup warning.
2. Check web logs for a sanitized accepted, already-verified,
   cooldown-suppressed, or delivery-failure category. No address, raw token,
   credential, or provider detail is written to these messages.
3. Confirm Gmail 2-Step Verification and an app password.
4. Confirm `SMTP_FROM_EMAIL` is accepted by the provider.
5. Check spam, then retry after the documented five-minute cooldown. A failed
   SMTP attempt releases its reservation automatically and may be retried at
   once.
6. If the account is already verified, use the ordinary login form; resend
   intentionally creates no token and sends no additional email.
7. If an account already exists with no working token (SMTP was broken when
   it registered), fixing SMTP does not retroactively deliver anything —
   use `/resend-verification` once the server reports healthy again.
8. Operators can run `flask --app main:app check-account-email` inside the web
   container. It sends one self-addressed message through the same certificate-
   verified SMTP path and exits non-zero without printing provider secrets if
   configuration or delivery fails.

The application never logs SMTP credentials or raw account tokens.

## Run without Docker (development only)

Direct mode is useful for fast tests but does not reproduce the service/network
boundary. From `stockvision_landing\web`:

```powershell
python -m pip install -r .\requirements.txt
$env:STOCKVISION_SERVICE_ROLE = "web"
$env:LIVE_PREDICTIONS_ENABLED = "0"
python .\main.py
```

Stop with `Ctrl+C`. SQLite remains supported for isolated development/tests;
the Compose deployment uses PostgreSQL.

## Message API

Create or rotate the single active key on `/account`. The complete value is
shown only in that response; the database stores a digest and a short display
prefix. Rotating or revoking the key invalidates the old value immediately.
Keep the key outside source control and send it only over HTTPS.

The API accepts text messages only. `recipient` is an exact username
(case-insensitive), `message` contains 1-2,000 non-blank characters, and
`idempotency_key` is a caller-generated UUID that may be reused only for an
identical retry:

```powershell
$env:STOCKVISION_API_KEY = "sv_live_replace_with_the_once_displayed_key"
$body = @{
  recipient = "ExampleUser"
  message = "Hello from the StockVision API"
  idempotency_key = [guid]::NewGuid().ToString()
} | ConvertTo-Json

Invoke-RestMethod `
  -Method Post `
  -Uri "https://stockvision.duckdns.org/api/v1/messages" `
  -Headers @{ Authorization = "Bearer $env:STOCKVISION_API_KEY" } `
  -ContentType "application/json" `
  -Body $body
```

A new message returns HTTP `201`; an exact idempotent retry returns `200` with
`created: false`. Invalid/revoked credentials return `401`, unknown recipients
return `404`, conflicting UUID reuse returns `409`, quota exhaustion returns
`429`, and a temporary service failure returns `503`. The API key has
30/minute and 100/hour limits; API and browser sends jointly consume the same
durable 200-successful-messages/rolling-24-hours account quota. Sending to the
key owner's username creates a self-message.

## Tests

Run the deterministic full suite from the repository root:

```powershell
python -m pytest -q
```

The suite covers unit, integration, real-HTTP system/E2E, concurrency/load,
security, account email/deletion, schema migration and anonymous support
and forum/reaction retention, notification delivery/retry, threshold-derived
BUY transitions, cross-strategy score ordering, stock-removal rollback,
threaded forum behavior, owner-only live reaction lists for posts/comments,
reaction removal and deleted-user anonymization, bounded MP4 decoding and
optional ClamAV protocol handling, administrator moderation, participant-only direct messaging,
incremental polling/unread state, chat media and send quotas, IP/identity
limits, trusted-proxy policy, server-validated Turnstile registration, and
container architecture. Market data, SMTP, Web Push, Cloudflare, and ClamAV are
mocked unless a test is explicitly an operational smoke check.

Build and inspect the three-image architecture locally:

```powershell
docker compose -f .\stockvision_landing\docker-compose.yml build
python .\stockvision_landing\scripts\verify_compose_architecture.py
```

See `tests/TEST_PLAN.md`, `tests/SMOKE_TESTS.md`, and
`stockvision_landing/docs/TEST_REPORT.md` for the feature-to-test map.

## CI

GitHub Actions runs on pushes and pull requests. The pipeline:

1. installs dependencies and runs the full pytest suite against a real,
   ephemeral PostgreSQL service container (not SQLite), so constraints that
   the two databases enforce differently are caught before merge;
2. builds all three Compose images;
3. validates role separation, private backend networking, and published ports;
4. runs dependency checks, non-root checks, and prediction-model loading;
5. starts PostgreSQL, web, and worker with health checks;
6. checks the Israel timezone database plus support-note, forum-quota,
   nullable `ON DELETE SET NULL` forum-author, and private chat schema upgrades
   in both images;
7. checks status, an enabled visible Turnstile widget using Cloudflare's
   official dummy pair without contacting Siteverify, public pages, the
   homepage's provider-attributed offline state with no legacy mock constants,
   and PostgreSQL persistence after a database-container replacement; and
8. tears the test stack down even after a failure.

For `main`, the same workflow contains a gated Hetzner VM deployment job that
depends on both jobs above. It is skipped unless the protected `production`
environment is selected and the repository variable
`HETZNER_VM_DEPLOY_ENABLED` is exactly `true`. Once enabled,
it publishes commit-SHA web and prediction images to GHCR, deploys the
content-addressed image digests returned by the registry, transfers
the image-only three-service deployment bundle over pinned-host-key SSH, takes
a pre-deploy PostgreSQL dump, waits for health/readiness, sends a self-addressed
SMTP message through the shared account-email sender, and automatically returns
to the previously recorded image digests when readiness or SMTP acceptance
fails. A release is recorded only after both checks succeed.
Pull requests never deploy, and a `main` deployment is never cancelled midway
by a newer workflow run.

Runtime credentials are not transferred by the workflow or stored in an image.
They remain in a mode-600 file on the VM. Host-level Caddy supplies trusted TLS
without adding a fourth application image, while Docker publishes the web port
only on `127.0.0.1` and keeps PostgreSQL and the prediction worker private.

The complete VM preparation, GitHub environment/secrets, Hetzner Network
Security Group, TLS, deployment, rollback and production-acceptance procedure is
in [`deploy/hetzner/README.md`](deploy/hetzner/README.md). The checklist was
accepted on 30 August 2026: GitHub Actions run `33301142951` deployed release
`7834c1fd74e3ec0c555989875eafdd0d54d9ac24` to
`https://stockvision.duckdns.org`. Keep the protected environment and deployment
gate enabled for normal `main` releases.

## Error responses

Every route already returning JSON (the stock/prediction/watchlist APIs) uses
a `{"error": "<code>"}` body. A global handler extends the same shape to every
other aborted request (404/403/409/413/429/...) whenever the client explicitly
prefers JSON — a JSON request body, or an `Accept` header that prefers
`application/json` over `text/html` — returning
`{"error": "<code>", "message": "<description>"}`. An ordinary browser page
load receives the shared Hebrew HTML error page with the original HTTP status.

## Main routes

| Route | Purpose |
|---|---|
| `/` | Landing page |
| `/register`, `/login`, `/logout` | Account registration and sessions |
| `/account`, `/account/delete` | Private account settings and permanent self-deletion |
| `/verify-email/<token>` | Email ownership confirmation |
| `/forgot-password`, `/reset-password/<token>` | Account recovery |
| `/stocks`, `/stocks/<symbol>` | Catalog and stock detail |
| `/symbols/request` | Symbol-only, authenticated request for an inactive catalog stock |
| `/watchlist` | Watched stocks and BUY-notification scope |
| `/notifications`, `/notifications/stocks/<symbol>/new` | Combined personal support history and price-rule management |
| `/reports/bug` | Authenticated, limited plain-text bug-report submission |
| `/forum`, `/forum/posts/<id>` | Forum index and threaded post |
| `/forum/uploads/<filename>` | Reference-checked serving of a validated, stored post image or MP4 video |
| `/chat`, `/chat/with/<user_id>` | Private conversation/contact list and one participant-scoped history |
| `/chat/contacts`, `/chat/with/<user_id>/messages` | Bounded contact search, direct-message send and cursor-based incremental history |
| `/chat/with/<user_id>/read`, `/chat/unread` | CSRF-protected read acknowledgement and generic unread state |
| `/chat/media/<message_id>` | Participant-only, private/no-store serving of one validated message attachment |
| `/classify`, `/api/classify` | TA-facing PNG/JPEG classifier upload API with strict MIME and byte validation |
| `/classifier/stats`, `/api/classifier/stats` | Process-local classifier success/failure counters |
| `/admin` | Open bug reports plus symbol/user administration |
| `/notifications/buy-signals/follow-all`, `/notifications/buy-signals/unfollow-all` | Rate-limited persistent user controls for grouped future BUY signals across every stock |
| `/health/live`, `/status` | Liveness and readiness |

## Operational notes

- Only the web port should be published. Do not expose PostgreSQL or the worker.
- The classifier upload API accepts only a multipart file field named `file`
  whose declared MIME and decoded bytes are PNG or JPEG. Empty uploads, missing
  or wrong field names, text bytes, unsupported declared MIME types, and GIF
  bytes disguised as PNG/JPEG are rejected before any score is returned. Images
  are also capped at 40,000,000 pixels and 8,192 pixels on either side, so tiny
  files that declare huge dimensions fail closed before scoring.
- Production images are identified by a full Git commit SHA. Do not deploy the
  mutable `main` tag manually; it exists only as a convenient registry pointer.
- Keep the GitHub `production` environment approval and pinned SSH host key in
  place. Runtime application secrets belong only in the VM's protected `.env`.
- The CD script retains named volumes and takes a local pre-deploy PostgreSQL
  dump. Configure encrypted off-host database and full forum/chat-media backups
  separately and complete a timed restore and known-good rollback drill.
- Maintain production-only credentials, periodic rotation and secret-scan
  evidence; never copy testing credentials into the VM configuration.
- Use a persistent shared rate-limit store (for example Redis) when horizontally
  scaling; the one-web-process deployment correctly uses its process-local
  store, while multiple web replicas would require a shared counter backend.
- Every non-infrastructure dynamic request is charged to short and sustained
  account plus source-IP budgets. Sensitive routes additionally have tighter
  user/account or submitted-identity and IP limits. Authentication identity
  keys are HMAC-pseudonymized. Database-backed caps additionally protect
  watchlists (20), active price rules (10), pending symbol requests (10), open
  support requests (5), discussions (10/rolling 24 h), comments
  (10/user/discussion), and private-chat sends (200/user/rolling 24 h).
  Remaining production concerns are distributed-source traffic, polling/read
  amplification, accumulated inactive push endpoints, total media storage, and
  very large aggregate discussion or conversation histories; monitor these and
  add shared/edge quotas from measured use before public scale-out.
- Keep Turnstile enabled on the public registration route and restrict the
  widget to the deployment hostname in both Cloudflare and `.env`.
- Before placing the app behind Hetzner or another reverse proxy, configure and
  test the exact `TRUSTED_PROXY_HOPS` value and force every request through
  proxies that replace forwarded headers. The default is zero and ignores
  arbitrary `X-Forwarded-For`; without a correct trusted-proxy setup, client-IP
  rate limits and Turnstile's `remoteip` can see the proxy address instead of
  the visitor address.
- Run the worker as a single logical publisher or retain event idempotency when
  adding replicas.
- Add metrics/alerts for outbox backlog, failed mail/push deliveries, worker
  snapshot age, PostgreSQL capacity, HTTP errors, and rate-limit spikes.
- Back up and restore-test PostgreSQL on a defined schedule.
- Forum post media lives on the `forum-uploads` named volume, separate from the
  PostgreSQL data; back it up too, or move it to reference-aware object storage
  before running more than one `web` replica (a named volume is local to one
  host).
- Private chat media lives in a private `chat` subdirectory inside the existing
  `forum-uploads` named volume and is recoverable only together with the matching
  PostgreSQL message rows. Back up/restore the database and full upload volume
  consistently, or move private attachments to participant-authorized object
  storage before multiple hosts. Reconciliation must never make an attachment
  public merely because a filename exists.
- If ClamAV scanning is enabled, run `clamd` as a separately managed private
  service, keep its signatures current, firewall its unauthenticated TCP port,
  monitor `/status`, and test both forum/chat detection and fail-closed outage
  behavior.
  Do not expose clamd publicly or add it as an implied fourth application image.

The detailed risk register and recovery recommendations are integrated into
Section 5 of `docs/StockVision_Final_Project_Report.pdf`.

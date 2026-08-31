# Hetzner VM continuous deployment

This directory is the production deployment bundle used by GitHub Actions.
The application keeps the required three-service architecture: the two custom
images are published to GitHub Container Registry, and the VM runs those images
with the official PostgreSQL image. Caddy runs on the VM host, not as a fourth
application container.

The deployment job is controlled by `HETZNER_VM_DEPLOY_ENABLED`. The accepted
production configuration sets it to `true`; the job runs only for `main`, only
after the complete pytest and container-architecture jobs pass, and under the
protected GitHub `production` environment.

## 1. Prepare Hetzner

Create a supported Linux VM with a static public IP and DNS name. In the Hetzner
Cloud Firewall allow:

- TCP 22 for key-only administrator and GitHub-hosted-runner SSH;
- TCP 80 and 443 from the Internet; and
- no inbound rule for 5000, 5432, or the prediction worker.

Enable Hetzner backups or configure another tested off-VM backup destination.
The automatic pre-deploy database dumps are useful rollback evidence, but they
are on the same VM and are not an off-host backup.

Install Docker Engine from Docker's official repository, the Docker Compose
plugin, `curl`, `flock` (normally in `util-linux`), and Caddy. Create a dedicated
unprivileged deployment account, add only that account to the `docker` group,
and prepare the fixed deployment tree:

```bash
sudo install -d -m 0750 -o stockvision -g stockvision \
  /opt/stockvision/shared \
  /opt/stockvision/incoming \
  /opt/stockvision/releases \
  /opt/stockvision/backups
```

Membership in the Docker group is root-equivalent. Protect the account's SSH
key, disable password login, and do not reuse the key for ordinary users.

Private GHCR access uses the workflow run's short-lived `GITHUB_TOKEN`. The
workflow supplies it to `docker login` through SSH standard input immediately
before pulling the approved digests and logs out after the deployment. No
long-lived registry token is stored in the VM configuration.

Copy `production.env.example` to `/opt/stockvision/shared/.env`, replace every
placeholder, and secure it:

```bash
chmod 600 /opt/stockvision/shared/.env
```

Generate new production-only values. In particular, do not reuse testing SMTP,
database, Flask signing, VAPID, Turnstile, SSH, or GHCR credentials. Keep
`HTTPS_SECURITY_ENABLED=1`, `TURNSTILE_TEST_MODE=0`, and bind Turnstile to the
real hostname. `TRUSTED_PROXY_HOPS=1` is correct only for the documented single
host-level Caddy hop; retest it before adding another HTTP proxy.

Copy `Caddyfile.example` to `/etc/caddy/Caddyfile`, replace the hostname, reload
Caddy, and confirm that DNS, ports 80/443, and automatic TLS work. The app port
remains reachable only as `127.0.0.1:5000` on the VM.

## 2. Configure GitHub

Create a GitHub environment named `production`. Add a required reviewer and,
when practical, a wait timer. Protect `main` and require both existing CI jobs.

Add these environment secrets:

| Secret | Value |
|---|---|
| `HETZNER_VM_HOST` | DNS name or static public IP |
| `HETZNER_VM_USER` | Dedicated deployment account, for example `stockvision` |
| `HETZNER_VM_SSH_PRIVATE_KEY` | Private key for that account |
| `HETZNER_VM_KNOWN_HOSTS` | Pinned OpenSSH host-key line collected through a separately verified channel |

Add these environment variables:

| Variable | Value |
|---|---|
| `HETZNER_VM_SSH_PORT` | SSH port; defaults to `22` when omitted |
| `PRODUCTION_URL` | Public HTTPS URL shown on the deployment |

Add this repository variable (not an environment variable):

| Variable | Value |
|---|---|
| `HETZNER_VM_DEPLOY_ENABLED` | Leave absent/`false` until preparation is complete, then set `true` |

GitHub evaluates the deployment job's `if` condition before loading variables
from the selected environment, so the enable switch must be repository-scoped.

The workflow deliberately does not run `ssh-keyscan`; deployment stops if the
pinned host key does not match. Runtime application secrets stay only in the
VM's mode-600 `.env`, while GitHub's short-lived `GITHUB_TOKEN` publishes the
two commit-SHA-tagged images. Deployment uses the content-addressed `sha256`
digests returned by GHCR, so a later tag change cannot alter an approved release.

## 3. Deployment and rollback behavior

For an approved `main` run, the workflow rebuilds and publishes the tested web
and prediction images, copies this small deployment bundle over SSH, and invokes
`deploy.sh`. The script:

1. validates the image repositories, full commit SHA, tools, configuration,
   permissions, and production Compose model;
2. takes a custom-format PostgreSQL dump when a database is already running;
3. pulls the exact content-addressed image digests built for the commit and
   updates the three services;
4. waits for Compose health checks and verifies `/status` reports both
   `"status": "OK"` and `"ready": true`;
5. runs `flask --app main:app check-account-email` in the web container and
   requires the configured provider to accept one self-addressed message; and
6. records the commit only after readiness and SMTP acceptance succeed.

A file lock prevents overlapping releases. If an updated stack is unhealthy or
the live SMTP submission fails,
the script redeploys the previously recorded web/worker digests and checks
readiness again. A first deployment has no previous release state, so its failure
requires operator action. Database data and uploaded forum/chat media remain in
named volumes; the deployment never runs `compose down --volumes`.

Automatic image rollback does not restore a database dump. Restoring data is a
separate, destructive incident decision and should happen only when a reviewed
migration requires it. Test the documented backup/restore procedure on a
non-production copy before public use.

To inspect the VM after a deployment:

```bash
docker compose \
  --project-name stockvision \
  --env-file /opt/stockvision/shared/.env \
  --file /opt/stockvision/releases/COMMIT_SHA/docker-compose.hetzner.yml \
  ps
curl --fail https://stockvision.example.com/status
```

For a manual image rollback, run the retained script with a known-good full Git
SHA and the corresponding two GHCR digest references. The normal environment approval and audit
trail should be preferred whenever GitHub Actions remains available.

## 4. Production acceptance and recurring gates

The initial Hetzner acceptance completed on 30 August 2026. GitHub Actions run
`33301142951` passed the PostgreSQL test and three-service container jobs and
deployed release `7834c1fd74e3ec0c555989875eafdd0d54d9ac24`. Live inspection
verified healthy web, prediction and PostgreSQL services, ready `/status`,
Caddy HTTPS and HTTP redirect, protected mode-600 runtime/release files, a
same-release pre-deploy database dump, and no external access to ports 5000,
5432 or 3310.

Keep these recurring acceptance and hardening checks:

- external HTTPS, Caddy restart, exact trusted-proxy client-IP behavior, and
  Turnstile hostname validation;
- PostgreSQL and upload-volume off-host backup plus timed restore;
- known-good image rollback, including a deliberately unhealthy release;
- mailbox placement/bounce behavior beyond the deployment's real SMTP
  acceptance gate, mobile Web Push, prediction-worker freshness, and provider
  outage behavior;
- central logs, disk/database capacity, HTTP errors, notification backlog,
  rate limits, certificate expiry, backup failure, and worker-age alerts; and
- secret/image/history scanning and rotation of every testing credential.

The checked-in CD control makes deployment reproducible. This runbook does not claim
that off-host restore, central alert delivery, mobile Push/provider
acceptance or a deliberately unhealthy release rollback drill are complete;
they remain explicit hardening work outside the initial live acceptance.

# Production deployment

Single VPS, docker compose, images from ghcr (built by `.github/workflows/ci.yml`, natively for amd64 and arm64: the VPS pulls amd64, an Apple-silicon Mac pulls arm64).
Local dev is covered in [environments.md](environments.md); this is the prod stack. Step-by-step procedures: [runbook.md](runbook.md).

## What runs

`docker-compose.prod.yml`:

| Service | Exposure | Notes |
|---|---|---|
| `metalarchive-frontend` | `edge-apps` network | nginx + static build. `API_BASE_URL` env var is written to `/config.json` at start (empty = same origin). |
| `metalarchive-backend` | `edge-apps` network | gunicorn/uvicorn; scheduler polls Telegram every 15 min. |
| `migrate` | one-shot | `python -m db.migrate` before the backend starts (see below). |
| `db` | `127.0.0.1:5432` | TimescaleDB 2.22 / pg15 (includes pgvector), same as dev. |
| `prometheus` | `127.0.0.1:9091` | SSH-tunnel only (9091: the memes stack owns 9090 on this host). Scrapes `metalarchive-backend:8001/metrics`; evaluates `deploy/alerts.yml`. |
| `alertmanager` | `127.0.0.1:9093` | sends alerts to a Telegram bot and a heartbeat URL (required settings, see [runbook.md](runbook.md#alerts-stalled-scraper-backend-down-host-down)). |
| `backup` | none | `pg_dump -Fc` into `./backups` every `BACKUP_INTERVAL_HOURS`, pruned after `BACKUP_RETENTION_DAYS`. |

## Observability

Prometheus and Alertmanager run on the VPS (alerts must keep working when your laptop is off). **Grafana does not run on the VPS**: it runs on your machine and reads the VPS's Prometheus through an SSH tunnel.

```bash
ssh -N -L 9091:localhost:9091 <user>@<vps>                     # keep open
docker compose -f deploy/grafana-local/docker-compose.yml up -d   # http://localhost:3001, admin / admin (local only)
```

Grafana's state lives in a local Docker volume, so the VPS has nothing to back up for it. Port 3001 leaves 3000 free for the dev stack's Grafana. Alertmanager is at `ssh -L 9093:localhost:9093` as before.

## First deploy

```bash
git clone <repo> && cd metalarchive
cp .env.prod.example .env.prod        # fill it in
mkdir -p secrets                      # put stats_session.session.enc here (see below)
echo <ghcr token> | docker login ghcr.io -u <user> --password-stdin   # packages are private by default
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d
```

### Shared edge (HTTPS, hostname, login)

This stack publishes **no** 80/443. The VPS runs one shared Caddy (the `memes-edge` project, repo `wtain/memes`, `deploy/prod/edge/APPS.md`);
this app joins its Docker network `edge-apps` and the edge routes `$DOMAIN` to it. Service names on that network are shared by the whole
server, hence `metalarchive-backend` / `metalarchive-frontend`.

1. Cloudflare: add an `A` record for the subdomain (the value of `DOMAIN`) pointing at the VPS, proxy **off** ("DNS only"), before step 3.
2. Start the stack (above). It needs the external network `edge-apps` to exist (the edge project creates it).
3. `deploy/edge/install.sh` renders `deploy/edge/metalarchive.caddy.tmpl` from `.env.prod` (`DOMAIN`, `BASIC_AUTH_USER`, `BASIC_AUTH_HASH`)
   and hands the result to the edge's `install-site.sh`, which validates the whole edge configuration and reloads Caddy. The rendered file holds the hash and is deleted afterwards.
   The site file does what the old in-stack Caddy did: basic auth on everything, 404 for `/api/updater/*` and `/metrics`, `/api/*` and `/media/*` to the backend, the rest to the frontend.
   Run it again after changing the hostname, user or password.

### Telegram session

Prod uses **its own** session, because dev still scrapes occasionally and a session used from two IPs at once can be revoked by Telegram (`AUTH_KEY_DUPLICATED`).
Create it in an **empty scratch directory, not in the dev checkout**: `encryption_script.py` writes `secrets/stats_session.session.enc` relative to the current directory and would overwrite dev's.
```bash
mkdir -p ~/prod-session/secrets && cd ~/prod-session && cp <repo>/encryption_script.py .
python - <<'PY'   # needs telethon; use the repo's venv. Use the same TELEGRAM_API_ID/HASH/phone as dev
from telethon.sync import TelegramClient
TelegramClient("secrets/stats_session", <API_ID>, "<API_HASH>").start(phone="<PHONE>")   # asks for the login code (and the 2FA password)
PY
python encryption_script.py        # prints the key = ENCRYPTION_KEY for .env.prod; writes secrets/stats_session.session.enc
scp secrets/stats_session.session.enc <vps>:<app dir>/secrets/
rm -r ~/prod-session               # delete the plaintext session and the key's terminal history
```
Telegram lists the new session under Settings → Devices (name it so you can tell the two apart; terminating it from there logs prod out).
Keep plaintext sessions off the server. The `ENCRYPTION_KEY` in `.env.prod` is the new one, not dev's.

### Migrations

The alembic history cannot create a schema from nothing (its "baseline" is a diff against a database that already existed).
`db/migrate.py` handles that: on an **empty** database it creates the `vector` extension and all tables from the models and stamps
alembic at `head`; on a stamped database it runs `alembic upgrade head`; on a database that has tables but no `alembic_version`
it refuses and exits non-zero (so the backend does not start). The schema it creates was diffed against the dev database and is identical.

## Operating

```bash
dc="docker compose --env-file .env.prod -f docker-compose.prod.yml"
$dc pull && $dc up -d                       # deploy a new image tag (set IMAGE_TAG in .env.prod to pin)
$dc logs -f metalarchive-backend
# updater endpoints are blocked publicly; trigger them from inside (the image has no curl):
$dc exec metalarchive-backend python -c "import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8001/api/updater/update', method='POST')).status)"
ssh -N -L 9091:localhost:9091 <host>        # Prometheus for the local Grafana (see Observability below)
ssh -L 5433:localhost:5432 <host>           # prod database at localhost:5433
```

Restoring a backup: see [runbook.md](runbook.md#restore-from-a-backup) (restore into a fresh database and swap; in-place `--clean` is unreliable on the TimescaleDB image).

## Known gaps

- The app has no authentication of its own. Caddy gates the whole site with one shared basic-auth login (`BASIC_AUTH_USER`/`BASIC_AUTH_HASH`, required); there are no per-user accounts, roles or rate limiting. Basic auth only carries over to the API on the same origin, so keep `API_BASE_URL` empty.
- Backups live on the same VPS unless you set up the pull from your Mac: [runbook.md](runbook.md#off-host-backups-pull-to-your-mac). The `media` volume is not in the dumps; it is archived next to them as `media_latest.tar.gz`.

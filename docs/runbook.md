# Runbook

Step-by-step procedures for running and recovering the production stack and for syncing data between environments.
Background and design: [production.md](production.md), [sync.md](sync.md).

**Conventions.** On the server, from the repo directory:

```bash
dc="docker compose --env-file .env.prod -f docker-compose.prod.yml"
```

On your laptop, the same repo with `.env` loaded (`set -a; . ./.env; set +a`) and a `sync.yml` (copy of `sync.example.yml`).

**Verification status.** The sync tool, the restore-and-swap procedure and the migration bootstrap were run against real data copies.
The full production compose stack was also rehearsed locally with the ghcr images (restore, migrate, Caddy with an internal certificate, Grafana/Prometheus, backup container, restore of its dump).
What has not been run on a real host: public DNS and a Let's Encrypt certificate, a real Telegram scrape with the prod session, and off-host backups. Steps that depend on those are marked *(not yet exercised)*.

Contents: [Health check](#health-check) · [First deploy](#first-deploy) · [Deploy a new version](#deploy-a-new-version) · [Trigger a scrape](#trigger-a-scrape-by-hand) ·
[First sync: seed prod with dev history](#first-sync-seed-prod-with-dev-history) · [Routine sync](#routine-sync) · [Restore from a backup](#restore-from-a-backup) ·
[Restore drill](#restore-drill-rehearse-on-a-throwaway-instance) · [Off-host backups](#off-host-backups-pull-to-your-mac) · [Alerts](#alerts-stalled-scraper-backend-down-host-down) · [Undo a sync](#undo-a-sync) · [Troubleshooting](#troubleshooting)

---

## Health check

```bash
$dc ps                                              # everything Up; `migrate` exited 0
$dc logs migrate | tail -3                          # "[migrate] done"
curl -s -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/api/reports/freshness       # {"as_of": "..."}: time of the newest scrape
ls -lh backups | tail -3                            # a recent dump exists
```

`as_of` should never be older than ~20 minutes (the scheduler scrapes every 15). If it is stale: `$dc logs --tail 100 metalarchive-backend`, then see
[Troubleshooting](#troubleshooting). Grafana runs on your machine, not the VPS: [Observability](production.md#observability).

## First deploy

Prerequisites: a VPS with Docker + the compose plugin, a domain whose A/AAAA record points at it, ports 80 and 443 open, a GitHub token that can read packages.

1. **Get the code and config**
   ```bash
   git clone git@github.com:wtain/metalarchive.git && cd metalarchive
   cp .env.prod.example .env.prod && chmod 600 .env.prod     # fill every value
   mkdir -p secrets backups
   ```
   Use a URL-safe `DB_PASSWORD` (letters, digits, `-_.~`): it is embedded in connection URLs.
   Set `DOMAIN` (the subdomain, `smmetrics.ramiz.fyi`) and the site login: the app has no authentication of its own, the edge site file gates everything with basic auth
   and `deploy/edge/install.sh` refuses to render without a valid hash.
   `docker run --rm -it caddy:2-alpine caddy hash-password` prints a bcrypt hash; put it in `.env.prod` as `BASIC_AUTH_HASH='...'` **in single quotes** (it contains `$`),
   with `BASIC_AUTH_USER`. Use a long random password (Caddy does not rate-limit attempts). Keep the plaintext in your password manager.
2. **Create prod's own Telegram session** (never copy dev's: Telegram can revoke a session used from two IPs, and dev still scrapes occasionally). Steps in [production.md](production.md#telegram-session).
   The key it prints is a **new** `ENCRYPTION_KEY` for `.env.prod`; dev keeps its own.
3. **Log in to ghcr and start**
   ```bash
   echo <token> | docker login ghcr.io -u <github user> --password-stdin   # packages are private by default
   $dc up -d
   ```
   First start pulls large images (the backend includes torch) and the first scrape downloads ML models: allow several minutes. *(not yet exercised)*
4. **Publish it on the shared edge.** In Cloudflare add the `A` record for `$DOMAIN` (DNS only, proxy off), then run `deploy/edge/install.sh` on the VPS
   (details: [production.md](production.md#shared-edge-https-hostname-login)). The edge project must be running and `~/memes/deploy/prod` present (or set `EDGE_DIR`).
   Then `curl -I https://$DOMAIN/` should answer 401 and `curl -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/config.json` 200. *(not yet exercised against the real edge)*
5. **Check** with the [health check](#health-check). On an empty database `migrate` logs `empty database; creating schema from models and stamping head`.
6. **Link the packages to the repo** (GitHub → Packages → each image → settings) if the pull failed with "denied".
7. *(optional)* Seed prod with dev's history: [First sync](#first-sync-seed-prod-with-dev-history).

**If it goes wrong:** `$dc logs <service>`. Nothing is destructive at this stage; `$dc down` stops everything and keeps the volumes.

## Deploy a new version

CI publishes `latest` and `sha-<short>` for every merge to `master` (and the version for `v*` tags).

```bash
git pull
$dc pull
$dc up -d            # `migrate` runs first; the backend starts only if it succeeds
$dc ps && curl -s -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/api/reports/freshness
```

Take a manual dump first if the release contains a migration: `$dc exec backup pg_dump -Fc -f /backups/manual_$(date +%Y%m%d_%H%M).dump` (the `backup` service has the connection settings).

**Roll back the code:** set `IMAGE_TAG=sha-<previous>` in `.env.prod`, `$dc up -d`. This does **not** undo a migration. If the new release added one and the old code
cannot run on the new schema, restore the pre-release dump instead ([Restore](#restore-from-a-backup)) or run `$dc run --rm migrate alembic downgrade -1`
(only for migrations that have a tested `downgrade`; check the migration file first).

## Trigger a scrape by hand

The updater endpoints are blocked from the internet (Caddy returns 404). Call them from inside the container (the image has no `curl`):

```bash
$dc exec metalarchive-backend python -c "import urllib.request as u; print(u.urlopen(u.Request('http://localhost:8001/api/updater/update', method='POST')).status)"
```

Same for `update_tags`, `update_titles`, `update_embeddings`, `update_subscriber_lifecycle`. A scrape can take minutes; the scheduled one runs every 15 minutes
and there is no lock between the two, so avoid overlapping a manual run with the top of a quarter hour.

## First sync: seed prod with dev history

Do this once, after prod is up and has scraped. Prod's own scrapes and dev's old history then sit side by side; the merge is by timestamp (dev's runs arrive with `origin='dev'`).

**Do not run the first pull from your laptop through the SSH tunnel.** Measured on 2026-12-28: even the `--dry-run` took 57 minutes (2% CPU, all waiting on round trips), and a real pull
is one transaction that writes about 5 million rows through the same tunnel: any dropped connection throws the work away. Instead put a copy of dev **next to prod's database** and pull it there
(about 5 minutes, measured on the VPS and in a rehearsal). The tunnel is fine for routine pulls: they start from the saved cursors and move only new rows.

*What you get is a snapshot of dev as of the dump. Whatever dev scrapes afterwards comes with the next routine pull.*

**1. Dump dev (read-only on dev) and upload it.** On your Mac, in the repo folder:
```bash
docker exec metrics_database sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > backups/dev_seed.dump   # ~22 MB; "circular foreign-key" warnings are harmless
pg_restore --list backups/dev_seed.dump | wc -l                                                                   # sanity: a few hundred lines
scp backups/dev_seed.dump <user>@<vps>:metalarchive/backups/
```
The dump holds the whole history in plaintext: delete it on both ends when done.

**2. On the VPS: restore it into a temporary database** next to the live one (the live database is not touched). Prod and dev must be at the same alembic revision; the pull refuses otherwise.
```bash
cd ~/metalarchive && git pull
dc() { docker compose --env-file .env.prod -f docker-compose.prod.yml "$@"; }
set -a; . ./.env.prod; set +a
dc exec -T db psql -U $DB_USER -d $DB_NAME -Atc "select version_num from alembic_version"        # note it
dc exec -T db psql -U $DB_USER -d postgres -c "CREATE DATABASE dev_seed"
dc exec -T db pg_restore -U $DB_USER -d dev_seed --no-owner --exit-on-error < backups/dev_seed.dump
dc exec -T db psql -U $DB_USER -d dev_seed -Atc "select version_num from alembic_version; select count(*) from batch_runs"   # same revision as prod
```

**3. Dry run, then the real pull**, in a throwaway container next to the database (`deploy/seed/seed.sh` installs only what the CLI needs, at the backend image's versions):
```bash
deploy/seed/seed.sh pull dev --into prod --dry-run                        # counts per stream; nothing is written (about a minute)
deploy/seed/seed.sh pull dev --into prod --no-media --backup-dir /out     # backs up prod first into ./backups/pre_sync_*.dump, then merges, then recomputes the lifecycle stints
```
Read the dry run before the real one: posts and headers should be mostly `same`, nothing unexpected `updated`. If the container is killed for memory (`SEED_MEMORY`, default 3g) nothing was committed; raise it and rerun.
If a pull ever crashes *after* it committed, a repeat pull will not redo the derived lifecycle table (no new runs): run `deploy/seed/seed.sh --lifecycle`.

**4. Check** (on the VPS)
```bash
q() { dc exec -T db psql -U $DB_USER -d $DB_NAME -Atc "$1"; }
q "select coalesce(origin,'own')||' '||count(*) from batch_runs group by origin"      # dev <N>, own = prod's own scrapes
q "select count(*) from sync_cursors"                                                  # 7, one per stream
curl -s -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/api/reports/freshness           # still a recent as_of: prod's own scrape
```
and open the dashboard: the subscriber history and charts should reach back to dev's first scrape.

**5. Media.** `--no-media` because the files live on the machine that ran the CLI. Copy them (non-destructive: `cp -n` never overwrites):
```bash
rsync -a ./media/ <user>@<vps>:/tmp/dev-media/
ssh -t <user>@<vps> 'sudo docker run --rm -v metalarchive_media:/dest -v /tmp/dev-media:/src alpine cp -rn /src/. /dest/ && sudo rm -rf /tmp/dev-media'
```
Then check that every file the database references is in the volume (**`LC_ALL=C` on both sorts**, otherwise `comm` complains and miscounts). The first time, 5 of 145 files were missing after the copy; repeating the rsync fixed it:
```bash
export LC_ALL=C
q "select file_name from posts_images union select file_name from subscriber_photos" | sort -u > /tmp/ref.txt
sudo docker run --rm -v metalarchive_media:/m alpine ls /m | sort > /tmp/have.txt
comm -23 /tmp/ref.txt /tmp/have.txt | wc -l      # 0 = nothing missing; `comm -23 ... | head` names the files
rm /tmp/ref.txt /tmp/have.txt
```

**6. Clean up** once 4 and 5 look right (keep the `pre_sync_*` dump for a few days):
```bash
dc exec -T db psql -U $DB_USER -d postgres -c "DROP DATABASE dev_seed"
rm backups/dev_seed.dump          # on the VPS and on your Mac
```

**If it fails midway:** nothing was committed (one transaction); fix the cause and run it again. To undo a completed pull: [Undo a sync](#undo-a-sync).

Verified: the whole procedure on a stand-in for prod (2026-12-28 and again 2026-12-29 with the committed scripts): restore, pull (about 5 minutes), repeat pull moves nothing, and the pulled
copy matched the snapshot (run, metric and subscriber counts, view/comment sums, tags, embeddings, lifecycle stints, time range); on the real VPS the pull applied 33,206 runs with `origin='dev'`.

## Routine sync

Measured on 2026-12-29 over the SSH tunnel: an incremental `dev -> prod` dry run took **12 s**, `prod -> dev` **6 s**. The 57-minute figure in [First sync](#first-sync-seed-prod-with-dev-history) is only for the very first pull (no cursors yet).

**One-time setup on your Mac**
1. `sync.yml` in the repo root (git-ignored; start from `sync.example.yml`) with `dev` (`url: ${SYNC_DATABASE_URL}`, `media_path: ./media`) and `prod`
   (`url: postgresql://<DB_USER>:${PROD_DB_PASSWORD}@localhost:5433/<DB_NAME>`, `media_url: https://<DOMAIN>/media`, `media_user: ${PROD_MEDIA_USER}`, `media_password: ${PROD_MEDIA_PASSWORD}`).
2. `myenv` active, and dev's `.env` loaded (`set -a; . ./.env; set +a`) so `SYNC_DATABASE_URL` is set.

**Each time**
```bash
ssh -f -N -L 5433:localhost:5432 <user>@<vps>      # prod's database is bound to the VPS's loopback; skip if a tunnel on 5433 is already open
read -s PROD_DB_PASSWORD && export PROD_DB_PASSWORD  # the DB_PASSWORD value from the VPS's .env.prod; never put it in sync.yml
export PROD_MEDIA_USER=<site login user>; read -s PROD_MEDIA_PASSWORD && export PROD_MEDIA_PASSWORD   # for media from prod
set -a; . ./.env; set +a
python -m sync status --into prod                   # connectivity + cursors
python -m sync pull dev --into prod --dry-run --no-media   # what would move; nothing is written
python -m sync pull dev --into prod --no-media
python -m sync pull prod --into dev --dry-run
python -m sync pull prod --into dev
```
Close the tunnel when done (`pkill -f 'ssh -f -N -L 5433'` only if you started it for this).

What to expect:
- `dev -> prod` needs `--no-media`: prod's media lives in a Docker volume on the VPS, not at a path the CLI can write. Copy new files with the commands in [First sync](#first-sync-seed-prod-with-dev-history) step 5 (`cp -n` never overwrites). Only needed when dev scraped new subscriber photos.
- `prod -> dev` fetches new media over `media_url`, which is behind basic auth: put the site login in `sync.yml` as `media_user: ${PROD_MEDIA_USER}` / `media_password: ${PROD_MEDIA_PASSWORD}` and export both next to `PROD_DB_PASSWORD`
  (`read -s PROD_MEDIA_PASSWORD && export PROD_MEDIA_PASSWORD`). A wrong login stops the pull with a clear error; files dev already has are never re-fetched. Dry runs don't download, so they don't test the login: the first real pull does.
  Fallback without a login: unpack the nightly archive from the [off-host backups](#off-host-backups-pull-to-your-mac) into dev's media directory (never overwrites): `tar -xzkf ~/metalarchive-backups/media_latest.tar.gz -C media`.
- The first `prod -> dev` pull has no cursors yet, so it re-reads everything and reports posts, headers, tags and photos as "updated" (the dry run on 2026-12-29 showed 68 / 66 / 457 / 71). These are rows that came from dev and carry newer `updated_at` values on prod, not new content; later pulls move only what changed.
- Dry runs are always safe. A real pull first runs `pg_dump` of the target into `./backups` (`--backup-dir`; `--no-backup` skips it, but prod already has its own nightly dump), then writes in one transaction, so a failure changes nothing. A dump of prod through the tunnel has not been timed yet.

Rules of thumb:
- Run `--dry-run` first when something unusual happened (restore, long gap, schema change).
- With more than two environments, sync every pair directly; data is **not** relayed through a third environment.
- Deleted tags are not propagated and can reappear from the other side.
- Runs from the last 10 minutes on the peer are deliberately skipped (they may still be being written); the next pull picks them up.
- A pull never changes the peer. Losing a cursor is safe: the next pull re-reads more but cannot duplicate.

## Restore from a backup

Backups: `./backups/metrics_<UTC timestamp>.dump` (the `backup` service) and `pre_sync_*.dump` (written by `python -m sync pull` before it writes).
Do **not** use `pg_restore --clean` in place: on the TimescaleDB image it prints extension errors and is unreliable. Restore into a fresh database and swap
(this procedure was run end to end on a copy of the dev data).

```bash
set -a; . ./.env.prod; set +a
dump=backups/metrics_<timestamp>.dump

# 1. restore into a new database next to the live one
$dc exec -T db psql -U $DB_USER -d postgres -c "CREATE DATABASE restore_tmp"
$dc exec -T db pg_restore -U $DB_USER -d restore_tmp --no-owner < $dump
$dc exec -T db psql -U $DB_USER -d restore_tmp -c "SELECT count(*) FROM batch_runs"     # sanity check

# 2. stop everything that writes, drop remaining connections, swap names
$dc stop metalarchive-backend backup
$dc exec -T db psql -U $DB_USER -d postgres -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$DB_NAME' AND pid <> pg_backend_pid()"
$dc exec -T db psql -U $DB_USER -d postgres -c "ALTER DATABASE $DB_NAME RENAME TO ${DB_NAME}_broken"
$dc exec -T db psql -U $DB_USER -d postgres -c "ALTER DATABASE restore_tmp RENAME TO $DB_NAME"

# 3. restart (Postgres asks for a restart of TimescaleDB's background workers after a rename)
$dc restart db && $dc up -d
```

Keep `${DB_NAME}_broken` until you are sure; drop it later with `DROP DATABASE ${DB_NAME}_broken`. A restore brings back the schema as of the dump; `migrate`
upgrades it on the next `up` if the code is newer. After restoring, the sync cursors come back with it, so the next pull continues from that point and
re-reads whatever the restore lost.

## Restore drill (rehearse on a throwaway instance)

Do this before relying on backups, and after any change to the backup or compose setup. It never touches the live database. Run it on a laptop or any
machine with Docker; it was done this way on 2026-12-24 with a dev dump and with a dump written by the `backup` container.

```bash
# 1. a fresh instance of the production image, on a spare port
docker run -d --name drill_db -e POSTGRES_USER=drill -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=metalarchive \
  -p 55434:5432 timescale/timescaledb:2.22.0-pg15
until docker exec drill_db pg_isready -U drill -d metalarchive; do sleep 2; done; sleep 4   # the image restarts once during init

# 2. restore the newest backup; --exit-on-error makes any problem fail loudly
docker exec -i drill_db pg_restore -U drill -d metalarchive --no-owner --exit-on-error < backups/metrics_<timestamp>.dump

# 3. the schema revision and row counts must match what you expect
docker exec drill_db psql -U drill -d metalarchive -Atc "SELECT version_num FROM alembic_version; SELECT count(*) FROM batch_runs"
```

Then run the real backend against the restored copy and compare it with the live one (same URL paths, same bytes), with `SYNC_DATABASE_URL` and
`DATABASE_URL` pointing at port 55434:

```bash
LOG_PATH=. uvicorn backend:app --port 8012 --env-file <env file for the drill>
for p in /api/reports/freshness /api/reports/summary /api/posts/posts /api/reports/top \
         '/api/subscribers/count-over-time?period=weekly' /api/subscribers/lifecycle; do
  [ "$(curl -s "http://127.0.0.1:8012$p" | md5sum)" = "$(curl -s -u "$BASIC_AUTH_USER:<password>" "https://$DOMAIN$p" | md5sum)" ] && echo "same $p" || echo "DIFFERS $p"
done
```

Expect identical bodies except for data written after the dump (typically `freshness` and the latest points). Clean up with `docker rm -f drill_db`.

Notes from the rehearsals:
- `pytest` is **not** a restore check: the suite uses throwaway schemas and never reads the restored data. The API comparison is.
- `pg_dump` prints "circular foreign-key constraints" warnings for TimescaleDB's `hypertable`, `chunk` and `continuous_agg` catalog tables. They are harmless; the dump restores.
- A dump is only as new as its revision: check `alembic_version` in step 3. The `backup` service starts after `migrate` finishes, so a first dump is already at head.
- To rehearse the whole compose stack locally, copy `docker-compose.prod.yml`, change the project `name`, host ports (5432, 3000, 9093) and the `./backups`/`./secrets` mounts,
  create the `edge-apps` network, run a throwaway Caddy on it with the rendered site file (served as `http://<domain>` and tested with a `Host:` header), and use a dummy `ENCRYPTION_KEY`. The ghcr images are multi-arch (amd64 + arm64), so Apple Silicon runs them natively. Tags published before the multi-arch build are **amd64 only**: with one of those add
  `platform: linux/amd64` and expect a slow first request (about 12 s) under emulation.

## Off-host backups (pull to your Mac)

The `backup` service keeps dumps on the VPS disk, which does not survive losing the VPS. `deploy/pull-backups.sh` runs on your Mac and **pulls** new dumps over SSH,
so the VPS holds no credentials for the backup host: a compromised VPS cannot delete or alter the copies. Each dump is verified before it is kept, and retention is tiered:
newest dump per day for 14 days, per ISO week for 8 weeks, per month for 12 months (about 35 dumps, under 1 GB at today's size).
The dumps contain post text and the whole subscriber history in plaintext: keep them on an encrypted disk (FileVault).

**1. On the VPS: a read-only user.** `rrsync` limits the key to reading the backups directory (in rsync 3.2.5 and later it is a Python script, so the VPS needs `python3`).

```bash
sudo apt install rsync python3
sudo adduser --disabled-password --gecos '' backup-reader
sudo -u backup-reader mkdir -p ~backup-reader/.ssh
# paste the public key from step 2; adjust the rrsync path (`which rrsync`) and the backups directory
echo 'restrict,command="/usr/bin/rrsync -ro /srv/metalarchive/backups" ssh-ed25519 AAAA... metalarchive-backup-pull' \
  | sudo -u backup-reader tee ~backup-reader/.ssh/authorized_keys
sudo chmod 600 ~backup-reader/.ssh/authorized_keys
ls -ld /srv/metalarchive/backups && ls -l /srv/metalarchive/backups | head -3   # directory and dumps must be world-readable (0755 / 0644)
```

**2. On your Mac: key, first connection, first pull.**

```bash
ssh-keygen -t ed25519 -N '' -f ~/.ssh/metalarchive_backup -C metalarchive-backup-pull   # no passphrase: it runs unattended, and the VPS side limits it to reading
cat ~/.ssh/metalarchive_backup.pub                                                      # -> step 1
ssh -i ~/.ssh/metalarchive_backup -o IdentitiesOnly=yes backup-reader@<vps>             # accepts the host key; "rrsync error: ... does not run rsync" is the expected answer

export BACKUP_SSH_TARGET=backup-reader@<vps> BACKUP_SSH_KEY=~/.ssh/metalarchive_backup
deploy/pull-backups.sh            # first run fetches everything the VPS still has
deploy/pull-backups.sh --status   # exit 0 = last successful pull is under BACKUP_MAX_AGE_HOURS (default 36) old
```

**3. Schedule it.** Copy `deploy/com.metalarchive.pull-backups.plist.example` to `~/Library/LaunchAgents/com.metalarchive.pull-backups.plist`, fill in your user, host and paths,
and `launchctl bootstrap gui/$(id -u) <that file>`. It runs at 04:30 and 16:30; a run missed while the Mac slept happens on wake. The log is `~/Library/Logs/metalarchive-pull-backups.log`.
With `BACKUP_NOTIFY=1` a failed run shows a macOS notification. Add `deploy/pull-backups.sh --status` to anything you already look at (a shell prompt, a weekly reminder):
a Mac that is off for days is the main way this setup silently stops protecting you.

**What it does and does not do**
- Only completed dumps are fetched (`*.tmp` files are in progress). Files are downloaded to `.incoming/`, checked (non-empty, `PGDMP` header, and `pg_restore --list` if installed) and only then moved next to the others.
- A dump that fails verification is moved to `quarantine/`, the run exits 1 and **no** `last_success` is recorded, but newer good dumps are still stored. It is retried every run while it exists on the VPS.
  To acknowledge a known-bad dump, `echo <file name> >> ~/metalarchive-backups/seen.txt`.
- Names that were pruned are remembered in `seen.txt`, so they are not fetched again. Retention only ever deletes `metrics_<timestamp>.dump` files in the local directory.
- Media: the `backup` service also writes `media_latest.tar.gz` (the `media` volume, one rolling archive written atomically; files are only ever added). The pull fetches it every run, checks that `tar -tzf` lists it, and replaces `~/metalarchive-backups/media_latest.tar.gz`; a bad download keeps the previous copy and fails the run. Not pruned (retention only touches dumps).
  Restore into the volume: `docker run --rm -v metalarchive_media:/m -v "$PWD":/b alpine tar -xzf /b/media_latest.tar.gz -C /m` (then `docker compose ... restart metalarchive-backend` is not needed; files are served from disk).
- Restoring from a pulled dump is the same as any other: [Restore drill](#restore-drill-rehearse-on-a-throwaway-instance), then [Restore from a backup](#restore-from-a-backup).

Verified (2026-12-25, against a container acting as the VPS with a restricted `rrsync -ro` key, Mac `openrsync` as the client): first and repeat pulls, `.tmp` skipped,
corrupt / empty / non-pg_dump files quarantined without blocking the good one, unreachable host, stale `--status`, pruned dumps not re-fetched, concurrent run refused,
and that the key can neither write, escape the directory, nor open a shell. Then on the real VPS (2026-12-29): pull, repeat pull, and the launchd job (`kickstart`, then `--status`) all worked.

**Without sudo on the VPS.** The dedicated `backup-reader` user is optional: the restriction lives in the key, not the account. Append one line to the existing user's `~/.ssh/authorized_keys`
(`restrict,command="/usr/bin/rrsync -ro /home/<user>/metalarchive/backups" ssh-ed25519 AAAA... metalarchive-backup-pull`) and use `BACKUP_SSH_TARGET=<user>@<vps>`.
That is how prod is set up today; the trade-off is that a leaked key is tied to your login account name, though it can still only read the backups.

## Alerts (stalled scraper, backend down, host down)

Prometheus evaluates `deploy/alerts.yml`; Alertmanager sends notifications to a Telegram bot and pings an external heartbeat URL. All three settings are required in `.env.prod`
(the stack refuses to start without them): `ALERT_TELEGRAM_BOT_TOKEN`, `ALERT_TELEGRAM_CHAT_ID`, `ALERT_HEARTBEAT_URL`.

| Alert | Fires when | Usually means |
|---|---|---|
| `ScrapeStale` | newest **own** batch run is older than 1 h (for 5 min) | Telegram session revoked or wrong `ENCRYPTION_KEY`, scheduler crashed, database errors: `$dc logs --tail 200 metalarchive-backend` |
| `NeverScraped` | backend and DB are fine but there is no own run, for 1 h | fresh deploy whose first scrape never succeeded |
| `FreshnessQueryFailing` | the backend cannot query the database for 10 min | db container down or unreachable |
| `BackendDown` | Prometheus cannot scrape `/metrics` for 5 min | backend container down or crashing |
| `Watchdog` | always (never notifies you) | forwarded to the heartbeat URL every 5 min; **when the pings stop, the heartbeat service alerts you**: host or monitoring stack is down |

Only this environment's own scrapes count: runs pulled in by `python -m sync` carry an `origin` and are ignored, so syncing a peer's newer data cannot hide a stalled scheduler.
The gauge is `smmetrics_last_scrape_timestamp_seconds` (computed from the database on every `/metrics` request); `smmetrics_freshness_query_ok` is 0 when that query fails.

**Set up once**
1. Telegram: message `@BotFather` -> `/newbot`, copy the token. This bot only sends alerts; it has nothing to do with the scraper's session. Send your new bot any message
   (or add it to a group and write there), then open `https://api.telegram.org/bot<token>/getUpdates` and read `chat.id` (an integer, negative for groups).
2. Heartbeat: create a check at healthchecks.io (or similar) with period 5 min and grace 10-15 min, notifications to you, and copy its ping URL.
3. Put the three values in `.env.prod`, `$dc up -d`. Test the whole path without waiting for a failure: `$dc stop metalarchive-backend` and wait ~10 min for `BackendDown`
   (then `$dc start metalarchive-backend`; you get a RESOLVED message within about 5 min). Alertmanager's UI is on `127.0.0.1:9093` (SSH tunnel) to see or silence alerts.

**Changing the rules:** `deploy/alerts_test.yml` holds unit tests. Run them after every edit:
`docker run --rm --entrypoint promtool -v "$PWD/deploy:/d" prom/prometheus:v3.5.0 test rules /d/alerts_test.yml`.

Verified (2026-12-25): rules by `promtool test rules` (healthy, stalled, never scraped, backend down, DB unreachable, plus mutation checks); end to end with the real Prometheus and Alertmanager
containers from this compose file, the new backend on a database whose newest own run was 3 h old, and a local stand-in for Telegram and the heartbeat service: the ALERT message arrived with the right text,
heartbeat pings arrived every 5 min, and a fresh run produced RESOLVED about 5 min later (the `group_interval`). *(Not exercised: the real Telegram API and a real heartbeat service.)*

## Undo a sync

A pull is one transaction, so a *failed* pull needs no cleanup. To undo a *completed* one, restore the `pre_sync_<target>_from_<peer>_<timestamp>.dump` that it wrote
into `backups/` (on the machine that ran the CLI) using the procedure above, against the target database. This also rolls back anything that target wrote since
(scrapes, edits); if that matters, restore into a side database and copy back only what you need.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `migrate` exits non-zero: "database has tables … but no alembic_version" | Database was created some other way | Stamp it (`$dc run --rm migrate alembic stamp <revision>`) if its schema is known, or restore a dump. Do not let it guess. |
| Backend stays down, `migrate` log shows an error | Failed migration | `$dc logs migrate`; fix forward, or roll back to the previous image **and** restore the pre-release dump ([Deploy](#deploy-a-new-version)). |
| `as_of` is stale (you should have received a `ScrapeStale` message: [Alerts](#alerts-stalled-scraper-backend-down-host-down)) | Scraper failing | `$dc logs --tail 200 metalarchive-backend`. Telegram errors (`AUTH_KEY_DUPLICATED`, revoked session) mean the session was used elsewhere: create a new one ([First deploy](#first-deploy) step 2). Decrypt errors: wrong `ENCRYPTION_KEY` for the `.enc` file. |
| Browser TLS error / `502` / `refused: ...` from `install.sh` *(not yet exercised)* | DNS not pointing at the host (or Cloudflare proxy on), container not on `edge-apps`, or the hostname is already served by another site | `dig $DOMAIN`; `docker logs memes-edge-caddy-1`; `docker network inspect edge-apps` lists `metalarchive-backend`/`-frontend`; `docker exec memes-edge-caddy-1 wget -qO- http://metalarchive-backend:8001/`. See `APPS.md` in `wtain/memes`. |
| Browser keeps asking for a password / 401 on every call | Wrong `BASIC_AUTH_USER`/password, or the hash in the installed site file is wrong | `deploy/edge/install.sh` refuses a hash that is not a 60-character bcrypt hash; if you edited `.env.prod`, run it again. `BASIC_AUTH_HASH` must be single-quoted in `.env.prod`. Regenerate with `caddy hash-password`. |
| Dashboard loads but shows no data / network errors | Frontend pointing at the wrong API | `curl -u "$BASIC_AUTH_USER:<password>" https://$DOMAIN/config.json` should be `{"apiBaseUrl": ""}` (same origin). Fix `API_BASE_URL` in `.env.prod`, `$dc up -d metalarchive-frontend`. |
| Images 404 in the dashboard | Media volume empty | Expected until posts are scraped or media is copied ([First sync](#first-sync-seed-prod-with-dev-history)). |
| `docker compose pull`: "denied" | Not logged in to ghcr, or packages not linked to the repo | `docker login ghcr.io`; link the packages (First deploy step 6). |
| sync: `schema versions differ` | One side is behind | `alembic upgrade head` on the older one (prod does it on `up`), then retry. |
| sync: `pg_dump failed … server version mismatch` | Local `pg_dump` older than the server | Install a client at least as new as the server (Postgres 15), or `--no-backup` if you have a fresh dump. |
| sync: `connection refused` to `localhost:5433` | Tunnel not open | `ssh -L 5433:localhost:5432 <host>`. |
| sync: media `missing_at_source` > 0 | The peer's row exists but its file doesn't | Reported, not fatal; the rows are pulled. Re-run later or copy the file by hand. |
| sync: pulled nothing though the peer has new runs | They are within the 10-minute margin, or the peer's own runs are not its own (they came from a third environment) | Wait, or lower `--margin-minutes`; pull from the environment that scraped them. |
| `/api/updater/*` returns 404 from outside | By design | [Trigger a scrape by hand](#trigger-a-scrape-by-hand). |
| Disk filling up | Backups, Prometheus (60-day retention), Docker images | `du -sh backups`; lower `BACKUP_RETENTION_DAYS`; `docker image prune`. Copy `./backups` off the host regularly: they live on the same disk as the database. |

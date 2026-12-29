#!/usr/bin/env bash
# Run the sync CLI on the VPS, next to the database, in a throwaway container (docs/runbook.md, "First sync").
# From the app directory (needs .env.prod and the running stack):
#   deploy/seed/seed.sh pull dev --into prod --dry-run
#   deploy/seed/seed.sh pull dev --into prod --no-media --backup-dir /out
#   deploy/seed/seed.sh --lifecycle
# `dev` is the database dev_seed (restored from a dump of dev), `prod` the live one. Pre-sync dumps land in ./backups.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
[ -f .env.prod ] || { echo "seed.sh: run from the app directory with .env.prod" >&2; exit 1; }
set -a; . ./.env.prod; set +a
NETWORK="${SEED_NETWORK:-metalarchive_appnet}"
docker network inspect "$NETWORK" >/dev/null 2>&1 || { echo "seed.sh: network $NETWORK not found (is the stack up? set SEED_NETWORK)" >&2; exit 1; }
exec docker run --rm --network "$NETWORK" --memory "${SEED_MEMORY:-3g}" \
  -v "$PWD":/app:ro -v "$PWD/deploy/seed":/seed:ro -v "$PWD/backups":/out -w /app \
  -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/app \
  -e DB_USER -e DB_PASSWORD -e DB_NAME \
  -e SYNC_DATABASE_URL="postgresql://$DB_USER:$DB_PASSWORD@db:5432/$DB_NAME" \
  -e DATABASE_URL="postgresql+asyncpg://$DB_USER:$DB_PASSWORD@db:5432/$DB_NAME" \
  python:3.11-slim sh /seed/inside.sh "$@"

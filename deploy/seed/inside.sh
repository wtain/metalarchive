#!/bin/sh
# Runs INSIDE the throwaway python:3.11-slim container started by seed.sh.
#   inside.sh <sync args...>        python -m sync --config /seed/sync.yml <args>
#   inside.sh --lifecycle           recompute subscriber_lifecycle_stints only
set -e
apt-get update -qq >/dev/null 2>&1 && apt-get install -y -qq postgresql-client >/dev/null 2>&1   # pg_dump for the pre-sync backup
# Only what the sync CLI and the lifecycle recompute import (not torch & co.), at the versions the backend image uses.
pip install -q --disable-pip-version-check $(grep -iE '^(sqlalchemy|psycopg2-binary|pyyaml|pgvector|numpy|pandas|python-dateutil|pytz|tzdata|six|greenlet|python-dotenv|asyncpg)==' /app/requirements.txt) >/dev/null 2>&1
if [ "$1" = "--lifecycle" ]; then
  python -c "
from storage_client.db_sync import SessionLocal
from storage_client.subscribers import update_subscriber_lifecycle
s = SessionLocal(); update_subscriber_lifecycle(s); s.commit(); print('lifecycle recomputed')"
else
  python -m sync --config /seed/sync.yml "$@"
fi

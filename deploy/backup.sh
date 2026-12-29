#!/bin/sh
# Periodic pg_dump (custom format, restorable with pg_restore) with retention.
# Connection settings come from the standard PG* env vars.
set -eu

INTERVAL_HOURS="${BACKUP_INTERVAL_HOURS:-24}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"

while true; do
  file="/backups/metrics_$(date -u +%Y%m%d_%H%M%S).dump"
  echo "[backup] dumping to $file"
  if pg_dump -Fc -f "$file.tmp"; then
    mv "$file.tmp" "$file"
    echo "[backup] done: $(du -h "$file" | cut -f1)"
    # prune dumps older than the retention window
    find /backups -name 'metrics_*.dump' -mtime +"$RETENTION_DAYS" -print -delete
    # media (profile photos): files are only ever added, so one rolling archive is
    # enough. Written to a temp name and renamed, so a pull never sees half of it.
    # A failure here is reported but never fails the database dump above.
    if [ -d /media ]; then
      if tar -czf /backups/media_latest.tar.gz.tmp -C /media . && mv /backups/media_latest.tar.gz.tmp /backups/media_latest.tar.gz; then
        echo "[backup] media: $(du -h /backups/media_latest.tar.gz | cut -f1)"
      else
        rm -f /backups/media_latest.tar.gz.tmp; echo "[backup] media archive FAILED" >&2
      fi
    fi
  else
    echo "[backup] FAILED" >&2
  fi
  sleep "$((INTERVAL_HOURS * 3600))"
done

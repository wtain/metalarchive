#!/usr/bin/env bash
# Install (or update) this app's site file on the shared edge Caddy.
# Run on the VPS from the app directory, after the stack is up:
#
#   deploy/edge/install.sh [path/to/.env.prod]
#
# Renders the site file with the password hash into a private temp file, hands it
# to the edge's install-site.sh (which validates the whole edge config and reloads
# Caddy; a refused file changes nothing) and removes the temp file.
# EDGE_DIR: the edge checkout (default ~/memes/deploy/prod).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${1:-.env.prod}"
EDGE_DIR="${EDGE_DIR:-$HOME/memes/deploy/prod}"
INSTALL="$EDGE_DIR/host/install-site.sh"
[ -f "$INSTALL" ] || { echo "install: $INSTALL not found (set EDGE_DIR)" >&2; exit 1; }
umask 077
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
python3 "$HERE/render_site.py" "$ENV_FILE" > "$TMP/metalarchive.caddy"
chmod 644 "$TMP/metalarchive.caddy"; chmod 755 "$TMP"   # root-run docker must read it
if [ "$(id -u)" = 0 ]; then bash "$INSTALL" metalarchive "$TMP/metalarchive.caddy"
else sudo bash "$INSTALL" metalarchive "$TMP/metalarchive.caddy"; fi

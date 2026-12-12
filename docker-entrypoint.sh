#!/bin/sh
# PriceScout Entrypoint
#  - legt Datenverzeichnis an und setzt Besitzer (PUID/PGID, z.B. Unraid 99:100)
#  - stellt beim ersten Start eine SearXNG-Konfiguration mit zufälligem Secret bereit
#  - startet die App OHNE Root-Rechte
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
DATA_DIR="${DATA_DIR:-/data}"

mkdir -p "$DATA_DIR"

SX_DIR="${SEARXNG_CONFIG_DIR:-$DATA_DIR/searxng}"
if [ "${SEARXNG_PROVISION:-true}" = "true" ]; then
  mkdir -p "$SX_DIR"
  if [ ! -f "$SX_DIR/settings.yml" ]; then
    SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
    sed "s/__SEARXNG_SECRET__/$SECRET/" /app/searxng/settings.yml > "$SX_DIR/settings.yml"
    chmod 0644 "$SX_DIR/settings.yml"
    echo "SearXNG-Konfiguration angelegt: $SX_DIR/settings.yml"
  fi
  chmod 0755 "$SX_DIR"
fi

if [ "$(id -u)" = "0" ]; then
  # Nur das App-Verzeichnis übernehmen, SearXNG-Ordner bleibt lesbar für den SearXNG-Container
  find "$DATA_DIR" -maxdepth 1 ! -path "$SX_DIR" -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all "$@"
fi
exec "$@"

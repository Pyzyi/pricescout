#!/bin/sh
# PriceScout Entrypoint
#  - legt Datenverzeichnis an und setzt Besitzer (PUID/PGID, z.B. Unraid 99:100)
#  - stellt eine SearXNG-Konfiguration mit zufälligem Secret bereit (und aktualisiert sie)
#  - startet die App OHNE Root-Rechte
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
DATA_DIR="${DATA_DIR:-/data}"

mkdir -p "$DATA_DIR"

SX_DIR="${SEARXNG_CONFIG_DIR:-$DATA_DIR/searxng}"
if [ "${SEARXNG_PROVISION:-true}" = "true" ]; then
  mkdir -p "$SX_DIR"
  TEMPLATE=/app/searxng/settings.yml
  TARGET="$SX_DIR/settings.yml"
  WANT="$(grep -m1 '^# template-version:' "$TEMPLATE" || true)"
  HAVE="$(grep -m1 '^# template-version:' "$TARGET" 2>/dev/null || true)"
  if [ ! -f "$TARGET" ] || [ "$WANT" != "$HAVE" ]; then
    # vorhandenes Secret übernehmen, sonst neu erzeugen
    SECRET="$(sed -n 's/^ *secret_key: *"\([0-9a-f]\{16,\}\)".*/\1/p' "$TARGET" 2>/dev/null | head -n1)"
    [ -n "$SECRET" ] || SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
    sed "s/__SEARXNG_SECRET__/$SECRET/" "$TEMPLATE" > "$TARGET.tmp" && mv "$TARGET.tmp" "$TARGET"
    chmod 0644 "$TARGET"
    echo "SearXNG-Konfiguration aktualisiert: $TARGET"
  fi
  if [ ! -f "$SX_DIR/limiter.toml" ]; then
    cp /app/searxng/limiter.toml "$SX_DIR/limiter.toml" && chmod 0644 "$SX_DIR/limiter.toml"
  fi
  chmod 0755 "$SX_DIR"
fi

if [ "$(id -u)" = "0" ]; then
  # Nur das App-Verzeichnis übernehmen, SearXNG-Ordner bleibt lesbar für den SearXNG-Container
  find "$DATA_DIR" -maxdepth 1 ! -path "$SX_DIR" -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all "$@"
fi
exec "$@"

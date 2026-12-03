#!/bin/sh
# Entfernt den Dienst (Link + Boot-Eintrag). Beim Stoppen gibt der Kernel den
# Dongle automatisch an BlueZ zurück (User-Channel-Socket wird geschlossen).
set -eu
DATA=${DATA:-/data}
SERVICE=${SERVICE:-/service}
NAME=truma-lc-bridge
LINK=$SERVICE/$NAME
TARGET=""
if [ -L "$LINK" ]; then TARGET=$(readlink "$LINK"); fi
rm -f "$LINK"                       # erst Link weg, sonst startet svscan neu
if command -v svc >/dev/null 2>&1 && [ -n "$TARGET" ]; then
  svc -dx "$TARGET/log" 2>/dev/null || true
  svc -dx "$TARGET" 2>/dev/null || true
  sleep 2
fi
if [ -f "$DATA/rc.local" ]; then
  sed -i "/# BEGIN $NAME/,/# END $NAME/d" "$DATA/rc.local"
fi
echo "Dienst entfernt. Konfiguration/Zustand unter $DATA/truma-lc und das Repo bleiben erhalten."

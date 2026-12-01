#!/bin/sh
# Entfernt den Dienst (Link + Boot-Hook). Beim Stoppen gibt der Kernel den
# Dongle automatisch an BlueZ zurück (User-Channel-Socket wird geschlossen).
set -eu
DATA=${DATA:-/data}
SERVICE=${SERVICE:-/service}
NAME=truma-lc-bridge
if command -v svc >/dev/null 2>&1 && [ -e "$SERVICE/$NAME" ]; then
  svc -d "$SERVICE/$NAME" 2>/dev/null || true
  svc -d "$SERVICE/$NAME/log" 2>/dev/null || true
  sleep 2
fi
rm -f "$SERVICE/$NAME"
if [ -f "$DATA/rc.local" ]; then
  sed -i "/# BEGIN $NAME/,/# END $NAME/d" "$DATA/rc.local"
fi
echo "Dienst entfernt. Konfiguration/Zustand unter $DATA/truma-lc und das Repo bleiben erhalten."

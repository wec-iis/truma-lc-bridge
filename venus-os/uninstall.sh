#!/bin/sh
set -eu
NAME=truma-lc-bridge
svc -d /service/$NAME 2>/dev/null || true
rm -f /service/$NAME
if [ -f /data/rc.local ]; then
  sed -i "/# BEGIN $NAME/,/# END $NAME/d" /data/rc.local
fi
echo "Entfernt. Konfiguration und Zustand unter /data/truma-lc bleiben erhalten."

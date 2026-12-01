#!/bin/sh
# Installation auf Venus OS. Erwartet das Repo unter /data/truma-lc-bridge.
# /data überlebt Firmware-Updates; /service wird beim Boot neu aufgebaut,
# daher idempotenter Eintrag in /data/rc.local (Muster wie VenusOS_BLE).
set -eu
NAME=truma-lc-bridge
SRC=/data/truma-lc-bridge
SVC_DIR=$SRC/venus-os/service
LINK=/service/$NAME
RC=/data/rc.local
BEGIN="# BEGIN $NAME"
END="# END $NAME"

[ -d "$SRC/src/truma_lc" ] || { echo "Repo nicht unter $SRC gefunden" >&2; exit 1; }
mkdir -p /data/truma-lc /var/log/$NAME
[ -f /data/truma-lc/truma-lc.ini ] || cp "$SRC/config/truma-lc.example.ini" /data/truma-lc/truma-lc.ini
chmod +x "$SVC_DIR/run" "$SVC_DIR/log/run"

[ -f "$RC" ] || printf '#!/bin/sh\n' > "$RC"
if ! grep -q "$BEGIN" "$RC"; then
  {
    echo "$BEGIN"
    echo "mkdir -p /var/log/$NAME"
    echo "[ -e $LINK ] || ln -s $SVC_DIR $LINK"
    echo "$END"
  } >> "$RC"
fi
chmod +x "$RC"
[ -e "$LINK" ] || ln -s "$SVC_DIR" "$LINK"
echo "Installiert. Konfiguration: /data/truma-lc/truma-lc.ini  Log: tail -F /var/log/$NAME/current"

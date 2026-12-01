#!/bin/sh
# Installation auf Venus OS. Erwartet das Repo unter $DATA/truma-lc-bridge.
# /data überlebt Firmware-Updates; /service wird beim Boot neu aufgebaut,
# daher idempotenter Eintrag in /data/rc.local (Muster wie VenusOS_BLE).
# DATA/SERVICE nur für Tests überschreiben.
set -eu
DATA=${DATA:-/data}
SERVICE=${SERVICE:-/service}
NAME=truma-lc-bridge
SRC=$DATA/truma-lc-bridge
SVC_DIR=$SRC/venus-os/service
LINK=$SERVICE/$NAME
RC=$DATA/rc.local
BEGIN="# BEGIN $NAME"
END="# END $NAME"

[ -d "$SRC/src/truma_lc" ] || { echo "Repo nicht unter $SRC gefunden" >&2; exit 1; }
mkdir -p "$DATA/truma-lc"
mkdir -p /var/log/$NAME 2>/dev/null || true
[ -f "$DATA/truma-lc/truma-lc.ini" ] || cp "$SRC/config/truma-lc.example.ini" "$DATA/truma-lc/truma-lc.ini"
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
echo "Installiert. Konfiguration: $DATA/truma-lc/truma-lc.ini  Log: tail -F /var/log/$NAME/current"

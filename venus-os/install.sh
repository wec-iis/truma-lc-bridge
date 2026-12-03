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
  # Block VOR ein abschließendes "exit 0" setzen (VenusOS_BLE legt rc.local mit exit 0 an);
  # dahinter würde er beim Booten nie ausgeführt.
  TMP="$RC.tmp.$$"
  awk -v b="$BEGIN" -v e="$END" -v n="$NAME" -v l="$LINK" -v d="$SVC_DIR" '
    function block() {
      print b; print "mkdir -p /var/log/" n; print "[ -e " l " ] || ln -s " d " " l; print e
    }
    /^[[:space:]]*exit[[:space:]]+0[[:space:]]*$/ && !done { block(); done = 1 }
    { print }
    END { if (!done) block() }
  ' "$RC" > "$TMP"
  mv "$TMP" "$RC"
fi
chmod +x "$RC"
[ -e "$LINK" ] || ln -s "$SVC_DIR" "$LINK"
echo "Installiert. Konfiguration: $DATA/truma-lc/truma-lc.ini  Log: tail -F /var/log/$NAME/current"

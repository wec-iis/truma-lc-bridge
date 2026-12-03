#!/bin/sh
# Installation auf Venus OS. Erwartet das Repo unter $DATA/truma-lc-bridge.
#
# Der Dienst-Ordner (run-Skripte + supervise/-Verwaltung) liegt in $DATA/truma-lc/service,
# also AUSSERHALB des Code-Ordners: Ein Austausch des Codes darf die laufende
# Dienstverwaltung nicht löschen (Feld 2026-12-03: "unable to control … file does not exist").
# /data überlebt Firmware-Updates; /service wird beim Boot neu aufgebaut, daher ein
# idempotenter Eintrag in /data/rc.local (vor einem abschließenden "exit 0").
# DATA/SERVICE nur für Tests überschreiben.
set -eu
DATA=${DATA:-/data}
SERVICE=${SERVICE:-/service}
NAME=truma-lc-bridge
SRC=$DATA/truma-lc-bridge
SVC_DIR=$DATA/truma-lc/service
LINK=$SERVICE/$NAME
RC=$DATA/rc.local
BEGIN="# BEGIN $NAME"
END="# END $NAME"

[ -d "$SRC/src/truma_lc" ] || { echo "Repo nicht unter $SRC gefunden" >&2; exit 1; }
mkdir -p "$DATA/truma-lc" "$SVC_DIR/log"
mkdir -p /var/log/$NAME 2>/dev/null || true
[ -f "$DATA/truma-lc/truma-lc.ini" ] || cp "$SRC/config/truma-lc.example.ini" "$DATA/truma-lc/truma-lc.ini"

# run-Skripte aktualisieren, supervise/ unangetastet lassen
cp "$SRC/venus-os/service/run" "$SVC_DIR/run.new" && mv "$SVC_DIR/run.new" "$SVC_DIR/run"
cp "$SRC/venus-os/service/log/run" "$SVC_DIR/log/run.new" && mv "$SVC_DIR/log/run.new" "$SVC_DIR/log/run"
chmod +x "$SVC_DIR/run" "$SVC_DIR/log/run"

# Boot-Eintrag: alten Block (evtl. mit altem Pfad) entfernen, neuen vor "exit 0" einsetzen
[ -f "$RC" ] || printf '#!/bin/sh\n' > "$RC"
TMP="$RC.tmp.$$"
awk -v b="$BEGIN" -v e="$END" -v n="$NAME" -v l="$LINK" -v d="$SVC_DIR" '
  function block() {
    print b; print "mkdir -p /var/log/" n; print "[ -e " l " ] || ln -s " d " " l; print e
  }
  $0 == b { skip = 1; next }
  skip && $0 == e { skip = 0; next }
  skip { next }
  /^[[:space:]]*exit[[:space:]]+0[[:space:]]*$/ && !done { block(); done = 1 }
  { print }
  END { if (!done) block() }
' "$RC" > "$TMP"
mv "$TMP" "$RC"
chmod +x "$RC"

# Dienst-Link anlegen bzw. auf den neuen Ort umstellen (alte Installation: Link in den Code-Ordner)
if [ -L "$LINK" ] && [ "$(readlink "$LINK")" != "$SVC_DIR" ]; then
  echo "Stelle $LINK von $(readlink "$LINK") auf $SVC_DIR um"
  rm -f "$LINK"
fi
[ -e "$LINK" ] || ln -s "$SVC_DIR" "$LINK"
echo "Installiert. Konfiguration: $DATA/truma-lc/truma-lc.ini  Log: tail -F /var/log/$NAME/current"

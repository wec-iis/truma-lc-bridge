#!/bin/sh
# Stellt den Zustand einer Sicherung wieder her.
#   sh rollback.sh              -> letzte Sicherung
#   sh rollback.sh <Verzeichnis> [--purge]
# --purge entfernt zusätzlich /data/truma-lc (Konfiguration/Zustand) und das Repo.
set -eu
DATA=${DATA:-/data}
SERVICE=${SERVICE:-/service}
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${1:-}
PURGE=no
[ "${2:-}" = "--purge" ] && PURGE=yes
[ "$SRC" = "--purge" ] && { SRC=""; PURGE=yes; }
[ -n "$SRC" ] || SRC=$(cat "$DATA/truma-lc-backup/LATEST" 2>/dev/null || true)
[ -n "$SRC" ] && [ -d "$SRC" ] || { echo "Keine Sicherung gefunden ($SRC)" >&2; exit 1; }
VBLE=$(sed -n 's/^VBLE=//p' "$SRC/MANIFEST.txt")
echo "Rücksicherung aus $SRC"

# 1) truma-lc-bridge stoppen und austragen -> Dongle geht an BlueZ zurück
DATA=$DATA SERVICE=$SERVICE sh "$HERE/uninstall.sh"

# 2) Dateien zurückspielen (Code UND config.toml gemeinsam!)
restore() {  # restore <Name in Sicherung> <Ziel>
  if [ -f "$SRC/$1" ]; then
    cp -p "$SRC/$1" "$2"; echo "  zurück: $2"
  elif [ -f "$SRC/$1.absent" ] && [ -e "$2" ]; then
    rm -f "$2"; echo "  entfernt (gab es vorher nicht): $2"
  fi
}
restore rc.local "$DATA/rc.local"
for f in config.toml \
         src/victron_ble_mqtt_gateway/config.py \
         src/victron_ble_mqtt_gateway/__main__.py \
         src/victron_ble_mqtt_gateway/bluez_scanner.py \
         src/victron_ble_mqtt_gateway/venus_dbus.py \
         examples/config.venus.example.toml; do
  restore "victron-ble-dbus/$f" "$VBLE/$f"
done
find "$VBLE/src" -name '*.pyc' -delete 2>/dev/null || true

# 3) Prüfsummen kontrollieren
grep -E '^[0-9a-f]{64}  ' "$SRC/MANIFEST.txt" | while read -r sum path; do
  case "$path" in
    ./rc.local) tgt=$DATA/rc.local ;;
    ./victron-ble-dbus/*) tgt=$VBLE/${path#./victron-ble-dbus/} ;;
    *) continue ;;
  esac
  [ -e "$tgt" ] || continue
  echo "$sum  $tgt" | sha256sum -c --quiet - || echo "  ABWEICHUNG: $tgt"
done

# 4) VenusOS_BLE mit Originalstand neu starten
if command -v svc >/dev/null 2>&1 && [ -e "$SERVICE/victron-ble-dbus" ]; then
  # -k statt -t: VenusOS_BLE reagiert nicht auf SIGTERM (Signal-Handler in asyncio,
  # Hauptschleife blockiert in GLib) – Feld 2026-12-03
  svc -k "$SERVICE/victron-ble-dbus" && echo "  victron-ble-dbus neu gestartet"
fi

if [ "$PURGE" = yes ]; then
  rm -rf "$DATA/truma-lc"
  echo "  $DATA/truma-lc entfernt (Repo $DATA/truma-lc-bridge bitte manuell löschen, falls gewünscht)"
fi
cat <<MSG
Fertig. Kontrolle:
  svstat $SERVICE/victron-ble-dbus
  bluetoothctl list        (Dongle sollte nach wenigen Sekunden wieder erscheinen)
Ein Neustart (reboot) stellt zusätzlich alle Laufzeitzustände her.
MSG

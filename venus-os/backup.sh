#!/bin/sh
# Sicherung VOR jeder Änderung (truma-lc-bridge-Installation, VenusOS_BLE-Patch).
# Sichert genau die Dateien, die diese Anleitung verändert, plus Prüfsummen.
#   sh backup.sh            -> legt $DATA/truma-lc-backup/<Zeitstempel>/ an
set -eu
DATA=${DATA:-/data}
SERVICE=${SERVICE:-/service}
VBLE=${VBLE:-$DATA/victron-ble-dbus}
TS=$(date +%Y%m%d-%H%M%S)
DST=$DATA/truma-lc-backup/$TS
mkdir -p "$DST"

save() {  # save <Quelle> <Name in der Sicherung>
  if [ -e "$1" ]; then
    mkdir -p "$(dirname "$DST/$2")"
    cp -p "$1" "$DST/$2"
  else
    mkdir -p "$(dirname "$DST/$2")"
    : > "$DST/$2.absent"
  fi
}

save "$DATA/rc.local" rc.local
for f in config.toml \
         src/victron_ble_mqtt_gateway/config.py \
         src/victron_ble_mqtt_gateway/__main__.py \
         src/victron_ble_mqtt_gateway/bluez_scanner.py \
         src/victron_ble_mqtt_gateway/venus_dbus.py \
         examples/config.venus.example.toml; do
  save "$VBLE/$f" "victron-ble-dbus/$f"
done

{
  echo "Sicherung: $TS"
  echo "VBLE=$VBLE"
  echo "--- Dienste"
  ls -l "$SERVICE" 2>/dev/null || true
  echo "--- Prüfsummen"
  (cd "$DST" && find . -type f ! -name MANIFEST.txt -exec sha256sum {} \;) 
  echo "--- Bluetooth-Adapter"
  (hciconfig 2>/dev/null || true)
  (bluetoothctl list 2>/dev/null || true)
} > "$DST/MANIFEST.txt" 2>&1
echo "$DST" > "$DATA/truma-lc-backup/LATEST"
echo "Sicherung angelegt: $DST"

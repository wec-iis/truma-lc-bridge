#!/bin/sh
# Bestandsaufnahme Bluetooth/WLAN auf Venus OS (nur lesend, ändert nichts).
# Ausgabe als Textdatei an Issues/Analysen anhängen:
#   sh venus_bt_diag.sh > /data/bt-diag-$(date +%F).txt 2>&1

section() { printf '\n===== %s =====\n' "$1"; }
run() { printf '$ %s\n' "$*"; sh -c "$*" 2>&1 || true; }

section "System"
run "cat /opt/victronenergy/version"
run "uname -a"
run "cat /proc/device-tree/model; echo"
run "uptime"
run "vcgencmd measure_temp"

section "Bluetooth-Adapter"
run "ls -l /sys/class/bluetooth/"
run "hciconfig -a"
run "btmgmt info"
run "rfkill list"
run "lsusb"

section "Boot-Konfiguration (onboard-BT / UART)"
run "grep -i -E 'dtoverlay|dtparam|enable_uart' /u-boot/config.txt /boot/config.txt"

section "Dienste mit BLE-Bezug (runit)"
run "for s in /service/*; do case \$s in *ble*|*bt*|*vesmart*|*ruuvi*|*victron-ble*|*truma*) svstat \$s;; esac; done"
run "ps w | grep -i -E 'ble|bluetooth|vesmart|hci' | grep -v grep"

section "dbus-ble-sensors (Einstellungen)"
for p in /Settings/BleSensors/Bluetooth/Enabled /Settings/BleSensors/ContinuousScan; do
  run "dbus -y com.victronenergy.settings $p GetValue"
done
run "dbus -y | grep -i ble"

section "Prozesse mit offenen HCI-Sockets (Raw-HCI-Nutzer)"
run "for p in /proc/[0-9]*; do if ls -l \$p/fd 2>/dev/null | grep -q socket; then c=\$(cat \$p/comm 2>/dev/null); case \$c in *ble*|*blue*|*vesmart*|python*) echo \"\${p#/proc/} \$c\";; esac; fi; done"

section "WLAN (Band/Kanal – Koexistenz mit 2,4-GHz-Bluetooth)"
run "iw dev"
run "iw dev wlan0 link"
run "iw reg get"
run "connmanctl services"

section "Kernel-Meldungen"
run "dmesg | grep -i -E 'brcmf|bluetooth|hci|btusb|coex' | tail -n 80"

section "BlueZ-Geräte (bekannte LevelControl-Kandidaten)"
run "bluetoothctl devices"

# truma-lc-bridge

**Truma LevelControl (Gasflaschen-Füllstand) → Victron Venus OS als nativer LPG-Tank – per direkter BLE-Verbindung vom Raspberry Pi.**

Neuentwicklung auf Basis einer Analyse von
[HAOS-Truma-Levelcontrol-Integration](https://github.com/cyclemat/HAOS-Truma-Levelcontrol-Integration),
[VenusOS_BLE](https://github.com/mk4001/VenusOS_BLE),
[inetbox2mqtt](https://github.com/mc0110/inetbox2mqtt),
[dbus-mqtt-devices](https://github.com/freakent/dbus-mqtt-devices) und
Victrons [dbus-ble-sensors](https://github.com/victronenergy/dbus-ble-sensors).
Details: [docs/ANALYSE.md](docs/ANALYSE.md) · Entscheidungen: [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md) · Offene Punkte: [docs/VERIFIKATIONSPLAN.md](docs/VERIFIKATIONSPLAN.md) · Protokoll: [docs/PROTOKOLL.md](docs/PROTOKOLL.md)

## Kerngedanke

Auf dem Venus-Pi streiten sich bis zu vier Parteien um Bluetooth:
- `dbus-ble-sensors` (Ruuvi) übernimmt per Raw-HCI **jeden** Adapter.
- VenusOS_BLE nutzt BlueZ-Discovery.
- Das WLAN teilt sich das Funkteil mit dem Onboard-Bluetooth.
- Die LevelControl braucht als Einzige eine **Verbindung**.

Darum hilft ein zweiter Dongle unter BlueZ nicht.

truma-lc-bridge nimmt sich deshalb **einen eigenen USB-Dongle exklusiv** (Linux HCI User Channel) und spricht BLE darauf mit einem eigenen, schlanken Stack (HCI → L2CAP → ATT, reines Python):

| Komponente | Bluetooth-Hardware |
|------------|--------------------|
| truma-lc-bridge | eigener USB-Dongle, am Verlängerungskabel Richtung Gaskasten |
| dbus-ble-sensors (Ruuvi), VenusOS_BLE (SmartBatterySense, PhoenixLoader) | unverändert Onboard-Bluetooth |

Fallback ohne zweiten Dongle: `transport = bluez` (gemeinsamer Adapter über bluetoothd, mit Funk-Etikette).

## Verbesserungen gegenüber dem Vorbild

| Thema | Vorbild | truma-lc-bridge |
|-------|---------|-----------------|
| Zielplattform | nur Home Assistant (bleak) | Venus OS nativ, ohne Zusatzpakete |
| Adapter | geteilt mit allen BLE-Nutzern | exklusiver Dongle (HCI User Channel); Onboard-Chip wird nie angetastet |
| Verbindungsstrategie | alle 10 min, 4 Versuche | nur nach frischem *verbindbarem* Advertisement, Backoff, Stundenbudget |
| Scan | durch HA/BlueZ vorgegeben | eigener passiver Scan, Duty-Cycle konfigurierbar (Default 30 %) |
| Schlüssel | jedes Mal neu gelesen | gecacht, automatische Erneuerung bei Fehlern |
| Entschlüsselung | ungeprüft | Plausibilitätsprüfung |
| Temperatur < 0 °C | als 246–255 °C | vorzeichenbehaftet (Hypothese H3, prüfbar) |
| Veraltete Werte | bleiben stillschweigend stehen | `/Status`, `/Connected`, `/Truma/AgeSeconds` |
| Messung auf Abruf | HA-Button | D-Bus `/Truma/MeasureNow` (GUI, Node-RED, MQTT) |
| Diagnose | – | `tools/lc_probe.py` (adapters, hci-scan, hci-read, BlueZ-Modi), `tools/venus_bt_diag.sh` |

## Status

| Teil | Zustand |
|------|---------|
| Protokollkern, Etikette, Zustand, Tankabbildung, Konfiguration | Unit-Tests grün; RC4/Schlüssel per Differentialtest gegen das Vorbild (2000 Zufallsfälle) identisch |
| Mini-BLE-Stack + Worker | Tests gegen einen **simulierten** Controller mit LevelControl-Verhalten: Scan, Verbinden, mehrstufige GATT-Discovery, Trigger, Lesen, Schlüssel-Erneuerung, Backoff, Antworten auf Sensor-Anfragen (MTU, Parameter-Update, Server-Discovery) |
| Dienst gesamt | Smoke-Test Controller → Worker → Tankdienst → Zustandsdatei mit simuliertem D-Bus |
| Kernel-Anbindung (`hci/linux.py`) | Strukturgröße und ioctl-Nummern gegen Kernel-Header geprüft; **nicht auf Venus-Hardware getestet** (H8) |
| Protokoll selbst | Kenntnisstand nur aus dem Vorbild, nicht unabhängig an Hardware verifiziert |

## Hardware

- Raspberry Pi mit Venus OS (Onboard-Bluetooth bleibt für Ruuvi & Co.)
- **Zweiter USB-Bluetooth-Dongle (BLE 4.0+)**. Laut Vorbild funktionieren RTL8761B-basierte Sticks, Barrot-basierte scheitern häufig. Ich habe keine eigenen Messungen.
- USB-Verlängerungskabel, damit der Dongle nahe am Gaskasten und entfernt von der Pi-WLAN-Antenne liegt

## Installation auf Venus OS

1. Repository auf den Pi kopieren:
```bash
scp -r truma-lc-bridge root@venus.local:/data/
```
2. Dongle-MAC ermitteln (Bus `USB`):
```bash
ssh root@venus.local python3 /data/truma-lc-bridge/tools/lc_probe.py adapters
```
3. Sensor finden. Das übernimmt den Dongle für 10 Minuten exklusiv:
```bash
ssh root@venus.local python3 /data/truma-lc-bridge/tools/lc_probe.py hci-scan --dongle <DONGLE-MAC> --seconds 600
```
4. Probemessung:
```bash
ssh root@venus.local python3 /data/truma-lc-bridge/tools/lc_probe.py hci-read --dongle <DONGLE-MAC> <SENSOR-MAC>
```
5. Dienst installieren, dann `/data/truma-lc/truma-lc.ini` anpassen (`adapter_address`, Sensor-`address`, `bottle_kg`):
```bash
ssh root@venus.local sh /data/truma-lc-bridge/venus-os/install.sh
```
6. Dienst neu starten und prüfen:
```bash
ssh root@venus.local svc -t /service/truma-lc-bridge
```
```bash
ssh root@venus.local "dbus -y | grep truma_lc; tail -n 30 /var/log/truma-lc-bridge/current"
```

**Wichtig (H10):** VenusOS_BLE spricht fest `hci0` an. Zeigt `adapters`, dass der Onboard-Chip (Bus `UART`) nicht `hci0` ist, muss dort der Adapterpfad angepasst werden.

Die App oder ein iNet-X-Panel dürfen nicht gleichzeitig verbunden sein, denn der Sensor erlaubt nur eine Verbindung.

## Tests
```bash
python3 -m pip install pytest && python3 -m pytest
```

## Haftung / Marken
Privates Interoperabilitätsprojekt ohne Verbindung zu Truma oder Victron Energy.
„Truma“ und „LevelControl“ sind Marken ihrer Inhaber. Die Anzeige ersetzt keine
Sichtprüfung oder vorgeschriebene Gasprüfung.

Lizenz: GPL-3.0-or-later (siehe [ARCHITEKTUR.md, ADR-006](docs/ARCHITEKTUR.md)).

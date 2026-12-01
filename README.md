# truma-lc-bridge

**Truma LevelControl (Gasflaschen-Füllstand) → Victron Venus OS als nativer LPG-Tank, optional zusätzlich Home Assistant.**

Neuentwicklung auf Basis einer Analyse von
[HAOS-Truma-Levelcontrol-Integration](https://github.com/cyclemat/HAOS-Truma-Levelcontrol-Integration),
[VenusOS_BLE](https://github.com/mk4001/VenusOS_BLE),
[inetbox2mqtt](https://github.com/mc0110/inetbox2mqtt),
[dbus-mqtt-devices](https://github.com/freakent/dbus-mqtt-devices) und
Victrons [dbus-ble-sensors](https://github.com/victronenergy/dbus-ble-sensors).
Details: [docs/ANALYSE.md](docs/ANALYSE.md) · Entscheidungen: [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md) · Offene Punkte: [docs/VERIFIKATIONSPLAN.md](docs/VERIFIKATIONSPLAN.md)

## Kerngedanke

Das Vorbild funkt vom Rechner aus, auf dem Home Assistant läuft. Auf einem Venus-Pi
kollidiert das mit WLAN (gemeinsames Funkteil), mit `dbus-ble-sensors` (übernimmt
per Raw-HCI **jeden** Bluetooth-Adapter, also auch einen Zweit-Dongle) und mit
weiteren BLE-Diensten. Daher:

| Weg | Wann | Funk auf dem Pi |
|-----|------|-----------------|
| **A – ESP32-Knoten am Gaskasten** (empfohlen) | Immer, wenn möglich; ideal mit Ethernet-ESP32 | keiner |
| B – iNet-X-Panel (fremdes Projekt [esphome-truma-inetx](https://github.com/Moormerlander/esphome-truma-inetx)) | Wenn ein iNet X vorhanden und die LevelControl dort angemeldet ist | keiner |
| C – Lokal über BlueZ mit „Funk-Etikette“ | Fallback ohne Zusatzhardware | minimal, kontrolliert |

Wege A und C enden im selben Venus-Dienst; Modus `auto` schaltet C nur zu, wenn A schweigt.

## Verbesserungen gegenüber dem Vorbild

| Thema | Vorbild | truma-lc-bridge |
|-------|---------|-----------------|
| Zielplattform | nur Home Assistant (bleak) | Venus OS nativ (+ HA über ESPHome) |
| Funkort | Host-Adapter | ESP32 an der Flasche; Pi nur als Fallback |
| Verbindungsstrategie | alle 10 min, 4 Versuche | nur nach frischem Advertisement, Backoff, Stundenbudget, Systemsperre |
| Schlüssel | jedes Mal neu gelesen | gecacht, automatische Erneuerung bei Fehlern |
| Entschlüsselung | ungeprüft | Plausibilitätsprüfung (Schutz vor Müllwerten) |
| Temperatur < 0 °C | als 246–255 °C | vorzeichenbehaftet (Hypothese H3, prüfbar) |
| Veraltete Werte | bleiben stillschweigend stehen | `/Status`, `/Connected`, `/Truma/AgeSeconds` |
| Abhängigkeiten auf Venus | – | keine (Standardbibliothek + vorhandenes dbus) |
| Transport ESP→Venus | – | UDP mit HMAC-SHA256 und Replay-Schutz |
| Diagnose | – | `tools/lc_probe.py`, `tools/venus_bt_diag.sh` |

## Status (ehrlich)

| Teil | Zustand |
|------|---------|
| Protokollkern, Etikette, Zustand, UDP-Eingang, Tankabbildung, Konfiguration | 28 Tests grün (inkl. Smoke-Test UDP→Tankdienst→Zustand mit simuliertem D-Bus); RC4/Schlüssel per Differentialtest gegen das Vorbild (2000 Zufallsfälle) identisch |
| BlueZ-Transport, Venus-Dienst (`service.py`) | geschrieben gegen die dokumentierte BlueZ-/velib-API, **nicht auf Venus-Hardware getestet** |
| ESPHome-Komponente | orientiert an offiziellen Komponenten (`radon_eye_rd200`, `airthings_wave_base`); RC4 gegen Testvektor geprüft; **nicht kompiliert, nicht an Hardware getestet** |
| Protokoll selbst | Kenntnisstand nur aus dem Vorbild, nicht unabhängig verifiziert |

## Schnellstart

### 1. ESP32-Knoten (Weg A)
```bash
cd firmware/esphome
cp secrets.example.yaml secrets.yaml   # Geheimnis setzen
esphome run truma-lc-node.yaml         # lc_mac und venus_ip vorher eintragen
```
Die MAC der LevelControl liefert `python3 tools/lc_probe.py scan --seconds 600` (auf einem Rechner mit BlueZ).

### 2. Venus OS
```bash
scp -r truma-lc-bridge root@venus.local:/data/
```
```bash
ssh root@venus.local sh /data/truma-lc-bridge/venus-os/install.sh
```
Danach `/data/truma-lc/truma-lc.ini` anpassen (MAC, Flaschengröße, gleiches `secret` wie im ESP) und den Dienst neu starten:
```bash
ssh root@venus.local svc -t /service/truma-lc-bridge
```
Prüfen:
```bash
ssh root@venus.local "dbus -y | grep truma_lc; tail -n 30 /var/log/truma-lc-bridge/current"
```

### Tests
```bash
python3 -m pip install pytest && python3 -m pytest
```

## Haftung / Marken
Privates Interoperabilitätsprojekt ohne Verbindung zu Truma oder Victron Energy.
„Truma“ und „LevelControl“ sind Marken ihrer Inhaber. Gasanlagen-Sicherheit
bleibt unberührt: Die Anzeige ersetzt keine Sichtprüfung oder Gasprüfung.

Lizenz: GPL-3.0-or-later (siehe [ARCHITEKTUR.md, ADR-006](docs/ARCHITEKTUR.md)).

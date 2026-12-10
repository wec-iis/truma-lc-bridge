<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/img/banner-light.png">
    <img src="docs/img/banner.png" alt="truma-lc-bridge: Truma LevelControl → Victron Venus OS" width="800">
  </picture>
</p>

# truma-lc-bridge for Victron VenusOS

**Truma LevelControl (Gasflaschen-Füllstand) → Victron Venus OS als nativer LPG-Tank – per direkter BLE-Verbindung vom Raspberry Pi.**

Dies ist eine Neuentwicklung auf Basis einer Analyse von
[HAOS-Truma-Levelcontrol-Integration](https://github.com/cyclemat/HAOS-Truma-Levelcontrol-Integration),
[VenusOS_BLE](https://github.com/mk4001/VenusOS_BLE),
[inetbox2mqtt](https://github.com/mc0110/inetbox2mqtt),
[dbus-mqtt-devices](https://github.com/freakent/dbus-mqtt-devices) und
Victrons [dbus-ble-sensors](https://github.com/victronenergy/dbus-ble-sensors).
Details: [docs/ANALYSE.md](docs/ANALYSE.md) · Entscheidungen: [docs/ARCHITEKTUR.md](docs/ARCHITEKTUR.md) · Offene Punkte: [docs/VERIFIKATIONSPLAN.md](docs/VERIFIKATIONSPLAN.md) · Protokoll: [docs/PROTOKOLL.md](docs/PROTOKOLL.md)

## Kerngedanke

Auf dem Venus-Pi streiten sich bis zu vier Parteien um Bluetooth:
- `dbus-ble-sensors` (Ruuvi) übernimmt per Raw-HCI **jeden** Bluetooth-Adapter.
- VenusOS_BLE nutzt BlueZ-Discovery.
- Das WLAN teilt sich das Funkteil mit dem Onboard-Bluetooth.
- Die LevelControl braucht als Einzige eine echte **Verbindung**.

Darum hilft ein zweiter BT-Dongle unter BlueZ nicht.

truma-lc-bridge nimmt sich deshalb **einen eigenen USB-Dongle exklusiv** (Linux HCI User Channel) und spricht BLE darauf mit einem eigenen, schlanken Stack (HCI → L2CAP → ATT, reines Python):

| Komponente | Bluetooth-Hardware |
|------------|--------------------|
| truma-lc-bridge | eigener USB-Dongle, am Verlängerungskabel Richtung Gaskasten |
| VenusOS_BLE (SmartBatterySense, PhoenixLoader) | Onboard-Bluetooth (mit Patch per MAC festgelegt) |
| dbus-ble-sensors (Ruuvi) | Onboard-Bluetooth; greift per Raw-HCI ggf. zusätzlich auf den Dongle zu (wird erkannt und abgefangen) |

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
| Sensorbatterie | Ultraschall-Trigger bei jeder Abfrage, alle 10 min | Trigger nur nach Start, bei Anforderung und höchstens alle 6 h; adaptives Intervall 30 min → 3 h; ohne Trigger nur 1 Lesezugriff pro Verbindung (ADR-008) |
| Diagnose | – | `tools/lc_probe.py` (who, adapters, hci-scan, hci-read, BlueZ-Modi), `tools/venus_bt_diag.sh` |
| Mehrere Adapter | – | Auswahl per MAC, Fremdzugriffs-Erkennung, Scan-Watchdog |

## Status

| Teil | Zustand |
|------|---------|
| Protokollkern, Etikette, Zustand, Tankabbildung, Konfiguration | Unit-Tests grün; RC4/Schlüssel per Differentialtest gegen das Vorbild (2000 Zufallsfälle) identisch |
| Mini-BLE-Stack + Worker | Tests gegen einen **simulierten** Controller mit LevelControl-Verhalten: Scan, Verbinden, mehrstufige GATT-Discovery, Trigger, Lesen, Schlüssel-Erneuerung, Backoff, Antworten auf Sensor-Anfragen (MTU, Parameter-Update, Server-Discovery) |
| Dienst gesamt | Smoke-Test Controller → Worker → Tankdienst → Zustandsdatei mit simuliertem D-Bus |
| Kernel-Anbindung (`hci/linux.py`) + Mini-Stack | **Feldtest 2026-12-02 erfolgreich** auf Venus OS (Kernel 5.10, Pi 4, RTL8761B): exklusive Übernahme, Verbindung, Discovery, Messung ohne Pairing (H8, H9) |
| Dauerbetrieb | **seit 2026-12-03 installiert**: Autostart nach Neustart bestätigt, Messung per Taster bestätigt, adaptives Intervall und Handle-Cache aktiv |
| Robustheit gegen Fremdzugriff | Fremdzugriffe durch dbus-ble-sensors im Feld beobachtet (H12); Einschwingzeit, Erkennung und Scan-Neusetzen haben gegriffen |
| Verbindungsdauer | 1. Feldmessung 48 s; jetzt mit MTU-Austausch und Handle-Cache (ab der 2. Messung keine Discovery mehr), Feldmessung ausstehend (H13) |
| VenusOS_BLE-Patch | Adapterauflösung und Konfiguration offline geprüft; nicht auf Venus getestet |
| Protokoll selbst | Kenntnisstand nur aus dem Vorbild, nicht unabhängig an Hardware verifiziert |

## Hardware

- Raspberry Pi mit Venus OS (Onboard-Bluetooth bleibt für Ruuvi & Co.)
- **Zweiter USB-Bluetooth-Dongle (BLE 4.0+)**. Laut Vorbild funktionieren RTL8761B-basierte Sticks, Barrot-basierte scheitern häufig. Ich habe keine eigenen Messungen.
- USB-Verlängerungskabel, damit der Dongle nahe am Gaskasten und entfernt von der Pi-WLAN-Antenne liegt

## Installation auf Venus OS

**Vorher sichern, jederzeit zurückstellbar:** siehe [docs/RUECKBAU.md](docs/RUECKBAU.md) (`venus-os/backup.sh` / `venus-os/rollback.sh`).

1. Repository auf den Pi kopieren:
```bash
scp -r truma-lc-bridge root@venus.local:/data/
```
2. Dongle-MAC (Bus `USB`) und Onboard-MAC (Bus `UART`) ermitteln:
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

#### Aktualisieren
```bash
sh /data/truma-lc-bridge/venus-os/update.sh
```
Lädt die neue Version, hält den Dienst sauber an, tauscht den Code und startet neu. Konfiguration und Zustand unter `/data/truma-lc` bleiben erhalten. **Nicht** den Code-Ordner per `rm -rf` ersetzen, solange der Dienst läuft. Bis Commit 94158a6 lag die Dienstverwaltung im Code-Ordner und ging dabei verloren; `update.sh` räumt solche Reste auf und stellt auf den neuen Ort `/data/truma-lc/service` um.

## Mehrere Bluetooth-Adapter: hci-Nummern sind nicht stabil

Der Kernel vergibt `hci0`, `hci1` … in der Reihenfolge, in der sich die Controller beim
Booten anmelden. USB-Dongle und Onboard-Chip liefern sich dabei einen Wettlauf, deshalb kann der Dongle `hci0` werden
([Kernel-Quelle](https://github.com/raspberrypi/linux/blob/rpi-6.6.y/net/bluetooth/hci_core.c), `hci_register_dev`).
Statt die Reihenfolge zu erzwingen, wählt hier **jeder per MAC-Adresse**:

| Komponente | Adapterwahl | Handlungsbedarf |
|------------|-------------|-----------------|
| truma-lc-bridge | `adapter_address` = MAC des Dongles | keiner |
| VenusOS_BLE | im Original fest `hci0` | Patch `contrib/venusos_ble/0001-adapter-by-mac.patch` einspielen, `adapter_address` = **MAC des Onboard-Chips** |
| dbus-ble-sensors (Ruuvi) | nimmt **alle** Adapter, die es öffnen kann; die Liste in der GUI („Bluetooth-Sensoren“) zeigt genau diese | keiner (Fremdzugriffe auf den Dongle fängt truma-lc-bridge ab, ANALYSE B13) |

Die Patches für VenusOS_BLE werden im Fork [wec-iis/VenusOS_BLE-wec](https://github.com/wec-iis/VenusOS_BLE-wec) gepflegt (Branches `adapter-by-mac` und `soc-from-voltage`) und als getrennte Pull Requests an [mk4001/VenusOS_BLE](https://github.com/mk4001/VenusOS_BLE) angeboten. Die Dateien unter `contrib/venusos_ble/` sind daraus erzeugt (nur `src/` und `examples/`). Übernimmt mk4001 sie, entfallen die Patches.

Die früheren, deutsch kommentierten Fassungen liegen unter `contrib/venusos_ble/alt/` (`0001-adapter-by-mac-de.patch`, `0002-soc-from-voltage-v3-de.patch`). `0001-adapter-by-mac-de.patch` ist funktional gleich; `0002-soc-from-voltage-v3-de.patch` entspricht v3 (ohne Lückenerkennung, siehe Tabelle unten). Zum Entfernen (`patch -R`) aber die eingespielte Fassung verwenden.

Patch für VenusOS_BLE einspielen (Pfad laut dessen README):
```bash
cd /data/victron-ble-dbus && patch -p1 < /data/truma-lc-bridge/contrib/venusos_ble/0001-adapter-by-mac.patch
```
Danach in `/data/victron-ble-dbus/config.toml` unter `[venus_dbus]` `adapter_address = "<ONBOARD-MAC>"` eintragen und den Dienst neu starten:
```bash
svc -k /service/victron-ble-dbus
```
### Optional: Ladezustand der Starterbatterie (Smart Battery Sense)

Der Smart Battery Sense sendet nur Spannung und Temperatur. VenusOS_BLE lässt `/Soc` deshalb leer, und die Kurzansicht zeigt „--%“.
Patch 2 schätzt den SoC aus der Spannung (Kennlinie Ruhespannung → SoC, Blei-Säure/EFB 12 V):

```bash
sh /data/truma-lc-bridge/venus-os/backup.sh
```
```bash
cd /data/victron-ble-dbus && patch -p1 < /data/truma-lc-bridge/contrib/venusos_ble/0002-soc-from-voltage.patch
```
Wer eine ältere Version von Patch 2 eingespielt hat, entfernt sie vorher. Erst mit `--dry-run` prüfen, welche passt:

| Version | Inhalt | Entfernen mit |
|---------|--------|---------------|
| v1 | ohne Ladeerkennung | `alt/0002-soc-from-voltage-v1.patch` |
| v2 | mit Ladeerkennung, ohne Temperaturausgleich | `alt/0002-soc-from-voltage-v2.patch` |
| v3 | mit Ladeerkennung und Temperaturausgleich, ohne Lückenerkennung (Stand bis 10.12.2026) | `alt/0002-soc-from-voltage-v3.patch` |
| v3-de | wie v3, deutsch kommentiert | `alt/0002-soc-from-voltage-v3-de.patch` |

```bash
cd /data/victron-ble-dbus && patch -R -p1 --dry-run < /data/truma-lc-bridge/contrib/venusos_ble/alt/0002-soc-from-voltage-v2.patch
```
Läuft das ohne `FAILED` durch, dasselbe ohne `--dry-run` ausführen.

Danach in `/data/victron-ble-dbus/config.toml` im `[[devices]]`-Block des Sense `soc_from_voltage = "lead_acid_12v"` ergänzen und VenusOS_BLE mit `svc -k /service/victron-ble-dbus` neu starten.

| Spannung (Ruhe) | SoC | Herkunft |
|-----------------|-----|----------|
| ≥ 12,65 V | 100 % | BCI-Werte für Starterbatterien, [Battery University BU-903](https://batteryuniversity.com/article/how-to-measure-state-of-charge), Tabelle 3 |
| 12,45 V | 75 % | ebd. |
| 12,24 V | 50 % | ebd. |
| 12,06 V | 25 % | ebd. |
| ≤ 11,88 V | 0 % | **Annahme**: Gerade 25 → 50 % fortgesetzt |

Zwischenwerte werden linear interpoliert.

**Laden erkennen** (Ladegerät, Standby-Lader, Lichtmaschine): Die Kennlinie gilt nur in Ruhe. Darum wertet der Patch die Spannung zusätzlich so aus:

| Zustand | Erkennung | Angezeigter SoC |
|---------|-----------|-----------------|
| Laden | Spannung ≥ `soc_charge_voltage` (Default 13,2 V) | letzter Ruhewert bleibt stehen. Nach `soc_full_after_charge_hours` (Default 24 h) ununterbrochenem Laden 100 % |
| Abklingen | unter der Schwelle, aber kürzer als `soc_rest_hours` (Default 4 h) | letzter Wert bleibt stehen (Oberflächenladung) |
| Ruhe | mindestens `soc_rest_hours` unter der Schwelle | Kennlinie |

Die Defaults sind **Annahmen**:
- **13,2 V** liegt über der Ruhespannung einer vollen Batterie und unter typischen Ladespannungen, zum Beispiel einem Standby-Lader mit 13,6 V.
- **4 h** ist die Mindestruhezeit nach BU-903. Hersteller empfehlen 24 h.
- **„Voll nach 24 h Dauerladen“** ist nicht belegt. Wie lange es dauert, hängt vom Ladestrom und vom Ausgangszustand ab.

Weitere Hinweise:
- **Messlücken:** Kommt länger als `connected_timeout_seconds` (Default 180 s) kein Wert, etwa weil der Sense außer Reichweite war, starten Lade- und Ruhezeit neu. Eine Lücke zählt also weder als Laden noch als Ruhe; bis dahin bleibt der letzte Wert stehen. Ohne das konnte ein langer Ausfall mit anschließender Ladespannung zu früh 100 % ergeben (v3 und älter).
- Kommt der erste Wert nach einem Neustart unterhalb der Schwelle, wird sofort die Kennlinie verwendet. Kommt er während des Ladens, steht „--%“ da, bis eine Ruhephase oder die 24 h vorbei sind.
- Ein Spannungseinbruch während der Fahrt (Smart-Lichtmaschine) zählt als Abklingen und wird nicht als Ruhe gewertet.

**Grenzen:**
- Die Werte stimmen nur bei **ruhender** Batterie. Laut BU-903 sind dafür mindestens 4 Stunden ohne Ladung und Last nötig, Hersteller empfehlen 24 Stunden.
- Unter Last zeigt die Anzeige zu wenig. Ohne Strommessung lässt sich das nicht erkennen.
- Die Kennlinie gilt für etwa 25 °C (**Annahme**: BU-903 nennt keine Temperatur). Ein Temperaturausgleich ist optional, siehe unten.
- Sendet ein Gerät selbst einen SoC, hat dieser Vorrang.
- Ohne die Option ändert sich nichts. Das originale VenusOS_BLE ignoriert die Zeilen.

**Temperaturausgleich (optional, Default aus):** Mit `soc_temp_coeff_mv_per_k = k` wird die Ruhespannung vor der Kennlinie auf 25 °C umgerechnet: U₂₅ = U − k · (T − 25 °C). T ist die Temperatur des Battery Sense, k gilt für die ganze 12-V-Batterie in mV/K. Die Ladeerkennung bleibt unberührt.

Einen belastbaren Wert für k habe ich nicht gefunden. Die Quellen widersprechen sich sogar im Vorzeichen:

| Quelle | Angabe |
|--------|--------|
| [Microtex](https://microtexindia.com/lead-acid-battery-operating-temperature/) | Ruhespannung sinkt mit steigender Temperatur um 2,5–3 mV/K pro Zelle |
| [Globalcalcs](https://globalcalcs.com/en/science/battery-state-of-charge/) | ±2,8 mV/K pro Zelle, Vorzeichen unklar |
| [Battery University BU-403](https://www.batteryuniversity.com/article/bu-403-charging-lead-acid/) | −3 mV/K pro Zelle, gilt aber für die **Ladespannung** |

Darum k selbst ermitteln: Nach einer Volladung die Ruhespannung und die Temperatur über mehrere Tage im VRM beobachten. k ist die Spannungsänderung pro Kelvin; steigt die Spannung bei Wärme, ist k positiv. Beispiel: Fällt die Spannung von 15 °C auf 5 °C um 0,02 V, ist k = 2 mV/K.

Kontrolle nach **jedem** Reboot:
```bash
python3 /data/truma-lc-bridge/tools/lc_probe.py who
```

Die App oder ein iNet-X-Panel dürfen nicht gleichzeitig verbunden sein, denn der Sensor erlaubt nur eine Verbindung.

## Anzeige in der GUI

| Wo | Was |
|----|-----|
| Tank-Widget / Füllstände | Füllstand in % und Volumen „Rest/Kapazität“ in Litern Flüssiggas (Venus-Tanks kennen nur Volumen). Umrechnung mit `lpg_density_kg_l` (Annahme 0,51 kg/L → 11 kg ≈ 22 l) |
| Schaltbereich, Karte „Gas“ | **Gasmenge in kg**, **Flaschentemperatur** (GX-weite Einheit), Letzte Messung vor … min, Messung angefordert, Taster „Gas messen“ |
| Temperatur-Dienst | eigener Sensor „Gasflasche …“ wie ein Ruuvi (`temperature_service = yes`) |

## Zwei (oder mehr) Gasflaschen

Je Flasche ein Abschnitt `[bottle:<id>]` in `/data/truma-lc/truma-lc.ini`; eine auskommentierte Vorlage `[bottle:rechts]` steht in `config/truma-lc.example.ini`. Jede Flasche wird ein eigener Venus-Tank mit eigenem Taster. Beide Sensoren laufen über denselben Dongle und werden nacheinander abgefragt. Doppelte MAC-Adressen oder Device-Instanzen weist die Konfigurationsprüfung zurück.

## Messung per Knopfdruck

Bei langen Abfrageintervallen lässt sich jederzeit eine **neue Ultraschallmessung** anstoßen. Sie läuft beim nächsten verbindbaren Advertisement des Sensors; im Feldtest kamen die nach 1–2 s.

| Weg | Wie |
|-----|-----|
| Venus-GUI | Taster **„Gas messen“** im Schaltbereich (Karte „Gas“), umgesetzt über die offizielle Switchable-Output-API, Typ *momentary* ([venus Wiki „dbus“, Abschnitt switch](https://github.com/victronenergy/venus/wiki/dbus#switch)). Die Rückmeldung zeigen zwei Anzeigen in derselben Karte (Generic-Input-API): **„Messung angefordert“** (1 = ausstehend) und **„Letzte Messung vor … min“** (springt nach erfolgreicher Messung auf 0). Im Feld bestätigt (2026-12-03, gui-v2, Venus OS v3.85). |
| Kommandozeile | `dbus -y com.victronenergy.tank.truma_lc_<id> /Truma/MeasureNow SetValue 1` |
| MQTT / Node-RED / Home Assistant | Schreiben auf `W/<Portal-ID>/tank/<Device-Instance>/Truma/MeasureNow` mit `{"value": 1}` (Topic-Schema von dbus-flashmq, wie in [dbus-mqtt-devices](https://github.com/freakent/dbus-mqtt-devices) beschrieben) |

Das Stundenbudget gilt auch für Messungen per Knopfdruck (Default 6 Verbindungen pro Stunde). Ein erneuter Druck innerhalb von 60 s nach einer Messung wird ignoriert, damit ein Doppeldruck keine zweite Ultraschallmessung auslöst. Manuelle Messungen verändern das automatische Abfrageintervall nicht.

## Tests
```bash
python3 -m pip install pytest && python3 -m pytest
```

## Haftung / Marken
Privates Interoperabilitätsprojekt ohne Verbindung zu Truma oder Victron Energy.
„Truma“ und „LevelControl“ sind Marken ihrer Inhaber. Die Anzeige ersetzt keine
Sichtprüfung oder vorgeschriebene Gasprüfung.

Lizenz: GPL-3.0-or-later (siehe [ARCHITEKTUR.md, ADR-006](docs/ARCHITEKTUR.md)).

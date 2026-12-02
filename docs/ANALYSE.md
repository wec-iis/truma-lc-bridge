# Analyse: Ausgangslage, Quellen und Befunde

Stand: 2026-12-01. Jede Aussage ist entweder **belegt** (Quelle angegeben),
**abgeleitet** (Schluss aus belegten Fakten; Begründung angegeben) oder als
**Annahme/Hypothese** markiert. Hypothesen werden in
[VERIFIKATIONSPLAN.md](VERIFIKATIONSPLAN.md) geprüft.

## 1. Untersuchte Quellen

| # | Quelle | Stand | Rolle |
|---|--------|-------|-------|
| Q1 | [cyclemat/HAOS-Truma-Levelcontrol-Integration](https://github.com/cyclemat/HAOS-Truma-Levelcontrol-Integration) | v2.0.1, Commit `dc3c164` (2026-11-11) | Vorbild, einzige öffentliche Protokollbeschreibung der LevelControl |
| Q2 | [mk4001/VenusOS_BLE](https://github.com/mk4001/VenusOS_BLE) | main | Victron Instant Readout -> Venus D-Bus, läuft beim Nutzer |
| Q3 | [mc0110/inetbox2mqtt](https://github.com/mc0110/inetbox2mqtt) | 2.6.x | Truma-LIN auf ESP32/RP2040, MQTT |
| Q4 | [freakent/dbus-mqtt-devices](https://github.com/freakent/dbus-mqtt-devices) | 0.9.0 | MQTT -> Venus D-Bus (Tank, Temperatur, …) |
| Q5 | [victronenergy/dbus-ble-sensors](https://github.com/victronenergy/dbus-ble-sensors) | v0.37 (2026-11-06) | Venus-eigener BLE-Sensordienst (Ruuvi, Mopeka, …) |
| Q6 | [victronenergy/venus Wiki „dbus“](https://github.com/victronenergy/venus/wiki/dbus) | aktuell | D-Bus-Pfade für `com.victronenergy.tank` |
| Q7 | [Moormerlander/esphome-truma-inetx](https://github.com/Moormerlander/esphome-truma-inetx) (Fork von [AppleFossil/esphome-truma-inetx](https://github.com/AppleFossil/esphome-truma-inetx)) | 2026-11-30 | LevelControl-Werte über das iNet-X-Panel |
| Q8 | Issues zu Q7: [#1](https://github.com/Moormerlander/esphome-truma-inetx/issues/1), [#6](https://github.com/Moormerlander/esphome-truma-inetx/issues/6), [#9](https://github.com/Moormerlander/esphome-truma-inetx/issues/9) | Nov. 2026 | Praxisberichte zu BLE/WLAN-Koexistenz am ESP32 |
| Q9 | [raspberrypi/linux#1444](https://www.github.com/raspberrypi/linux/issues/1444) | – | WLAN-Paketverluste bei aktivem Bluetooth (Pi 3B) |
| Q10 | [ESP-IDF RF Coexistence](https://docs.espressif.com/projects/esp-idf/en/v5.2-rc1/esp32/api-guides/coexist.html) | v5.2 | Zeitmultiplex WLAN/BLE auf einem Funkteil |
| Q11 | [Victron-Blog zu Ruuvi in Venus OS v2.80](https://www.victronenergy.com/blog/wp-json/wp/v2/posts/23943) | – | Empfehlung USB-BT-Adapter statt internem Funk |
| Q12 | Truma-Bedienungsanleitung LevelControl ([manuals.online](https://manuals.online/truma/measuring-instrument/levelcontrol/user-manual/1sbgh), [Reimo-Produktseite](https://www.reimo.com/en/camping-shop/gas-system-gas-stove-gas-bottles-for-motorhomes-caravans/gas-level-indicator/15717/truma-levelcontrol?c=1214)) | – | Ultraschallmessung, ca. 10 m BT-Reichweite, Anbindung an iNet |

**Nicht auswertbar (Lücke offen benannt):** Die Victron-Community
([Frage 202728 „Truma LevelControl implementation“](https://community.victronenergy.com/questions/202728/truma-gas-level-control-implementation.html))
und das [Home-Assistant-Forum](https://community.home-assistant.io/t/truma-alde-motorhome-rv-integration/178409)
waren aus der Analyseumgebung nicht erreichbar (DNS gesperrt). Q1 hat keine
GitHub-Issues. Eine eigene Protokollanalyse an Hardware fand **nicht** statt.

## 2. Befunde

### B1 – Vorbild (Q1): Architektur und Schwachstellen  *(belegt, Code)*
- Reine Home-Assistant-Integration (`bleak`, `bleak-retry-connector`, HA-Bluetooth-Stack). **Auf Venus OS nicht lauffähig.**
- Pro Abfrage: Verbinden (`establish_connection`, `max_attempts=4`) → Passwort lesen → `0x03`/`0x02` auf `22bfa617` schreiben → 3 s warten → Messung lesen → trennen (`truma.py`).
- Starres Intervall 600 s (`const.py`) – **ohne** Prüfung, ob der Sensor gerade erreichbar ist, und ohne Backoff. Bei schlechter Funklage: alle 10 min bis zu 4 Verbindungsversuche.
- Passwort wird bei **jeder** Verbindung neu gelesen (ein GATT-Read mehr als nötig).
- Temperatur wird als vorzeichenloses Byte gelesen → Minusgrade würden als 246–255 °C erscheinen (*abgeleitet*; siehe H3).
- Keine Plausibilitätsprüfung der Entschlüsselung.
- Die Trigger-Charakteristik heißt im Vorbild `STORE_NV` („non-volatile store“). Ob jedes Schreiben Flash im Sensor beschreibt, ist **unbekannt** (H4).
- Lizenz GPL-3.0.

### B2 – WLAN und Bluetooth teilen sich Funkteil und Antenne  *(belegt, aber nicht Venus-spezifisch)*
- Pi-3B-Bericht: WLAN-Paketverluste, sobald Bluetooth aktiv ist (Q9).
- Allgemein arbeiten kombinierte 2,4-GHz-Chips im Zeitmultiplex; BLE-Scanfenster werden zugunsten von WLAN unterbrochen (Q10, ESP32 als dokumentiertes Beispiel).
- Dasselbe Muster zeigt sich am ESP32 in Q8: „2,4-GHz-WLAN überdeckt das schwache BLE-Signal“ (#6), Verbindungsabbrüche bei schwachem WLAN (#1), Fehler 133 bei zusätzlichem `bluetooth_proxy` (#9).
- Eine Quelle, die genau die Kombination Venus OS + Pi-Onboard-Chip quantifiziert, wurde **nicht** gefunden. Der Befund des Nutzers (Störung BT↔WLAN auf seinem Pi) passt zum dokumentierten Mechanismus.

### B3 – `dbus-ble-sensors` belegt per Raw-HCI **alle** Adapter  *(belegt, Code Q5)*
- `ble-scan.c` öffnet jeden HCI-Adapter (`hci_open_dev`, `HCIDEVUP`) und setzt eigene Scan-Parameter: `SCAN_INTERVAL 90`, `SCAN_WINDOW 15` (×0,625 ms = 56,25 ms / 9,375 ms; im Modus „ContinuousScan“ Intervall = Fenster = 100 % Scan).
- Das geschieht am BlueZ-Daemon vorbei, also parallel zu BlueZ-Discovery (VenusOS_BLE) und BlueZ-GATT-Verbindungen.
- *Abgeleitet:* Ein zweiter USB-Dongle wird ebenfalls übernommen. Das erklärt **plausibel**, warum er beim Nutzer nicht half. Eine Pro-Adapter-Ausnahme gibt es im Code nicht, nur den globalen Schalter `Bluetooth/Enabled` und `ContinuousScan`. Ob die konkurrierende Scan-Steuerung GATT-Verbindungsaufbauten tatsächlich stört, ist **nicht verifiziert** (H5).
- Victron selbst empfiehlt für Ruuvi einen USB-Adapter statt des internen Funks im Cerbo GX (Q11).

### B4 – Victron baut BLE-„Repeater“ über UDP ein  *(belegt, Code Q5)*
- `ble-socket.c`: UDP-Eingang (Default `127.0.0.1:18542`) für Advertisements entfernter Empfänger, Format v1 (Herstellerdaten) und v2 (Roh-Advertisement, seit 2026-06-22).
- Bedeutung: Auch Victron trennt „Funk empfangen“ von „auf Venus verarbeiten“. Für die LevelControl ist dieser Eingang **nicht** direkt nutzbar: Sie liefert Messwerte nur per GATT-Verbindung (B1), und `dbus-ble-sensors` kennt keinen Truma-Parser.

### B5 – Last auf dem Pi-Funk beim Nutzer  *(abgeleitet aus Q2, Q5 und Nutzerangabe)*
Parallel aktiv: `dbus-ble-sensors` (Ruuvi, Raw-HCI-Scan), VenusOS_BLE (BlueZ-Discovery mit `DuplicateData`), WLAN. Eine LevelControl per GATT wäre der vierte Funkverbraucher und der einzige, der eine **Verbindung** braucht statt nur passiv zu hören.

### B6 – Venus-Tankmodell  *(belegt, Q6 und Q5)*
`com.victronenergy.tank`: `/Level` 0–100 %, `/Remaining` und `/Capacity` in **m³**, `/FluidType` 8 = LPG, `/Status` 0 = Ok / 1 = Disconnected, `/Temperature` (laut Wiki bisher nur bei Mopeka). Die Umrechnung kg→m³ braucht eine Dichte (Annahme, konfigurierbar).

### B7 – dbus-mqtt-devices  *(belegt, Code Q4)*
Generische MQTT→D-Bus-Brücke, unterstützt Tanks. `bin/setup-dependencies.sh` prüft bei jedem Boot die Erreichbarkeit von `vrm.victronenergy.com` (bis zu 10 × 60 s) und installiert fehlende Pakete per `opkg`. Ohne Netz im Fahrzeug ist das ein Ausfallrisiko. Für die neue Lösung nutzbar, aber keine Voraussetzung.

### B8 – inetbox2mqtt  *(belegt, README Q3)*
Muster „Spezialprotokoll auf Mikrocontroller nah am Gerät, Transport per Netz“. Lehre aus dem README: Der Bus verträgt keinen zweiten Teilnehmer („only works on a CPplus to which NO Inetbox is connected“). Bei der LevelControl gilt Analoges für die Einzelverbindung (B9).

### B9 – Eine Verbindung gleichzeitig; iNet X als Alternative  *(belegt, Q1 README und Q7 README)*
- Q1: Der Sensor erlaubt nur eine BLE-Verbindung, App schließen. Er advertised nur „every few minutes“. Barrot-basierte Dongles scheitern häufig, empfohlen werden ein RTL8761B-Adapter oder ein ESP32-Proxy **nahe der Flasche**.
- Q7: Ist die LevelControl am iNet-X-Panel angemeldet, gibt das Panel Füllstand, Inhalt und Temperatur weiter (bis zwei Flaschen, von einem Nutzer an Combi 6 bestätigt).
- *Hypothese H6:* Ist der Sensor an ein iNet X gekoppelt, kann direkter GATT-Zugriff mit dem Panel kollidieren.

### B10 – Neuere Sensor-Firmware  *(belegt, Q1 Commit dc3c164)*
Keine feste Hersteller-ID 0x5000 mehr, „erste Bytes ändern sich mit jedem Paket“. Advertised wird Dienst 0x0A00, der Name ist `"T" + Byte + Flaschentyp`. *Hypothese H1:* Die wechselnden Bytes könnten verschlüsselte Messdaten sein. Dann wäre ein **passiver** Empfang ohne Verbindung möglich (wie bei Victron Instant Readout).

### B11 – VenusOS_BLE ist fest auf `hci0` verdrahtet  *(belegt, Code Q2)*
`BluezVictronScanner(..., adapter_path="/org/bluez/hci0")` wird ohne Konfigurationsmöglichkeit erzeugt (`__main__.py`). *Abgeleitet:* Wird der neue USB-Dongle beim Booten zu `hci0` und der Onboard-Chip zu `hci1`, würde VenusOS_BLE den (dann exklusiv belegten) Dongle ansprechen. Prüfung mit `tools/lc_probe.py adapters` (siehe H10).

### B12 – hci-Nummern sind Registrierungsreihenfolge, nicht Hardware  *(belegt, Kernel-Quelle)*
`hci_register_dev()` vergibt die Nummer mit `ida_alloc_max(&hci_index_ida, …)`, also die **niedrigste freie** ([net/bluetooth/hci_core.c, rpi-6.6.y](https://github.com/raspberrypi/linux/blob/rpi-6.6.y/net/bluetooth/hci_core.c)). Welcher Controller `hci0` wird, hängt davon ab, wessen Treiber sich beim Booten zuerst registriert: der USB-Dongle (btusb) oder der Onboard-Chip am UART. Beim Nutzer wurde der Dongle beim ersten Test `hci0` (Beobachtung 2026-12-01). *Abgeleitet:* Die Reihenfolge ist ein Wettlauf und nicht garantiert reproduzierbar. Venus OS legt sie nach den gesichteten Quellen nicht fest.

### B13 – Der HCI User Channel sperrt BlueZ aus, aber nicht Raw-HCI  *(belegt, Kernel-Quelle; Korrektur einer früheren Annahme)*
- Beim Binden im User Channel ruft der Kernel `mgmt_index_removed()` auf: Für bluetoothd verschwindet der Adapter ([hci_sock.c](https://github.com/raspberrypi/linux/blob/rpi-6.6.y/net/bluetooth/hci_sock.c), `hci_sock_bind`, Fall `HCI_CHANNEL_USER`).
- Ein **Raw**-Bind auf denselben Adapter wird nicht verhindert. `HCIGETDEVLIST` listet ihn weiter. `HCIDEVUP` liefert `-EALREADY` (`hci_dev_open_sync`, [hci_sync.c](https://github.com/raspberrypi/linux/blob/rpi-6.6.y/net/bluetooth/hci_sync.c)), und genau das akzeptiert `dbus-ble-sensors` als Erfolg (`ble-scan.c`: `if (err && errno != EALREADY)`).
- Kommandos über den Raw-Socket landen in der Kommandowarteschlange des Controllers. Ereignisse gehen bei gesetztem `promisc` auch an Raw-Sockets (`hci_rx_work`).
- **Feld 2026-12-02 bestätigt:** 6 fremde Kommandos je Übernahme, davon 3 erst nach 5 s. Ursache laut Kernel-Quelle: Im User Channel verarbeitet der Kernel die Antworten nicht, der Kommandozähler wird erst durch `HCI_CMD_TIMEOUT` (2 s) wieder freigegeben → die Kommandos tröpfeln im 2-s-Takt ein (`hci_cmd_timeout`, `hci_cmd_work` in hci_core.c).
- **Dauertakt, Feld + Code 2026-12-02:** Unabhängig vom Start schickt `dbus-ble-sensors` alle 10 s „LE Set Scan Enable = 1“ an jeden geöffneten Adapter (`ble_scan_tick()`, `ble-scan.c`: `ticks = 10 * TICKS_PER_SEC`). `dmesg` zeigt das exakt im 10,000-s-Abstand. Ein „Scan an“ mitten im Verbindungsaufbau oder in einer Sitzung korreliert mit den beobachteten Abbrüchen (0x3E, 0x08). Abhilfe: `phase_lock` (ARCHITEKTUR ADR-001).
- *Abgeleitet:* `dbus-ble-sensors` kann nach dem `INDEX_REMOVED`-Ereignis den Dongle neu öffnen und Scan-Kommandos absetzen, die unseren Scan umstellen oder abschalten. Da der Kernel im User Channel keine Kommando-Antworten verarbeitet, ist ein Kernel-Log-Eintrag „command … tx timeout“ zu erwarten. Gegenmaßnahmen siehe ADR-001.

### B14 – Woher die Adapterliste in der GUI kommt  *(belegt, Code)*
Die GUI-Seite „Bluetooth-Sensoren“ (`gui-v2`, `pages/settings/PageSettingsBleSensors.qml`) liest `…/Interfaces` des Dienstes vom Typ `ble`. Dieser Dienst ist `com.victronenergy.ble` = `dbus-ble-sensors` (`task.c`), der dort jeden Adapter einträgt, den er geöffnet hat (`ble-dbus.c`: `Interfaces/<hciX>/Address`). **Beide angezeigten Adressen bedeuten: dbus-ble-sensors scannt auf beiden.** Über BlueZ-Nutzer wie VenusOS_BLE sagt diese Liste nichts aus.

## 3. Schlussfolgerungen für das Neudesign
Vorgabe: **direkte BLE-Verbindung vom Venus-Pi, ohne ESP32.**

1. **Der Dongle muss dem Dienst allein gehören.** Ein Dongle, den BlueZ verwaltet, wird von `dbus-ble-sensors` mitbenutzt (B3). Lösung: HCI User Channel plus eigener Mini-Stack (ADR-001).
2. **Räumliche Trennung** vom Pi-WLAN per USB-Verlängerung zum Gaskasten mildert B2 und verbessert die Reichweite (B9: ca. 10 m laut Anleitung, Gaskasten oft metallisch).
3. **Etikette** statt Dauerfeuer: verbinden nur nach frischem, verbindbarem Advertisement, mit Backoff und Budget (ADR-003).
4. **Venus-Integration ohne Zusatzpakete** (ADR-002) und als nativer LPG-Tank (ADR-005).
5. **Nie auf hci-Nummern verlassen** (B12): alle Beteiligten wählen ihren Adapter per MAC. truma-lc-bridge tut das, für VenusOS_BLE liegt ein Patch bei (`contrib/venusos_ble/`).
6. **Fremdzugriffe aushalten** (B13): Einschwingzeit, Erkennung fremder Kommandos, Scan-Watchdog.
7. **Messbar machen statt raten:** `tools/lc_probe.py` (BlueZ- und HCI-Modus) und `tools/venus_bt_diag.sh` → VERIFIKATIONSPLAN.

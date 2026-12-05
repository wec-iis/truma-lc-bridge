# Architektur und Entscheidungen (ADR)

**Randbedingung (Vorgabe):** direkte BLE-Verbindung vom Venus-Pi zur LevelControl,
keine Zusatz-Mikrocontroller (kein ESP32).

```mermaid
flowchart LR
  LC[Truma LevelControl] -- BLE GATT, kurz --> DG
  subgraph Pi [Venus OS Raspberry Pi]
    DG[USB-Dongle<br/>am Verlängerungskabel] -- HCI User Channel<br/>exklusiv --> SVC
    SVC[truma-lc-bridge<br/>eigener Mini-BLE-Stack<br/>HCI→L2CAP→ATT] --> TANK[com.victronenergy.tank.truma_lc_*<br/>FluidType = LPG]
    OB[Onboard-Bluetooth] --> BZ[bluetoothd / VenusOS_BLE]
    OB --> DBS[dbus-ble-sensors / Ruuvi]
    TANK --> GUI[GUI / VRM / MQTT]
  end
  WLAN((WLAN)) -. 2,4 GHz .- OB
```

## ADR-001 – Eigener Dongle, exklusiv per HCI User Channel, eigener Mini-Stack
**Status:** angenommen
**Kontext:**
- `dbus-ble-sensors` übernimmt per Raw-HCI **jeden** Adapter (Befund B3). Ein Zweit-Dongle unter BlueZ bekommt deshalb trotzdem die Scan-Steuerung von `dbus-ble-sensors`, die BlueZ-Discovery von VenusOS_BLE und die GATT-Verbindung gleichzeitig ab. Das erklärt plausibel, warum er beim Nutzer nicht half.
- Onboard-WLAN und -Bluetooth teilen sich ein Funkteil (B2).

**Entscheidung:**
1. Ein USB-Dongle wird per `HCI_CHANNEL_USER` an diesen Dienst gebunden. Der Kernel meldet ihn gegenüber bluetoothd als entfernt: **BlueZ und VenusOS_BLE sehen ihn nicht mehr.** *Korrektur (Kernel-Quelle, ANALYSE B13):* Raw-HCI-Nutzer wie `dbus-ble-sensors` sperrt der User Channel **nicht** aus. Sie können weiter Scan-Kommandos an den Dongle schicken. Darum gilt zusätzlich:
   - **Einschwingzeit** (`settle_s`, Default 5 s) nach dem Öffnen, danach `HCI_Reset` und eigene Konfiguration.
   - **Fremdkommando-Erkennung:** Antworten auf Kommandos, die wir nicht gesendet haben, werden gezählt, geloggt und lösen ein Neusetzen des Scans aus.
   - **Scan-Watchdog** (`scan_watchdog_s`): Bleibt jedes Advertisement aus, wird der Scan neu gesetzt.
   - Vor jedem Verbindungsaufbau wird der Scan unbedingt abgeschaltet.
   - **Taktbindung (`phase_lock`):** dbus-ble-sensors schickt alle 10 s „Scan an“ (ANALYSE B13). Der Stack lernt die Periode aus den fremden Antworten und legt jeden Verbindungsaufbau direkt hinter einen Taktschlag. So bleiben ~10 s ungestörte Funkzeit; eine Sitzung braucht ohne Trigger 1–3 s, mit Trigger ~6 s.
   - Fremdes „Scan an“ während einer Verbindung wird sofort mit „Scan aus“ beantwortet. Bei laufendem eigenem Scan wird nur neu gesetzt, wenn danach nichts mehr empfangen wird (kein Dauer-Neusetzen im 10-s-Takt).
2. Darauf läuft ein eigener minimaler BLE-Central-Stack in reinem Python (`truma_lc/hci/stack.py`): passiver Scan, LE-Verbindung, ATT-Discovery, Lesen und Write-Command. Er beantwortet MTU-, Parameter-Update- und Server-Anfragen des Sensors und lehnt Pairing ab.
3. Der Dongle hängt an einem USB-Verlängerungskabel (z. B. 1–3 m) **nahe am Gaskasten und weg von der Pi-WLAN-Antenne**. Räumliche Trennung ist die einzige Maßnahme gegen die 2,4-GHz-Koexistenz, die ohne Zusatzelektronik wirkt.
4. Ruuvi, SmartBatterySense und PhoenixLoader bleiben unverändert auf dem Onboard-Bluetooth.

**Konsequenzen:**
- \+ Keine Konkurrenz um denselben Controller.
- \+ Volle Kontrolle über Scan-Duty-Cycle, Verbindungsparameter und Timeouts.
- \+ Keine Abhängigkeit von bluetoothd-Versionen (VenusOS_BLE dokumentiert fehlende Discovery-Methoden unter Venus 3.70).
- \+ Adresstyp (öffentlich/zufällig) kommt direkt aus dem Advertisement.
- − Pairing/Verschlüsselung wird nicht unterstützt. Nach Vorbild-Code (liest ohne Pairing) nicht nötig, aber nicht verifiziert (H9).
- − Eigener Stack = eigene Pflege.
- − Ein zweiter Dongle ist nötig (z. B. RTL8761B oder CSR8510; laut Vorbild scheitern Barrot-basierte Sticks).

**Verworfene Alternativen:**
- `dbus-ble-sensors` während der Messung über den Settings-Schalter pausieren: verändert persistente Einstellungen, schreibt bei jeder Messung auf die SD-Karte und unterbricht Ruuvi.
- Onboard-Bluetooth abschalten: nimmt Ruuvi, PhoenixLoader und SmartBatterySense die Grundlage.
- `bleak` oder `bumble`: Paketinstallation auf Venus nötig, und bleak bliebe an bluetoothd gebunden (also an die Konkurrenz).
- ESP32-Funkknoten: durch Vorgabe ausgeschlossen.

## ADR-007 – Adapterwahl ausschließlich per MAC, nie per hci-Nummer
**Status:** angenommen
**Kontext:** Beim Nutzer wurde der neue Dongle nach dem Reboot `hci0`. Der Kernel vergibt die Nummern nach Registrierungsreihenfolge (ANALYSE B12). VenusOS_BLE ist fest auf `hci0` verdrahtet (B11).
**Entscheidung:** Die Reihenfolge wird **nicht** erzwungen. Udev-Regeln benennen hci-Geräte nicht um, und ein späteres Laden von btusb wäre auf Venus (schreibgeschütztes, bei Updates ersetztes Root-Dateisystem) fragil. Stattdessen wählt jeder Beteiligte per MAC:
- truma-lc-bridge: `adapter_address` (Pflicht). Verweigert Nicht-USB-Adapter und wartet bzw. versucht es erneut, bis der Dongle erscheint.
- VenusOS_BLE: Patch `contrib/venusos_ble/0001-adapter-by-mac.patch` (neue Option `adapter_address` = MAC des Onboard-Chips, wartet bis zu 120 s auf den Adapter). Ohne Option bleibt das Verhalten wie bisher.
- dbus-ble-sensors: nutzt ohnehin alle Adapter, die BlueZ nicht exklusiv entzogen sind. Keine Änderung möglich oder nötig (siehe ADR-001 zu Fremdzugriffen).
- Kontrolle nach jedem Reboot: `tools/lc_probe.py who`.

## ADR-008 – Energiesparen beim Sensor
**Status:** angenommen (2026-12-02, Anlass: Sensorbatterie sinkt spürbar; Kälte ist eine mögliche Mitursache)
**Grundlage:** Herstellerangaben zum Energiebedarf liegen nicht vor. Die Rangfolge unten ist aus dem Messprinzip (Ultraschall) und allgemeinem BLE-Verhalten **abgeleitet, nicht gemessen**.

| Rang | Verbraucher beim Sensor | Maßnahme |
|------|------------------------|----------|
| 1 | aktiv ausgelöste Ultraschallmessung (Trigger) | `trigger_measurement = auto`: nur nach Start, bei `/Truma/MeasureNow` und höchstens alle 6 h; sonst den gespeicherten Wert lesen (Vorbild: bei **jeder** Abfrage) |
| 2 | Anzahl Verbindungen | adaptives Intervall 30 min → bis 3 h bei unverändertem Füllstand; Rückfall auf 30 min bei Änderung |
| 3 | Dauer/Funkereignisse je Verbindung | Handle-Cache (keine Discovery), Passwort-Cache, MTU-Austausch nur bei Discovery, schnelles Verbindungsintervall nur innerhalb des vom Sensor angebotenen Bereichs. Ohne Trigger: verbinden + 1 Lesezugriff + trennen |
| – | Scan-Antworten | Scan ist passiv: Der Sensor muss keine Scan-Responses senden |
| – | fehlgeschlagene Versuche | nur nach frischem verbindbarem Advertisement, Backoff, Stundenbudget |

**Messung per Knopfdruck:** Taster „Gas messen“ im GUI-Schaltbereich (Switchable-Output-API, Typ momentary), `/Truma/MeasureNow` per D-Bus/MQTT. Löst immer eine frische Ultraschallmessung aus. So bleiben lange automatische Intervalle alltagstauglich.

**Größte offene Chance:** H1, Messwerte direkt aus den Advertisements, also ganz ohne Verbindung. Prüfwerkzeug: `lc_probe.py adv-check`.

**Offenes Risiko:** Misst der Sensor ohne Trigger nie selbst (H4), wäre der gelesene Wert bis zu 6 h alt. Das prüft der Feldtest im Verifikationsplan; `trigger_min_interval_s` ist einstellbar.

## ADR-002 – Venus-Dienst ohne Fremdpakete
Laufzeit: Python-Standardbibliothek (inkl. `ctypes` für den User-Channel-`bind()`) plus das auf Venus vorhandene `dbus-python`, `gi` und `velib_python`. Kein `pip`/`opkg` beim Boot (vgl. B7). Installation unter `/data`, Boot-Hook in `/data/rc.local` (Muster aus VenusOS_BLE).

## ADR-003 – Funk-Etikette (für beide Transporte)
1. Verbinden **nur** nach einem frischen, *verbindbaren* Advertisement (ADV_IND/ADV_DIRECT_IND, Alter ≤ `adv_fresh_s`).
2. Exponentieller Backoff mit Jitter (60 s … 1 h).
3. Stündliches Versuchsbudget (Default 6).
4. Schlüssel-Cache, bei unplausibler Entschlüsselung einmal neu lesen.
5. Passiver Scan mit konfigurierbarem Duty-Cycle (Default 30 %). Während der Verbindung ist der Scan aus.
6. Über `/Truma/MeasureNow = 1` kann eine Messung angefordert werden (z. B. aus Node-RED). Das Budget gilt trotzdem.

## ADR-004 – Fallback-Transport BlueZ
`transport = bluez` nutzt bluetoothd über D-Bus (ohne bleak), für Systeme ohne zweiten Dongle. Er konkurriert mit allen anderen BLE-Diensten, daher gibt es eine systemweite `flock`-Sperre `/run/truma-lc/ble-gatt.lock`.

## ADR-005 – Darstellung als nativer Venus-Tank (LPG)
- Dienst `com.victronenergy.tank.truma_lc_<id>` mit `FluidType=8`.
- `Capacity`/`Remaining` in m³ über eine konfigurierbare Flüssigdichte (Default 0,51 kg/L = **Annahme**).
- Zusatzpfade `/Truma/{RemainingKg,BatteryPercent,Quality,Rssi,Source,AgeSeconds,MeasureNow}`.
- Der letzte Wert überlebt Neustarts; `/Status` wechselt auf Disconnected, wenn die geplante nächste Messung plus `stale_grace_s` (Standard 30 min) ausbleibt, frühestens nach `stale_after_s`. Ohne bekannte Fälligkeit (Wert nach Neustart wiederhergestellt) gilt das längste Intervall inkl. Jitter plus Reserve.

## ADR-006 – Lizenz
GPL-3.0-or-later. Es wurde kein Code des Vorbilds übernommen, nur dokumentierte Protokollfakten; RC4 ist ein Standardalgorithmus. Die gleiche Lizenz wie das Vorbild vermeidet Abgrenzungsfragen. *(Keine Rechtsberatung.)*

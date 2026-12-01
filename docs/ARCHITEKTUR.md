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
1. Ein USB-Dongle wird per `HCI_CHANNEL_USER` exklusiv an diesen Dienst gebunden. Der Linux-Kernel meldet ihn dann gegenüber bluetoothd als entfernt und verweigert weitere Bindungen. Damit ist der Dongle für BlueZ, `dbus-ble-sensors` und VenusOS_BLE **unsichtbar**.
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
- Der letzte Wert überlebt Neustarts; `/Status` wechselt nach `stale_after_s` auf Disconnected.

## ADR-006 – Lizenz
GPL-3.0-or-later. Es wurde kein Code des Vorbilds übernommen, nur dokumentierte Protokollfakten; RC4 ist ein Standardalgorithmus. Die gleiche Lizenz wie das Vorbild vermeidet Abgrenzungsfragen. *(Keine Rechtsberatung.)*

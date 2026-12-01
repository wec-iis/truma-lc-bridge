# Architektur und Entscheidungen (ADR)

```mermaid
flowchart LR
  LC[Truma LevelControl<br/>an der Gasflasche] -- BLE GATT<br/>(1 Verbindung, kurz) --> ESP
  subgraph Gaskasten
    ESP[ESP32-Knoten<br/>ESPHome-Komponente<br/>bevorzugt Ethernet]
  end
  ESP -- native API --> HA[Home Assistant]
  ESP -- UDP 18543<br/>JSON + HMAC-SHA256 --> SVC
  subgraph Venus OS Pi
    SVC[truma-lc-bridge<br/>Python stdlib + dbus]
    BZ[BlueZ<br/>Fallback-Transport] -.-> SVC
    SVC --> TANK[com.victronenergy.tank.truma_lc_*<br/>FluidType = LPG]
    TANK --> GUI[GUI / VRM / MQTT]
  end
  LC -. BLE GATT (Fallback, mit Etikette) .-> BZ
```

## ADR-001 – Funk aus dem Venus-Pi auslagern (ESP32-Knoten)
**Status:** angenommen
**Kontext:** Die BT/WLAN-Koexistenz auf dem Pi (Befund B2), die Raw-HCI-Übernahme aller Adapter durch `dbus-ble-sensors` (B3) und bereits drei Funkverbraucher (B5) machen eine zuverlässige GATT-Verbindung auf dem Pi unwahrscheinlich. Ein zweiter Dongle half beim Nutzer nicht.
**Entscheidung:** Ein ESP32 nahe der Flasche liest die LevelControl. **Bevorzugt mit Ethernet** (z. B. Olimex ESP32-POE): Bluetooth hat das Funkteil dort allein. Bei WLAN-Boards empfiehlt sich eine externe Antenne (z. B. ESP32-WROOM-32U), außerdem kein `bluetooth_proxy` auf demselben Knoten (Q8 #9).
**Konsequenzen:** + Kein Funkkonflikt mit Ruuvi, VenusOS_BLE und WLAN. + Bessere Reichweite in den (oft metallischen) Gaskasten. + Home Assistant bekommt die Werte nativ. − Zusatzhardware (ca. ein ESP32-Board) und eine Netzleitung bzw. WLAN.
**Verworfene Alternativen:** USB-Verlängerung mit Dongle am Gaskasten (B3: wird trotzdem von `dbus-ble-sensors` übernommen). `bluetooth_proxy` + HA-Integration (löst Venus nicht). Victron-UDP-Repeater (B4: kein Truma-Parser, kein GATT).

## ADR-002 – Venus-Dienst ohne Fremdpakete, Eingang per UDP
**Status:** angenommen
**Entscheidung:** Der Dienst nutzt `socket`/`json`/`hmac` aus der Standardbibliothek und das auf Venus vorhandene `dbus-python`, `gi` und `velib_python`. Der ESP schickt signierte UDP-Datagramme (HMAC-SHA256, Replay-Schutz über `boot`+`seq`). Es gibt keinen Broker und kein `opkg` oder `pip` beim Boot (B7).
**Konsequenz:** Funktioniert offline im Fahrzeug und übersteht Venus-Updates (Installation unter `/data`, Boot-Hook in `/data/rc.local`, Muster wie in Q2). MQTT bleibt optional: Wer dbus-mqtt-devices nutzt, kann parallel anbinden.

## ADR-003 – Lokaler BlueZ-Transport nur als Fallback, mit „Funk-Etikette“
**Status:** angenommen
**Entscheidung:** Für Setups ohne ESP gibt es einen GATT-Client über die BlueZ-D-Bus-API, ohne bleak. Es gelten folgende Regeln:
1. Verbindung **nur**, wenn der Sensor innerhalb von `adv_fresh_s` advertised hat (dann ist er in Reichweite).
2. Exponentieller Backoff mit Jitter (60 s … 1 h) statt fester Wiederholungen.
3. Stündliches Versuchsbudget (Default 6).
4. Systemweite `flock`-Sperre `/run/truma-lc/ble-gatt.lock`, die andere Eigenbauten mitnutzen können.
5. Der Schlüssel wird gecacht. Bei unplausibler Entschlüsselung wird er einmal neu gelesen.
6. GATT läuft in einem Worker-Thread auf einer privaten Bus-Verbindung. Der Venus-Dienst blockiert nie.
7. Modus `auto`: Lokal wird nur gefunkt, solange kein ESP-Knoten liefert (`grace_s`).

## ADR-004 – Darstellung als nativer Venus-Tank (LPG)
**Entscheidung:** Der Dienst heißt `com.victronenergy.tank.truma_lc_<id>`, mit `FluidType=8`. `Capacity` und `Remaining` stehen in m³ (über eine konfigurierbare Flüssigdichte; Default 0,51 kg/L ist eine **Annahme**). Dazu kommen `/Truma/RemainingKg`, `/Truma/BatteryPercent`, `/Truma/Quality`, `/Truma/Source` und `/Truma/AgeSeconds`. Der letzte Wert überlebt Neustarts, `/Status` wechselt nach `stale_after_s` auf „Disconnected“.

## ADR-005 – Eine Parser-Referenz
**Entscheidung:** Der ESP überträgt den **entschlüsselten Klartext** (`dec`). Geparst wird auf Venus mit `protocol.parse_plaintext`. Korrekturen am Format (z. B. H3) sind so nur an einer Stelle in Python nötig; die ESP-Werte für Home Assistant müssen dann nachgezogen werden.

## ADR-006 – Lizenz
GPL-3.0-or-later. Es wurde kein Code des Vorbilds übernommen, nur dokumentierte Protokollfakten, und RC4 ist ein Standardalgorithmus. Die gleiche Lizenz wie das Vorbild vermeidet aber jede Abgrenzungsfrage und erleichtert spätere Rückflüsse. *(Rechtliche Bewertung: keine Rechtsberatung.)*

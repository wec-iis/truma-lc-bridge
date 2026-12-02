# Verifikationsplan: offene Hypothesen

Stand 2026-12-02: H8, H9 und H12 sind durch einen Feldtest am Venus-Pi des Nutzers bestätigt (Venus-Kernel 5.10.110, Raspberry Pi 4, USB-Dongle RTL8761B, Sensor-Adresstyp „public“). Die übrigen Punkte sind **nicht** belegt. Der Code ist so gebaut, dass er bei jedem
Ausgang dieser Tests korrekt bleibt bzw. per Konfiguration anpassbar ist.

| ID | Hypothese | Warum relevant | Test (Werkzeug) | Erfolgskriterium |
|----|-----------|----------------|-----------------|------------------|
| H1 | Die wechselnden Bytes im Advertisement neuerer Firmware enthalten (verschlüsselte) Messwerte | Dann wäre ein **passiver** Empfang ohne Verbindung möglich: kein Single-Connection-Konflikt, keine Sensorbatterie-Last, kein Verbindungsaufbau mehr nötig | `tools/lc_probe.py hci-scan --dongle … --seconds 3600` (oder `adv_log_path` im Dienst) parallel zu App-Ablesungen; Bytes mit dem Passwort-Schlüssel per RC4 entschlüsseln und mit dem Füllstand korrelieren | Reproduzierbare Abbildung Bytes → %/kg |
| H2 | Das 5-Byte-Passwort ist pro Gerät konstant | Schlüssel-Cache spart einen GATT-Read pro Messung | `lc_probe.py gatt <MAC>` mehrfach, auch nach Batteriewechsel und Neukopplung in der App | Identische Werte; sonst greift der eingebaute Neu-Lese-Pfad |
| H3 | Temperatur ist ein vorzeichenbehaftetes Byte | Korrekte Werte < 0 °C | Messung bei Frost (Gefrierfach-Test mit leerer Flasche oder Winterbetrieb) | Rohbyte ≥ 0xF6 bei negativer Umgebung; sonst `_int8` in `protocol.py` zurücknehmen |
| H4 | Ohne Trigger (`0x03/0x02`) liefert `22bfa610` den letzten Messwert des Sensors | Messen ohne Schreibzugriff schont möglicherweise Flash/Batterie | `lc_probe.py gatt <MAC> --no-trigger` vs. mit Trigger, jeweils nach Verbrauch | Werte ändern sich auch ohne Trigger plausibel → `trigger_measurement = no` |
| H5 | Der Raw-HCI-Scan von `dbus-ble-sensors` stört BlueZ-GATT-Verbindungen | Erklärt, warum der Zweit-Dongle unter BlueZ nicht half; relevant für `transport = bluez` | `transport = bluez` mit `-vv` betreiben, Erfolgsquote mit `/Settings/BleSensors/Bluetooth/Enabled` = 1 vs. 0 vergleichen (je 24 h) | Signifikant höhere Erfolgsquote bei 0 |
| H6 | Ist der Sensor an ein iNet X gekoppelt, scheitert/stört direkter GATT-Zugriff | Einzelverbindung: Panel und Dienst könnten sich gegenseitig blockieren | Nur bei vorhandenem iNet X: Panel-Anzeige und `lc_probe.py gatt` im Wechsel | Dokumentieren; ggf. Intervall erhöhen |
| H8 ✅ | **Bestätigt 2026-12-02** (exklusive Übernahme von hci1 gelungen). Venus-OS-Kernel erlaubt den HCI User Channel für den USB-Dongle; bluetoothd gibt ihn frei; Ruuvi (dbus-ble-sensors) und VenusOS_BLE laufen auf dem Onboard-Chip weiter | Grundlage von ADR-001 | Dienst starten; `lc_probe.py who`, `bluetoothctl list`; Ruuvi-/Victron-Werte 24 h beobachten | Dongle nicht mehr in BlueZ, Ruuvi/VenusOS_BLE (mit Patch, `adapter_address` = Onboard-MAC) unverändert aktiv |
| H9 ✅ | **Bestätigt 2026-12-02** (Messung ohne Pairing gelesen). Die LevelControl verlangt kein Pairing/keine Verschlüsselung für die GATT-Zugriffe | Der Mini-Stack unterstützt kein SMP | `lc_probe.py hci-read --dongle … <MAC>` | Messung gelingt; bei ATT-Fehler 0x05/0x0F oder „Sensor verlangt Pairing“ im Log → SMP nachrüsten |
| H10 | ~~Der Onboard-Chip bleibt nach dem Booten `hci0`~~ **Widerlegt** (Nutzer, 2026-12-01: Dongle wurde `hci0`). Ersetzt durch ADR-007 | – | `lc_probe.py who` nach mehreren Kaltstarts, nur zur Dokumentation der Streuung | Mit MAC-basierter Wahl ist die Nummer egal |
| H12 ✅ | **Bestätigt 2026-12-02**: 3 fremde Antworten während der Einschwingzeit (zuletzt 0x200B = LE Set Scan Parameters), 6 insgesamt; Messung trotzdem erfolgreich. dbus-ble-sensors greift trotz User Channel per Raw-HCI auf den Dongle zu (B13) | Könnte unseren Scan stören | Dienst laufen lassen; Log auf „fremdes HCI-Kommando“ und `dmesg \| grep "tx timeout"` prüfen; `lc_probe.py who` (taucht der Dongle in der dbus-ble-sensors-Spalte auf?) | Häufigkeit dokumentieren; Messungen gelingen trotzdem (Watchdog/Neusetzen greift) |
| H11 | 30 % Scan-Duty auf dem Dongle beeinträchtigt das Pi-WLAN nicht messbar | 2,4-GHz-Koexistenz (B2) | `iperf3`/Ping-Verlust über WLAN mit Dienst an/aus, Dongle nah/fern | Kein relevanter Unterschied; sonst `scan_window_ms` senken oder Kabel verlängern |
| H13 | Die erste Messung dauerte 48 s; Ursache ist die GATT-Discovery (31 Charakteristiken bei 23-Byte-MTU) und/oder ein vom Sensor gewünschtes langsames Verbindungsintervall | Funkzeit und Batterie | `hci-read` (zeigt jetzt Zeiten je Phase und die Intervall-Wünsche des Sensors) | Discovery-Anteil dokumentieren; ab der 2. Messung entfällt sie (Handle-Cache) |
| H7 | Die Flüssigdichte 0,51 kg/L passt zur genutzten Gassorte | Korrektes `/Remaining` in m³ | Gassorte laut Flaschenetikett / Lieferant | Wert in `lpg_density_kg_l` anpassen |

## Umgebungsdiagnose
`sh tools/venus_bt_diag.sh > /data/bt-diag.txt` dokumentiert Adapter, Dienste,
`dbus-ble-sensors`-Einstellungen, WLAN-Band/-Kanal und Kernelmeldungen. Das ist die
Basis, um Befund B2 auf dem konkreten Gerät zu quantifizieren (z. B. WLAN auf
5 GHz oder Ethernet umstellen und die Erfolgsquote vergleichen).

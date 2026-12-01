# Verifikationsplan: offene Hypothesen

Diese Punkte sind **nicht** belegt. Der Code ist so gebaut, dass er bei jedem
Ausgang dieser Tests korrekt bleibt bzw. per Konfiguration anpassbar ist.

| ID | Hypothese | Warum relevant | Test (Werkzeug) | Erfolgskriterium |
|----|-----------|----------------|-----------------|------------------|
| H1 | Die wechselnden Bytes im Advertisement neuerer Firmware enthalten (verschlüsselte) Messwerte | Dann wäre ein **passiver** Empfang ohne Verbindung möglich: kein Single-Connection-Konflikt, keine Sensorbatterie-Last, nutzbar über den Victron-UDP-Repeater | `tools/lc_probe.py scan --seconds 3600 --csv adv.csv` parallel zu App-Ablesungen; Bytes mit dem Passwort-Schlüssel per RC4 entschlüsseln und mit dem Füllstand korrelieren | Reproduzierbare Abbildung Bytes → %/kg |
| H2 | Das 5-Byte-Passwort ist pro Gerät konstant | Schlüssel-Cache spart einen GATT-Read pro Messung | `lc_probe.py gatt <MAC>` mehrfach, auch nach Batteriewechsel und Neukopplung in der App | Identische Werte; sonst greift der eingebaute Neu-Lese-Pfad |
| H3 | Temperatur ist ein vorzeichenbehaftetes Byte | Korrekte Werte < 0 °C | Messung bei Frost (Gefrierfach-Test mit leerer Flasche oder Winterbetrieb) | Rohbyte ≥ 0xF6 bei negativer Umgebung; sonst `_int8` in `protocol.py` zurücknehmen |
| H4 | Ohne Trigger (`0x03/0x02`) liefert `22bfa610` den letzten Messwert des Sensors | Messen ohne Schreibzugriff schont möglicherweise Flash/Batterie | `lc_probe.py gatt <MAC> --no-trigger` vs. mit Trigger, jeweils nach Verbrauch | Werte ändern sich auch ohne Trigger plausibel → `trigger_measurement = no` |
| H5 | Der Raw-HCI-Scan von `dbus-ble-sensors` stört BlueZ-GATT-Verbindungen | Erklärt Verbindungsabbrüche auf dem Pi | Lokalen Transport mit `-vv` betreiben, Erfolgsquote mit `/Settings/BleSensors/Bluetooth/Enabled` = 1 vs. 0 vergleichen (je 24 h) | Signifikant höhere Erfolgsquote bei 0 |
| H6 | Ist der Sensor an ein iNet X gekoppelt, scheitert/stört direkter GATT-Zugriff | Wahl zwischen ESP-Direktweg und iNet-X-Weg | Nur bei vorhandenem iNet X: Panel-Anzeige und `lc_probe.py gatt` im Wechsel | Dokumentieren; ggf. iNet-X-Weg (Q7) bevorzugen |
| H7 | Die Flüssigdichte 0,51 kg/L passt zur genutzten Gassorte | Korrektes `/Remaining` in m³ | Gassorte laut Flaschenetikett / Lieferant | Wert in `lpg_density_kg_l` anpassen |

## Umgebungsdiagnose
`sh tools/venus_bt_diag.sh > /data/bt-diag.txt` dokumentiert Adapter, Dienste,
`dbus-ble-sensors`-Einstellungen, WLAN-Band/-Kanal und Kernelmeldungen. Das ist die
Basis, um Befund B2 auf dem konkreten Gerät zu quantifizieren (z. B. WLAN auf
5 GHz oder Ethernet umstellen und die Erfolgsquote vergleichen).

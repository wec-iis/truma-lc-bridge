# Sichern und Zurückstellen

Alle Änderungen liegen unter `/data` (Venus-Systempartition, Firmware und Victron-Einstellungen bleiben unberührt). Jeder Schritt ist umkehrbar. Der Ablauf wurde in einer nachgebildeten `/data`-Struktur einmal durchgespielt (Sicherung → Installation → Patch → Rückbau → byte-genauer Vergleich); **auf einem echten Venus-Gerät ist er nicht getestet.**

## Vor dem ersten Schritt: Sicherung

```bash
sh /data/truma-lc-bridge/venus-os/backup.sh
```
Legt `/data/truma-lc-backup/<Zeitstempel>/` an mit:
- `rc.local`
- den sechs Dateien von VenusOS_BLE, die die Patches oder die Konfiguration berühren (`venus_dbus.py` erst seit Patch 2: **vor Patch 2 neu sichern**, ältere Sicherungen enthalten sie nicht)
- `MANIFEST.txt`: Prüfsummen, Dienstliste, Bluetooth-Adapter

## Alles zurückstellen

```bash
sh /data/truma-lc-bridge/venus-os/rollback.sh
```
Das Skript:
1. stoppt truma-lc-bridge und entfernt den Dienst-Link und den Boot-Eintrag,
2. spielt `rc.local` und **Code und `config.toml` von VenusOS_BLE gemeinsam** zurück,
3. prüft die Prüfsummen und startet VenusOS_BLE neu.

Konfiguration und Zustand unter `/data/truma-lc` bleiben erhalten. Mit `--purge` werden sie ebenfalls entfernt. Ein `reboot` danach stellt zusätzlich alle Laufzeitzustände her.

## Was wird wodurch zurückgesetzt?

| Änderung | Wo | Rückweg | Hinweis |
|----------|----|---------|---------|
| truma-lc-bridge-Dienst | `/service/truma-lc-bridge` (Link auf `/data/truma-lc/service`), Block in `/data/rc.local` | `uninstall.sh` (Teil von `rollback.sh`) | – |
| Dongle exklusiv belegt | nur zur Laufzeit | Dienst stoppen. Beim Schließen des Sockets gibt der Kernel den Dongle an BlueZ zurück (`hci_sock_release`: `HCI_USER_CHANNEL` löschen, `mgmt_index_added`). Notfalls Dongle abziehen oder rebooten. | [Kernel-Quelle](https://github.com/raspberrypi/linux/blob/rpi-6.6.y/net/bluetooth/hci_sock.c) |
| Patch VenusOS_BLE | 3 Python-Dateien + Beispielkonfiguration | `rollback.sh`; alternativ `patch -R -p1 < …/0001-adapter-by-mac.patch` (bzw. `alt/0001-adapter-by-mac-de.patch`, falls die deutsch kommentierte Fassung eingespielt ist) | – |
| Patch 2 VenusOS_BLE (SoC aus Spannung) | `config.py`, `venus_dbus.py`, Beispielkonfiguration | `patch -R -p1 < …/0002-soc-from-voltage.patch` (nimmt nur Patch 2 zurück; bei älterer eingespielter Version die passende Datei aus `alt/`); `rollback.sh` stellt den Stand der verwendeten Sicherung her | Mit älterer Sicherung bleibt `venus_dbus.py` gepatcht. Das ist unschädlich, der SoC bleibt dann leer. |
| `soc_from_voltage` in `config.toml` | `/data/victron-ble-dbus/config.toml` | Zeile löschen | Das originale VenusOS_BLE ignoriert die Zeile (unbekannte Schlüssel werden nicht ausgewertet, `_parse_device`) |
| `adapter_address` in `config.toml` | `/data/victron-ble-dbus/config.toml` | `rollback.sh` bzw. Zeile löschen | **Pflicht zusammen mit dem Code.** Das originale VenusOS_BLE bricht mit dieser Zeile beim Start ab (`TypeError … unexpected keyword argument 'adapter_address'`, hier nachgestellt). |
| Konfiguration/Zustand truma-lc-bridge | `/data/truma-lc/` | `rollback.sh --purge` | Ungenutzt harmlos |
| Diagnose (`who`, `adapters`) | – | – | Nur lesend |
| Diagnose (`hci-scan`, `hci-read`) | nur zur Laufzeit | Programm endet → Dongle frei | – |

## Fallstricke

- **VenusOS_BLE neu starten nur mit `svc -k`.** `svc -t` hat im Feld nichts bewirkt: Der Prozess fängt SIGTERM über asyncio ab, seine Hauptschleife blockiert aber in GLib (vermutete Ursache, `__main__.py`). Alter Code bleibt dann im Speicher.

- **VenusOS_BLE aktualisieren** (z. B. neue Version einspielen) überschreibt den Patch, die Zeile `adapter_address` bleibt aber in `config.toml` stehen → VenusOS_BLE startet nicht. Nach jedem Update den Patch neu einspielen oder die Zeile entfernen.
- **Venus-OS-Update** ersetzt die Systempartition. Alles hier liegt unter `/data` und bleibt erhalten, ebenso der Boot-Eintrag in `/data/rc.local`.

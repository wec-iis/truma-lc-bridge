# Machbarkeit: Truma Combi (CP Plus + iNet Box) über Venus OS steuern

Stand 2026-12-07, ergänzt 2026-12-11. Abschnitt 1 und 2 beruhen auf den Quelltexten; die Paket- und Adapterwerte sind
am 2026-12-11 auf dem Pi bestätigt (Abschnitt 1a). **Eine Verbindung zur iNet Box ist noch nicht getestet.**
Belegte Aussagen nennen ihre Quelle, Annahmen sind als *Annahme* gekennzeichnet.

Ausgangslage: Combi mit CP Plus und klassischer iNet Box. Weg A (Bluetooth zur vorhandenen Box, Pi gibt sich als
Truma-App aus) nach dem Vorbild [Lorilonlon/truma-home-assistant-bridge](https://github.com/Lorilonlon/truma-home-assistant-bridge)
(MIT, Python, BlueZ über `dbus-next`).

## 1. Pakete auf Venus OS

Grundlage: Release-Tag `v3.85` von [victronenergy/meta-victronenergy](https://github.com/victronenergy/meta-victronenergy),
dazu die Zweige `b3.80` von `victronenergy/openembedded-core` und `victronenergy/meta-openembedded`, die das
`venus`-Repo für v3.85 einträgt.

| Bedarf der Vorlage | Venus OS v3.85 (Raspberry Pi) | Beleg | Bewertung |
|---|---|---|---|
| Python ≥ 3.8 | Python **3.12.15** (auf dem Pi; der Buildzweig `b3.80` enthält heute 3.12.16, v3.85 wurde also mit einem älteren Stand gebaut) | `python3 -V` auf dem Pi | ✅ |
| BlueZ mit LE-Werbung, GATT-Server, Agent | BlueZ **5.72**, `bluetoothd -E` (experimentell an), `ControllerMode = le`, `Privacy = device` | `oe-core b3.80: bluez5_5.72.bb`; `meta-venus/recipes-connectivity/bluez5/files/{init.default,ble.conf}` | ✅ grundsätzlich; Privacy siehe Risiken |
| `dbus-next 0.2.3` | **nicht** im Image. Rezept existiert in meta-python, ein Paket im Victron-Feed ist nicht belegt | `meta-openembedded b3.80: python3-dbus-next_0.2.3.bb` | ⚠️ ersetzen |
| (Ersatz) `dbus-fast` | **2.21.1 im Image**, weil `dbus-shelly` es braucht; `dbus-shelly` ist auf allen Maschinen außer CCGX installiert | `dbus-shelly_2.17.bb` (RDEPENDS), `packagegroup-venus-machine.bb` Z. 125–127, `venus-image.inc` | ✅ |
| `aiohttp` (Weboberfläche der Vorlage) | **3.9.5 im Image** (ebenfalls über `dbus-shelly`) | wie oben | ✅, brauchen wir aber nicht |
| `paho-mqtt` | nicht im Image | – | entfällt: Wir sprechen D-Bus direkt, nicht MQTT |
| `vedbus`/`dbus-python` für einen Venus-Dienst | vorhanden (nutzt truma-lc-bridge bereits) | `venus_tank.py` | ✅ |

**Folgerung:** Ohne `pip` und ohne Zusatzpakete geht es, wenn die BlueZ-Seite der Vorlage auf `dbus-fast` umgestellt
wird. Die Vorlage importiert aus `dbus_next` nur `Message`, `MessageType`, `Variant`, `BusType`, `DBusError`,
`aio.MessageBus`, `constants.PropertyAccess` und `service.{ServiceInterface, method, dbus_property}`. `dbus-fast`
ist ein Fork von `dbus-next` mit denselben Namen unter `dbus_fast`. *Annahme:* Die Umstellung ist im Wesentlichen ein
Austausch der Importe; geprüft wird das erst mit dem Probe-Werkzeug (Abschnitt 5). Ein Präzedenzfall auf Venus:
[daaaaan/truma-inetx-ble](https://github.com/daaaaan/truma-inetx-ble) nutzt `dbus-fast` mit BlueZ inklusive eigenem
`org.bluez.Agent1` auf einem Cerbo GX (dort allerdings per `pip` nachinstalliert, und als Central, nicht als Peripheral).

Die Vorlage nutzt diese BlueZ-Schnittstellen: `Adapter1`, `AgentManager1`/`Agent1` (`NoInputNoOutput`, als
Standard-Agent), `GattManager1`, `GattService1`, `GattCharacteristic1`, `LEAdvertisingManager1`, `LEAdvertisement1`,
`Device1` (`Trusted`). Alle gibt es in BlueZ 5.72.

### 1a. Auf dem Pi bestätigt (2026-12-11, nur lesende Befehle)

| Prüfung | Ergebnis | Befehl |
|---|---|---|
| Venus OS | v3.85 (Build 20261022164917) | `cat /opt/victronenergy/version` |
| Python | 3.12.15 | `python3 -V` |
| BlueZ | 5.72, läuft als `/usr/libexec/bluetooth/bluetoothd -E -f /etc/bluetooth/ble.conf` (nicht im PATH) | `ps`, `bluetoothd -v`, `bluetoothctl --version` |
| `dbus-fast` / `aiohttp` | 2.21.1 / 3.9.5, ohne `pip` | `importlib.metadata.version` |
| `ble.conf` | `ControllerMode = le`, `Privacy = device`, `ReverseServiceDiscovery = false` | `cat /etc/bluetooth/ble.conf` |
| Adapter in BlueZ | nur der Onboard-Chip `DC:A6:32:80:93:FA` (der Dongle gehört der Gas-Bridge) | `bluetoothctl list` |
| Rollen | `central`, `peripheral` | `bluetoothctl show` |
| Werbung | 4 Plätze, 1 belegt; max. 31 Byte Werbedaten und 31 Byte Scan-Antwort | `bluetoothctl show` |
| GATT-Server | BlueZ hat bereits 3 herstellerspezifische Dienste registriert (`68c10001-…`, `97580001-…`, `306b0001-…`); *Annahme:* von Victrons eigenem Bluetooth-Dienst | `bluetoothctl show` |
| `Pairable`, `Discoverable` | beide `yes` | `bluetoothctl show` |
| `/data/apps` | fehlt (auf v3.85 erwartet; nur für 3b nötig) | `ls /data/apps` |

Hinweis: Die Shell auf Venus ist BusyBox, `head -60` geht dort nicht, nur `head -n 60`.

## 2. Risiken auf der Bluetooth-Seite

| # | Risiko | Warum | Prüfung |
|---|---|---|---|
| R1 | Onboard-Chip als Peripheral neben VenusOS_BLE (Discovery) und dbus-ble-sensors (Raw-HCI-Scan) | Der Dongle gehört exklusiv der Gas-Bridge, unser Mini-Stack kann weder werben noch koppeln. Also bleibt nur BlueZ auf dem Onboard-Chip. Ob Werbung, eingehende Verbindung und Kopplung neben den Scans stabil laufen, ist offen | Probe-Werkzeug, Kopplung und 24 h Dauerverbindung |
| R2 | Onboard-BCM-Chip und GATT | truma-inetx-ble schreibt: „the Cerbo's onboard BCM Bluetooth has issues with BLE GATT“ und nutzt einen RTL8761BU-Dongle. Betrifft einen Cerbo, nicht den Pi, und ist nicht weiter belegt | wie R1 |
| R3 | Zeitproblem beim Koppeln | Die Vorlage beschreibt Boxen, die bei zu früher Verschlüsselung die Kopplung abbrechen, und verzögert diese per `LD_PRELOAD` in `bluetoothd` (`truma_bluetooth_compat`). Auf Venus läge das im Rootfs (`/etc/default/bluetooth`) und ginge bei jedem Firmware-Update verloren | Erst prüfen, ob die eigene Box es braucht |
| R4 | `Privacy = device` | Venus lässt BlueZ mit privater, wechselnder Adresse werben. *Annahme:* Nach der Kopplung erkennt die Box den Pi über den ausgetauschten Schlüssel (IRK) wieder. Nicht belegt | Kopplung, Neustart des Pi, Wiederverbindung |
| R5 | Nur eine Verbindung an der Box | Solange der Pi verbunden ist, ist die Truma-App ausgesperrt (Vorlage und S.O.C. übereinstimmend) | „Nur bei Bedarf verbinden“ wie bei S.O.C. vorsehen |
| R6 | Standard-Agent | Die Vorlage meldet sich als Standard-Agent von BlueZ an. *Annahme:* Auf Venus gibt es keinen anderen Standard-Agenten; nicht geprüft | `busctl` bzw. Log beim Start |

### 2a. Befund Probelauf 2026-12-11: Venus legt keinen GATT-Client an

`inetbox_probe.py pair` an der echten Box (`3C:E4:B0:B5:38:15`): Die Box verband sich nach Tastendruck mit dem Pi,
koppelte (`Bonded: True`, ohne `LD_PRELOAD`-Eingriff, der Agent wurde nicht gefragt) und abonnierte den App-Dienst.
Nach rund 60 s trennte sie wieder; der Pi konnte nichts lesen.

Ursache: Venus setzt in `/etc/bluetooth/ble.conf` `ReverseServiceDiscovery = false`. BlueZ 5.72 legt dann für
Verbindungen, die die Gegenstelle aufgebaut hat, keinen GATT-Client an (`src/device.c`, `gatt_client_init`:
„Reverse service discovery disabled: skipping GATT client“). Der Standardwert in BlueZ ist `true` (`src/main.c`),
deshalb tritt das unter Home Assistant OS nicht auf. Die Box wirbt selbst nicht (`bluetoothctl info` ohne RSSI),
der Pi kann sich also nicht seinerseits verbinden.

Konsequenz: R3 und R6 sind entschärft. Weg A braucht auf Venus `ReverseServiceDiscovery = true`. Nächster Test:
die Einstellung nur zur Laufzeit per Bind-Mount ändern (ein Neustart stellt den Originalzustand her).

### 2b. Befund 2026-12-12: Zeitproblem beim Wiederverbinden (R3) bestätigt

Mit `ReverseServiceDiscovery = true` (Bind-Mount, nur zur Laufzeit) und bestehender Kopplung verband sich die Box
ab 2,9 s rund 220 Mal für jeweils etwa 0,25 s und trennte sofort wieder. BlueZ 5.72 verlangt bei gekoppelten Geräten
sofort die Verschlüsselung (`src/device.c`: „Elevating security level since LTK is available“). Das ist das in der
Vorlage beschriebene Zeitproblem; dort hilft eine Verzögerung um 800 ms per `LD_PRELOAD`. Eigene Fassung:
`contrib/inetbox_delay/`. Die Kopplung übersteht einen Neustart des Pi (`Paired: yes` nach Reboot).

## 3. Bedienung in gui-v2: drei Wege

### 3a. Eigener Dienst mit Schaltelementen (Switch-Pane), ab v3.85 nutzbar – **empfohlen**

gui-v2 1.3.22 (in Venus v3.85) kennt im Schaltbereich diese Typen
(`src/enums.h`, `SwitchableOutput_Type`): Momentary 0, Toggle 1, Dimmable 2, **TemperatureSetpoint 3**,
**SteppedSwitch 4**, **Dropdown 6**, BasicSlider 7, NumericInput 8, ThreeStateSwitch 9 u. a.

Pfade laut Quelltext (`components/switches/delegates/SwitchableOutputCardDelegate_{3,4,6}.qml`, `src/switchableoutput.cpp`):

| Element | Typ | Pfade unter `/SwitchableOutput/<id>/` |
|---|---|---|
| Heizung ein/aus + Soll 5–30 °C, Ist-Raumtemperatur | 3 TemperatureSetpoint | `State`, `Dimming` (Soll), `Measurement` (Ist), `Settings/DimmingMin`, `Settings/DimmingMax`, `Settings/StepSize` |
| Gebläse Eco/High | 4 SteppedSwitch oder 6 Dropdown | `Dimming` (1-basiert), `Settings/DimmingMax` bzw. `Settings/Labels` |
| Warmwasser Aus/40/60/Boost | 6 Dropdown | `Dimming`, `Settings/Labels` |
| Anzeige Wassertemperatur, Spannung, Störung | eigene Temperatur-/Generic-Input-Dienste | wie Gas-Bridge (H15) |

Vorteile: kein Eingriff in gui-v2, überlebt Firmware-Updates, erscheint auch in Remote Console und VRM.
Belegte Vorbilder:
- **truma-lc-bridge selbst**: Taster „Gas messen“ über `/SwitchableOutput` auf v3.85 im Feld bestätigt (H15).
- [Born2Ski/MaxxFanBridge](https://github.com/Born2Ski/MaxxFanBridge): ein Python-Dienst `com.victronenergy.switch.<id>` je Gerät
  mit Dropdown, Slider und Temperatur-Sollwert auf einem Raspberry Pi mit **Venus OS 3.85**; Einstellungen in
  `com.victronenergy.settings`. Laut README „Nothing here has met a fan yet“, also nicht an Hardware erprobt.
- [Born2Ski/AfterburnerVenus](https://github.com/Born2Ski/AfterburnerVenus): Dieselheizung im Schaltbereich (an/aus, Sollwert-Slider,
  Status), Node-RED, „Venus OS v3.85 or newer“.

### 3b. gui-v2-Plugin mit eigener Seite – erst ab gui-v2 1.4.6 sinnvoll

Offizieller Weg laut `gui-v2/.github/gui-plugins.md`: Datei `<Name>.json` (vom `gui-v2-plugin-compiler.py` erzeugt) nach
`/data/apps/available/<Name>/gui-v2/`, Symlink nach `/data/apps/enabled/<Name>`, dann `svc -t /service/start-gui`.

| gui-v2 | Venus OS | Was geht |
|---|---|---|
| 1.3.22 | v3.85 | nur Settings → Integrationen → UI-Plugins und Unterseiten in der Geräteliste; QML gegen das interne Modul `Victron.VenusOS` (keine stabile Schnittstelle). Navigationsseiten werden nur eingelesen, nicht angezeigt (geprüft: `SwipePageModel.qml` ohne `pluginPages`) |
| 1.3.29 | v3.86 | wie 1.3.22 (geprüft) |
| ab 1.4.1 | v3.90-Beta-Reihe (laut gui-plugins.md: „Since Venus OS v3.90-beta15 …“) | stabile Schnittstelle `Victron.GuiPlugins` (`PluginPage`, `PluginListSwitch`, `PluginListSlider`, `PluginListRadioButtonGroup`, `PluginDataItem`, …) |
| ab 1.4.6 (2026-11-26) | Entwicklungszweig | **eigene Seite in der Navigationsleiste** und **Karten** im Controls-/Switches-Bereich (geprüft: `pluginPages` und `PluginCardLoader.qml` erst in 1.4.6) |

Eine Plugin-Seite liest und schreibt über `PluginDataItem` die Pfade unseres Dienstes. Der Dienst aus 3a wäre also auch
die Datengrundlage für ein späteres Plugin. MaxxFanBridge macht genau das: Schaltkarten ab 3.85 und zusätzlich eine
Plugin-Karte, die sich ab gui-v2 1.4.6 selbst einblendet. Der gleiche Ansatz in
[tukutt/venus-os-gui-v2-forecast-plugin](https://github.com/tukutt/venus-os-gui-v2-forecast-plugin) (MIT): Navigationsseite ab 1.4.6, Fallback unter UI-Plugins.

### 3c. Rootfs-Patch einer Navigationsseite – nicht empfohlen

[Mathieu0994/Victron-x-Truma-Integration-](https://github.com/Mathieu0994/Victron-x-Truma-Integration-) (MIT, iNet X, Cerbo, v3.79) fügt eine eigene Seite
in die Hauptnavigation ein, indem es `SwipePageModel.qml` im Rootfs ändert und die Zeile `prefer :/qt/qml/Victron/VenusOS/`
aus `qmldir` entfernt (`docs/swipe-page.md`). Laut Autor geht das bei jedem Firmware-Update verloren und wirkt nicht in
der Remote Console. Mit 3a/3b überflüssig.

## 4. Sicherheitsregeln (übernommen aus AfterburnerVenus, an Truma angepasst)

1. Ein Neustart von Pi oder Dienst **schaltet nie** die Heizung ein. Erst nach der ersten Statusmeldung der Box die
   Bedienelemente zeigen, und zwar mit dem Zustand der Box.
2. Befehle nur bei Bedienung, nie wiederholt oder gepuffert, nur solange die Box verbunden ist. Ohne Verbindung die
   Bedienelemente ausblenden (`ShowUIControl`) oder als offline kennzeichnen.
3. CP Plus und Truma-App bleiben maßgeblich; die Anzeige folgt der Box.
4. Schreiben erst nach ausdrücklicher Freigabe in der Konfiguration (wie `allow_control` der Vorlage); Start nur lesend.
5. Frostschutz nicht vom Pi abhängig machen (Warnung der Vorlage).

## 5. Nächste Schritte

1. ~~Auf dem Pi die Annahmen prüfen~~ erledigt 2026-12-11, siehe 1a.
2. Probelauf mit `tools/inetbox_probe.py` (siehe unten). Klärt R1, R3, R4, R6.
3. Bei Erfolg: ADR in `ARCHITEKTUR.md` (eigenes Repo oder Teil dieses Projekts), dann Dienst nach 3a, Schreiben hinter
   einer Freigabe, Sicherheitsregeln aus Abschnitt 4.
4. Plugin-Seite (3b) erst, wenn Venus OS mit gui-v2 ≥ 1.4.6 als Release erscheint.

### Probelauf mit `tools/inetbox_probe.py`

Das Werkzeug schreibt **nie** auf die Box (kein `WriteValue`, kein Abonnieren). Es nutzt nur `dbus-fast` und BlueZ auf
dem Onboard-Chip. Am Ende meldet es Werbung, GATT-Dienst und Agent wieder ab und trennt die Box, damit die Truma-App
wieder verbinden kann. Lokal getestet ist es mit Unit-Tests und gegen ein nachgebautes BlueZ, **nicht** an einer echten Box.

| Schritt | Befehl | Klärt |
|---|---|---|
| a) Adapter prüfen (ändert nichts) | `python3 inetbox_probe.py check` | Werbung/GATT-Server vorhanden |
| b) Koppeln: Bluetooth auf gekoppelten Handys aus, dann Befehl starten und **die Bluetooth-Taste an der Box drücken** | `python3 inetbox_probe.py pair --window 180 --dump --json /data/inetbox-pair.json` | R1, R3, R6; liefert die Adresse der Box |
| c) Wiedererkennung nach Neustart des Pi | `python3 inetbox_probe.py read --box <BOX-MAC> --wait 300` | R4 |
| d) Dauerverbindung neben VenusOS_BLE und Ruuvi | `python3 inetbox_probe.py read --box <BOX-MAC> --hold 86400 --interval 60 --json /data/inetbox-24h.json` | R1 |
| Rückbau | `python3 inetbox_probe.py forget --box <BOX-MAC>` | entfernt die Kopplung |

Ohne `--box` akzeptiert `pair` die erste Gegenstelle, die sich im Fenster verbindet. Bietet sie keine iNet-Box-Dienste an,
wird ihre Kopplung sofort wieder entfernt. Für die Dauer des Fensters ist das Werkzeug Standard-Agent von BlueZ (R6).
Mit `--box` lehnt es in dieser Zeit Kopplungen anderer Geräte (z. B. VictronConnect) ab; ohne `--box` nimmt es die
erste Anfrage an. Während des Fensters also kein anderes Gerät mit dem Pi koppeln. Alle Änderungen gelten nur zur Laufzeit,
ein Neustart des Pi stellt den vorherigen Zustand von Werbung und Agent her. Die Kopplung selbst bleibt gespeichert, bis
`forget` sie entfernt.

Woran man die Risiken erkennt:
- **R3 (Zeitproblem):** Die Box verbindet sich (`Connected: True`), aber `Paired` wird nicht `True`, und das Werkzeug meldet
  „Verbindung ohne Kopplung“.
- **R4 (Privacy):** Bei c) verbindet sich die Box nach dem Neustart nicht wieder.
- **R6 (Agent):** Bei b) erscheint keine Zeile „Agent: … angenommen“, obwohl die Box sich verbindet.

## Lizenzen der Vorlagen

| Projekt | Lizenz | Nutzbar für uns (GPLv3) |
|---|---|---|
| Lorilonlon/truma-home-assistant-bridge | MIT | ja, mit Hinweis |
| danielfett/inetbox.py | GPL-3.0 | ja |
| Mathieu0994/Victron-x-Truma-Integration- | MIT | ja |
| tukutt/venus-os-gui-v2-forecast-plugin | MIT | ja |
| Born2Ski/MaxxFanBridge, Born2Ski/AfterburnerVenus, daaaaan/truma-inetx-ble | keine Lizenzdatei gefunden | nur Ideen, kein Code |
| cyclemat/simple-open-camper | PolyForm Noncommercial | nur Ideen, kein Code |

Lizenzangaben laut den Lizenzdateien der Repos (Stand 2026-12-07); keine Rechtsberatung.

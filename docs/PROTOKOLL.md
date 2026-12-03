# LevelControl-BLE-Protokoll (Kenntnisstand)

Quelle: [cyclemat/HAOS-Truma-Levelcontrol-Integration](https://github.com/cyclemat/HAOS-Truma-Levelcontrol-Integration) v2.0.1. Der Autor hat es nach eigener Angabe aus der App „LevelControl 2.2.1“ rekonstruiert und gegen echte Messwerte geprüft. **In diesem Projekt nicht unabhängig an Hardware verifiziert.**

## Advertising
| Firmware | Erkennung |
|----------|-----------|
| älter | Hersteller-ID `0x5000` |
| neuer | 16-Bit-Dienst `0x0A00`; Name = `"T"` + 1 Binärbyte + Flaschentyp (z. B. „Alugas 11kg“); erste Herstellerdaten-Bytes wechseln je Paket (→ H1) |

## GATT (Dienst `22bfa601-6afe-4cc5-b3ff-3e140baedeb6`)
| UUID-Präfix | Zugriff | Bedeutung |
|-------------|---------|-----------|
| `22bfa619` | read | 5-Byte-Passwort |
| `22bfa617` | write (ohne Response) | `0x03` Init, nach ~0,4 s `0x02` Messung auslösen; danach ~3 s warten |
| `22bfa610` | read/write/notify | Messwert, RC4-verschlüsselt |

Schlüssel: `key[i] = passwort[i] XOR "TRUMA"[i]`, Verfahren: RC4.

## Klartext
| Byte | Inhalt |
|------|--------|
| 0 | Füllstand % |
| 1–2 | Gasmenge in 100 g, little-endian |
| 3 | Batterie % |
| 4 | Temperatur °C (hier als int8 interpretiert → H3) |
| 6 | Bits 7..6: Messqualität 0–3 |

Einschränkungen: nur **eine** gleichzeitige Verbindung; der Sensor advertised nur alle paar Minuten (laut Vorbild-README).

## Feldbeobachtung 2026-12-02 (Sensor des Nutzers, Firmware-Version unbekannt)

Adresstyp *public*. Messung ohne Pairing lesbar. Klartext `141600270170c000` → 20 %, 2,2 kg (passt rechnerisch zu einer 11-kg-Flasche), Batterie 39 %, 1 °C, Qualität 3. Die Werte stimmen laut Nutzer mit der Truma-App überein (2026-12-02). Der Rohwert war bei drei Sitzungen mit Trigger identisch (`d9f0f464…`). Unverändert sind auch Byte 5 (`0x70`) und Byte 7 (`0x00`) des Klartexts; ihre Bedeutung ist unbekannt (H14).

GATT-Tabelle (Value-Handles), per `lc_probe.py hci-read` ermittelt:

| Handle | UUID | Bemerkung |
|--------|------|-----------|
| 0x0003–0x0007 | 2A00, 2A01, 2A04 | Generic Access (Name, Appearance, Verbindungsparameter) |
| 0x000B | 22bfa6f1-… | unbekannt |
| 0x000E–0x001E | 2A23–2A2A, 2A50 | Device Information (System-ID, Modell, Seriennr., Firmware, Hardware, Software, Hersteller, PnP) |
| 0x0021 | 2A19 | Battery Level (Standard) |
| **0x0027** | **22bfa610-…** | **Messwert (verschlüsselt)** |
| 0x0029–0x0033 | 22bfa611 … 22bfa616 | unbekannt |
| **0x0035** | **22bfa617-…** | **Trigger** |
| **0x0037** | **22bfa619-…** | **Passwort** |
| 0x0039 | 22bfa61a-… | unbekannt |
| 0x003C | f000ffd1-0451-4000-b000-000000000000 | Basis-UUID von Texas Instruments (vermutlich TI-OAD/Firmware-Update) – *Annahme* |
| 0x0040–0x004A | 22bfa710 … 22bfa715 | unbekannt (zweiter Dienst) |

Handles können sich mit einer Firmware ändern. Der Dienst entdeckt sie deshalb neu, sobald gecachte Handles nicht passen.

### Geräteinformation (Device Information Service, 2026-12-02)

| Feld | Wert |
|------|------|
| Hersteller | TRUMA |
| Modell | TRUMA I1 |
| Hardware | 1.0 |
| Firmware | 1.1.1.0 (002) |
| Software | N.A. |
| Battery Level (0x2A19) | 39 % |

Der Standard-Batteriewert (0x2A19, unverschlüsselt) stimmt mit Byte 3 des entschlüsselten Messwerts überein (39 %). Das bestätigt unabhängig vom Vorbild sowohl die Feldzuordnung als auch die Entschlüsselung (RC4-Schlüssel aus Passwort XOR „TRUMA“).

### Verbindungsparameter
Der Sensor fordert nach dem Verbindungsaufbau ein Intervall von 15–1000 ms an (Latenz 0, Supervision-Timeout 10 s). Wird der Bereich unverändert übernommen, wählte der Controller im Test offenbar das langsame Ende: rund 2 s pro ATT-Zugriff und 34,6 s für eine komplette Sitzung mit Discovery und Geräteinfo. Seit Commit bb66097 wählt der Stack das schnelle Ende (15–30 ms) innerhalb des angebotenen Bereichs.

### Advertising im Detail (Feld 2026-12-02, Firmware 1.1.1.0)

| Paket | Inhalt | Bemerkung |
|-------|--------|-----------|
| ADV_IND (passiv sichtbar) | `02 01 06` Flags · `05 02 00 0A 00 18` unvollständige 16-Bit-UUID-Liste 0x0A00, 0x1800 | über 400 s immer identisch, keine Messdaten |
| SCAN_RSP (nur bei aktivem Scan) | Typ 0x09 Name = `"T"` + 1 Binärbyte (beobachtet 0xA9) + letzte 12 Ziffern der Seriennummer · Typ 0xFF Herstellerdaten = 2 Byte „Company-ID“ (beobachtet `00 F7`) + **8 Byte** Nutzlast | 8 Byte entsprechen der Länge des Messwerts. Mit dem GATT-Schlüssel (RC4, inkl. Varianten mit Company-ID-Bytes, MAC, verworfenem Schlüsselstrom bis 1090 Byte) **nicht** entschlüsselbar. In 60 s nur eine Variante |

Laut Vorbild steht bei konfiguriertem Flaschentyp dessen Bezeichnung statt der Seriennummer im Namen, und die ersten Bytes der Herstellerdaten wechseln je Paket. Ob die 8 Byte den Messwert tragen, ist offen (H1). Nächster Schritt: Varianten über längere Zeit sammeln und mit ausgelösten Messungen korrelieren (`adv-check --burst-every 60 --trigger-after …`).

### Herstellerdaten der Scan-Antwort: Zähler + 8 Byte (Feld 2026-12-02, 23:19–23:31)

| Zeit | Byte 0–1 | Nutzlast (8 Byte) |
|------|----------|-------------------|
| früherer Lauf | 00 F7 | ae774267b799e12a |
| 23:19:54 | 00 F8 | 5ae466b8fbdfc14e |
| 23:20:53 | 00 F9 | 71edc8a0e56118b5 |
| 23:24:55 | 00 FA | d77346813f2fe79f |
| 23:25:54 | 00 FB | 5e40be53f819affb |
| 23:30:54 | 00 FC | 8a1e7e181c50a605 |

- Byte 0–1 sind ein **16-Bit-Zähler (Big Endian)**, kein fester Hersteller-Code. Er steigt in unregelmäßigen Abständen (1–5 min; Abtastung nur alle 60 s). Das erklärt die Beobachtung im Vorbild, dass sich die „Hersteller-ID“ ändert.
- Bei jedem Zählerschritt ändern sich alle 8 Byte, und die XOR-Differenzen aufeinanderfolgender Nutzlasten sehen zufällig aus → vermutlich eine Verschlüsselung mit dem Zähler als Nonce.
- **Nicht entschlüsselbar** mit: RC4 (Passwort, GATT-Schlüssel, „TRUMA“, MAC, Seriennummer, jeweils kombiniert mit dem Zähler in 5 Formen), fortlaufendem RC4-Strom mit zählerabhängigem Offset, AES-Keystream (Schlüssel aus Passwort/GATT-Schlüssel/MAC/Seriennummer, 3 Auffüllarten; Zählerblock in mehreren Positionen). Geprüft gegen die bekannten Klartext-Bytes 0–4, 6, 7.
- *Vermutungen (unbelegt):* (a) Der Schlüssel stammt aus der Kopplung mit App bzw. iNet-X-Panel und nicht aus dem GATT-Passwort. (b) Der Zähler zählt die autonomen Messungen des Sensors (würde H4 stützen).

### Dump aller Charakteristiken (2026-12-03, 16:22) – Auswertung

| Charakteristik | Wert / Deutung | Sicherheit |
|----------------|----------------|-----------|
| 2A04 PPCP | bevorzugtes Intervall 100–200 ms, Latenz 0, Timeout 10 s | Standardfeld, belegt |
| 2A23 System-ID | aus der MAC abgeleitet | Standardfeld, belegt |
| 2A50 PnP-ID | Vendor-ID-Quelle 1 (Bluetooth SIG), **Vendor 0x000D = Texas Instruments**, Version 0x0110 | belegt; stützt die TI-Annahme (OAD-Dienst f000ffd1) |
| 22bfa613 | `0000 c809795e`: Bytes 2–5 als LE-Unixzeit = **2020-03-23 19:11:04 UTC** | *Vermutung*: Herstell-/Kalibrierzeitpunkt; kein „letzte Messung“ |
| 22bfa711 | `20bf0200` = 180000 (LE) | *Vermutung*: Konfigurationswert (z. B. 180 000 ms = 3 min); passt nicht zur beobachteten 5-min-Periode |
| 22bfa611, 715 (16 B), 614, 615 (20 B), 612, 616, 61a | zufällig aussehende Werte | als RC4- und AES-Schlüssel gegen 9 Scan-Antworten geprüft: **kein Treffer** |
| 22bfa710 | `0000 5600 0000 c200 be02 0200 0000 0300` | strukturiert, Bedeutung unbekannt |

Einen Wert, der wie „Zeitpunkt der letzten Messung“ aussieht, gibt es in den lesbaren Charakteristiken nicht. Den Zeitpunkt in der App setzt vermutlich die App selbst beim Empfang (*Vermutung*).

### Zähler der Scan-Antwort = 5-Minuten-Takt
02.12. 23:30:54 Zählerstand `FC` → 03.12. 16:22:36 `C7`: 1012 min. Bei einem 8-Bit-Zähler mit Überlauf sind das 203 Schritte, also **4,99 min je Schritt**. Am 03.12. ohne Messauslösung lagen die Schritte 3–5 min auseinander (Abtastung nur minütlich). Am 02.12. kamen zusätzliche Schritte im Minutenabstand vor, zeitlich nahe an unseren ausgelösten Messungen.
→ Der Sensor misst sehr wahrscheinlich **selbstständig etwa alle 5 Minuten** (stützt H4). Zusätzlich zählt vermutlich jede ausgelöste Messung mit.

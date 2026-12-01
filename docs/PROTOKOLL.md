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

"""Truma LevelControl – Protokollkern (reines Python, keine Abhängigkeiten).

Stand des Wissens (Quelle: cyclemat/HAOS-Truma-Levelcontrol-Integration v2.0.1,
dort laut Autor aus der App "LevelControl 2.2.1" rekonstruiert und gegen echte
Messwerte geprüft; hier NICHT selbst an Hardware verifiziert):

* GATT-Service 22bfa601-6afe-4cc5-b3ff-3e140baedeb6
* 22bfa619-…  lesen  -> 5 Byte "Passwort"
* 22bfa617-…  schreiben (ohne Response) -> 0x03 (Init), dann 0x02 (Messung)
* 22bfa610-…  lesen  -> Messwert, RC4-verschlüsselt
* RC4-Schlüssel = Passwort XOR b"TRUMA"
* Klartext: [0]=% , [1:3]=Gas in 100 g (LE), [3]=Batterie %, [4]=Temperatur °C,
  [6] Bit 7..6 = Messqualität (0..3)

Abweichend vom Vorbild wird die Temperatur als *vorzeichenbehaftetes* Byte
interpretiert (Hypothese H3, siehe docs/VERIFIKATIONSPLAN.md): ein Gasflaschen-
sensor im Winter misst plausibel Werte < 0 °C; als vorzeichenloses Byte würden
diese als 246..255 °C erscheinen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

_BASE = "-6afe-4cc5-b3ff-3e140baedeb6"
UUID_SERVICE = "22bfa601" + _BASE
UUID_MEASUREMENT = "22bfa610" + _BASE
UUID_PASSWORD = "22bfa619" + _BASE
UUID_TRIGGER = "22bfa617" + _BASE  # im Vorbild "STORE_NV" genannt

ADV_SERVICE_UUID_16 = 0x0A00
ADV_SERVICE_UUID = "00000a00-0000-1000-8000-00805f9b34fb"
LEGACY_MANUFACTURER_ID = 0x5000

TRIGGER_INIT = 0x03
TRIGGER_MEASURE = 0x02

KEY_MASK = b"TRUMA"


class ProtocolError(ValueError):
    """Rohdaten passen nicht zum erwarteten Format."""


def rc4(key: bytes, data: bytes) -> bytes:
    """Standard-RC4 (KSA + PRGA). Symmetrisch: ver- und entschlüsselt."""
    if not key:
        raise ValueError("leerer RC4-Schlüssel")
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray(len(data))
    i = j = 0
    for n, b in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[n] = b ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


def derive_key(password: bytes) -> bytes:
    if len(password) != len(KEY_MASK):
        raise ProtocolError(f"Passwort muss 5 Byte haben, erhalten: {len(password)}")
    return bytes(p ^ m for p, m in zip(password, KEY_MASK))


@dataclass(frozen=True)
class Reading:
    percent: int
    grams: int
    battery: int
    temperature_c: int
    quality: Optional[int]
    plaintext_hex: str = field(default="", compare=False)

    @property
    def kg(self) -> float:
        return self.grams / 1000.0


def _int8(b: int) -> int:
    return b - 256 if b > 127 else b


def parse_plaintext(dec: bytes) -> Reading:
    """Entschlüsselte Messung in Reading wandeln (ohne Plausibilitätsprüfung)."""
    if len(dec) < 5:
        raise ProtocolError(f"Messung zu kurz: {len(dec)} Byte")
    return Reading(
        percent=dec[0],
        grams=int.from_bytes(dec[1:3], "little") * 100,
        battery=dec[3],
        temperature_c=_int8(dec[4]),
        quality=((dec[6] >> 6) & 0b11) if len(dec) > 6 else None,
        plaintext_hex=dec.hex(),
    )


def plausibility_errors(r: Reading, max_bottle_kg: float = 33.0) -> list[str]:
    """Liefert Gründe, warum eine Messung unplausibel ist (leer = ok).

    Eine falsche Entschlüsselung (z. B. veralteter Schlüssel) erzeugt
    Zufallsbytes; die Prüfung fängt das mit hoher Wahrscheinlichkeit ab.
    Grenzwerte sind konservative Annahmen, keine Herstellerangaben.
    """
    errs = []
    if not 0 <= r.percent <= 100:
        errs.append(f"Füllstand {r.percent} % außerhalb 0..100")
    if not 0 <= r.battery <= 100:
        errs.append(f"Batterie {r.battery} % außerhalb 0..100")
    if not -40 <= r.temperature_c <= 85:
        errs.append(f"Temperatur {r.temperature_c} °C außerhalb -40..85")
    if r.kg > max_bottle_kg:
        errs.append(f"Gasmenge {r.kg:.1f} kg > {max_bottle_kg} kg")
    return errs


def decode_measurement(password: bytes, ciphertext: bytes) -> Reading:
    reading = parse_plaintext(rc4(derive_key(password), ciphertext))
    errs = plausibility_errors(reading)
    if errs:
        raise ProtocolError("unplausibel: " + "; ".join(errs))
    return reading


def friendly_name(adv_name: Optional[str]) -> Optional[str]:
    """Neuere Firmware: Name = 'T' + 1 Binärbyte + Flaschentyp (z. B. 'Alugas 11kg')."""
    if not adv_name:
        return None
    raw = adv_name
    if len(raw) >= 3 and raw[0] == "T" and not (raw[1].isascii() and raw[1].isprintable()):
        raw = raw[2:]
    clean = "".join(c for c in raw if c.isprintable() and c != "�").strip()
    return clean or None


def looks_like_levelcontrol(
    service_uuids: list[str] | tuple[str, ...] = (),
    manufacturer_ids: list[int] | tuple[int, ...] = (),
) -> bool:
    uuids = {u.lower() for u in service_uuids}
    return (
        ADV_SERVICE_UUID in uuids
        or UUID_SERVICE in uuids
        or LEGACY_MANUFACTURER_ID in manufacturer_ids
    )

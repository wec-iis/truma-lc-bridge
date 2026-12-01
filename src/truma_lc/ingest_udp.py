"""Empfang von Messungen eines entfernten Funkknotens (ESP32) per UDP.

Warum UDP statt MQTT: läuft mit der Python-Standardbibliothek auf Venus OS,
braucht keinen Broker und keine Paketinstallation beim Booten (vgl. Befund B7:
dbus-mqtt-devices wartet bei jedem Boot auf Internet und installiert ggf.
Pakete per opkg nach – im Van ohne Netz ein Ausfallrisiko).

Datagramm (UTF-8), Zeile 1 = JSON-Body, optionale Zeile 2 = HMAC-SHA256 (hex)
über die exakten Bytes von Zeile 1:

    {"v":1,"node":"gasschrank","boot":"a1b2c3d4","seq":17,
     "mac":"AA:BB:CC:DD:EE:FF","dec":"5f6e00...","rssi":-71,"name":"Alugas 11kg"}
    9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08

`dec` ist der bereits entschlüsselte Messwert; geparst wird zentral mit
protocol.parse_plaintext (eine einzige Parser-Implementierung als Referenz).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from typing import Optional

from .protocol import ProtocolError, Reading, parse_plaintext, plausibility_errors

log = logging.getLogger(__name__)

DEFAULT_PORT = 18543  # dbus-ble-sensors belegt 18542


@dataclass(frozen=True)
class RemoteReading:
    address: str
    reading: Reading
    node: str
    rssi: Optional[int]
    name: Optional[str]


class IngestError(ValueError):
    pass


class DatagramDecoder:
    def __init__(self, secret: Optional[bytes] = None) -> None:
        self.secret = secret or None
        self._last_seq: dict[tuple[str, str], int] = {}

    def decode(self, datagram: bytes) -> RemoteReading:
        body, _, sig = datagram.partition(b"\n")
        sig = sig.strip()
        if self.secret is not None:
            if not sig:
                raise IngestError("Signatur fehlt")
            expected = hmac.new(self.secret, body, hashlib.sha256).hexdigest().encode()
            if not hmac.compare_digest(expected, sig.lower()):
                raise IngestError("Signatur ungültig")
        try:
            msg = json.loads(body)
        except ValueError as exc:
            raise IngestError(f"kein JSON: {exc}") from exc
        if msg.get("v") != 1:
            raise IngestError(f"unbekannte Version {msg.get('v')!r}")
        try:
            address = str(msg["mac"]).upper()
            dec = bytes.fromhex(msg["dec"])
        except (KeyError, ValueError) as exc:
            raise IngestError(f"Pflichtfeld fehlt/ungültig: {exc}") from exc

        node = str(msg.get("node", "?"))
        boot = str(msg.get("boot", ""))
        seq = msg.get("seq")
        if isinstance(seq, int):
            key = (node, boot)
            last = self._last_seq.get(key)
            if last is not None and seq <= last:
                raise IngestError(f"Wiederholung/Replay seq={seq} <= {last}")
            self._last_seq[key] = seq

        try:
            reading = parse_plaintext(dec)
        except ProtocolError as exc:
            raise IngestError(str(exc)) from exc
        errs = plausibility_errors(reading)
        if errs:
            raise IngestError("unplausibel: " + "; ".join(errs))
        rssi = msg.get("rssi")
        return RemoteReading(
            address=address,
            reading=reading,
            node=node,
            rssi=int(rssi) if isinstance(rssi, (int, float)) else None,
            name=msg.get("name") or None,
        )


def sign(secret: bytes, body: bytes) -> bytes:
    """Hilfsfunktion (Tests, Simulator): Datagramm mit Signatur bauen."""
    return body + b"\n" + hmac.new(secret, body, hashlib.sha256).hexdigest().encode()

"""Persistenter Zustand: zwischengespeicherter Schlüssel und letzte Messung.

* Schlüssel-Cache: Das Passwort wird nur beim ersten Kontakt (oder nach einem
  Entschlüsselungsfehler) gelesen – das spart pro Verbindung einen GATT-Read.
  Annahme H2 (docs/VERIFIKATIONSPLAN.md): das Passwort ist pro Gerät konstant.
* Letzte Messung überlebt Neustarts; die Anzeige kennzeichnet sie als veraltet.
* Geschrieben wird nur bei Änderung und atomar (tmp + rename), um die
  SD-Karte zu schonen.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Optional


class StateStore:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {}
        try:
            with open(path, encoding="utf-8") as fh:
                self._data = json.load(fh)
        except (OSError, ValueError):
            self._data = {}

    def device(self, address: str) -> dict[str, Any]:
        return self._data.setdefault("devices", {}).setdefault(address.upper(), {})

    def get_password(self, address: str) -> Optional[bytes]:
        hexed = self.device(address).get("password")
        return bytes.fromhex(hexed) if hexed else None

    def set_password(self, address: str, password: Optional[bytes]) -> None:
        self.update(address, password=password.hex() if password else None)

    def update(self, address: str, **values: Any) -> None:
        with self._lock:
            dev = self.device(address)
            changed = any(dev.get(k) != v for k, v in values.items())
            if not changed:
                return
            dev.update(values)
            self._flush()

    def _flush(self) -> None:
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._data, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

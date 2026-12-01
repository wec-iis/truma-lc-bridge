"""Funk-Etikette: wann darf der lokale Transport eine GATT-Verbindung aufbauen?

Hintergrund (docs/ANALYSE.md, Befunde B2–B5): Auf dem Venus-Pi teilen sich
WLAN und Bluetooth einen 2,4-GHz-Funkchip mit gemeinsamer Antenne, und
dbus-ble-sensors scannt per Raw-HCI auf *allen* Adaptern. Jede GATT-Verbindung
kostet Funkzeit, die WLAN, Ruuvi- und Victron-Instant-Readout-Empfang fehlt.
Das Vorbild verbindet stur alle 10 Minuten mit bis zu 4 Versuchen.

Regeln hier:
1. Nur verbinden, wenn der Sensor *gerade* (<= adv_fresh_s) advertised hat –
   dann ist er nachweislich in Reichweite und verbindbar.
2. Nach Fehlschlägen exponentieller Backoff mit Jitter statt Dauerfeuer.
3. Stündliches Versuchsbudget als harte Obergrenze.
4. Systemweite Sperrdatei serialisiert GATT-Zugriffe mehrerer Prozesse.
"""

from __future__ import annotations

import contextlib
import errno
import os
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Iterator, Optional


@dataclass
class EtiquetteConfig:
    interval_s: float = 1800.0          # reguläres Messintervall
    adv_fresh_s: float = 10.0           # Advertisement darf max. so alt sein
    require_advertisement: bool = True  # False: auch "blind" verbinden
    backoff_initial_s: float = 60.0
    backoff_max_s: float = 3600.0
    max_attempts_per_hour: int = 6
    jitter: float = 0.2                 # +-20 %


@dataclass
class DeviceSchedule:
    cfg: EtiquetteConfig
    clock: Callable[[], float] = time.monotonic
    rng: random.Random = field(default_factory=random.Random)

    last_adv: Optional[float] = None
    last_success: Optional[float] = None
    next_allowed: float = 0.0
    failures: int = 0
    attempts: list[float] = field(default_factory=list)
    manual_request: bool = False

    def note_advertisement(self) -> None:
        self.last_adv = self.clock()

    def request_now(self) -> None:
        """Manuelle Messung anfordern (umgeht Intervall, nicht aber Budget)."""
        self.manual_request = True

    def _jittered(self, value: float) -> float:
        j = self.cfg.jitter
        return value * (1 + self.rng.uniform(-j, j))

    def _budget_left(self, now: float) -> bool:
        self.attempts = [t for t in self.attempts if now - t < 3600]
        return len(self.attempts) < self.cfg.max_attempts_per_hour

    def should_connect(self) -> tuple[bool, str]:
        now = self.clock()
        if not self._budget_left(now):
            return False, "Stundenbudget erschöpft"
        if not self.manual_request and now < self.next_allowed:
            return False, f"wartet noch {self.next_allowed - now:.0f}s"
        if self.cfg.require_advertisement:
            if self.last_adv is None or now - self.last_adv > self.cfg.adv_fresh_s:
                return False, "kein frisches Advertisement"
        return True, "ok"

    def note_attempt(self) -> None:
        self.attempts.append(self.clock())

    def note_success(self) -> None:
        now = self.clock()
        self.failures = 0
        self.last_success = now
        self.manual_request = False
        self.next_allowed = now + self._jittered(self.cfg.interval_s)

    def note_failure(self) -> None:
        now = self.clock()
        self.failures += 1
        delay = min(self.cfg.backoff_max_s, self.cfg.backoff_initial_s * 2 ** (self.failures - 1))
        self.next_allowed = now + self._jittered(delay)


@contextlib.contextmanager
def radio_lock(path: str = "/run/truma-lc/ble-gatt.lock", timeout_s: float = 30.0) -> Iterator[bool]:
    """Exklusive, systemweite Sperre für GATT-Verbindungen (fcntl/flock).

    Liefert True, wenn die Sperre gehalten wird, sonst False (Timeout).
    Andere Eigenbau-Dienste können dieselbe Datei nutzen, um sich abzustimmen.
    """
    import fcntl

    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    acquired = False
    try:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES) or time.monotonic() >= deadline:
                    break
                time.sleep(0.25)
        yield acquired
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

"""Funk-Worker: besitzt den exklusiven Dongle, scannt passiv, misst nach Etikette.

Läuft in einem eigenen Thread. Kommunikation nach außen nur über Callbacks
(der Venus-Dienst reicht sie per GLib.idle_add in seinen Hauptloop weiter).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from ..etiquette import DeviceSchedule
from ..protocol import (
    TRIGGER_INIT,
    TRIGGER_MEASURE,
    UUID_MEASUREMENT,
    UUID_PASSWORD,
    UUID_TRIGGER,
    ProtocolError,
    Reading,
    decode_measurement,
)
from .stack import Advertisement, Central, HciError, Transport

log = logging.getLogger(__name__)


@dataclass
class Target:
    address: str
    schedule: DeviceSchedule
    address_type: Optional[int] = None
    rssi: Optional[int] = None
    name: Optional[str] = None


@dataclass
class WorkerConfig:
    scan_interval_ms: float = 100.0
    scan_window_ms: float = 30.0
    connect_timeout_s: float = 10.0
    trigger_measurement: bool = True
    measure_wait_s: float = 3.0
    adv_log_path: Optional[str] = None  # Rohdaten-Log für Hypothese H1
    reopen_delay_s: float = 30.0
    # Nach dem Öffnen warten, bis dbus-ble-sensors seinen (vergeblichen) Zugriff
    # auf den Dongle abgeschlossen hat; danach setzt HCI_Reset alles zurück.
    settle_s: float = 5.0
    # Kein einziges Advertisement (irgendeines Geräts) so lange -> Scan neu setzen
    scan_watchdog_s: float = 120.0


class HciWorker(threading.Thread):
    def __init__(
        self,
        transport_factory: Callable[[], Transport],
        targets: list[Target],
        cfg: WorkerConfig,
        get_password: Callable[[str], Optional[bytes]],
        on_reading: Callable[[str, Reading, Optional[int], bytes], None],
        on_failure: Callable[[str, Exception], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(name="truma-lc-hci", daemon=True)
        self.factory = transport_factory
        self.targets = {t.address.upper(): t for t in targets}
        self.cfg = cfg
        self.get_password = get_password
        self.on_reading = on_reading
        self.on_failure = on_failure
        self.clock = clock
        self._stop = threading.Event()
        self._adv_log = open(cfg.adv_log_path, "a", encoding="utf-8") if cfg.adv_log_path else None

    def stop(self) -> None:
        self._stop.set()

    # -------------------------------------------------------------------
    def run(self) -> None:
        while not self._stop.is_set():
            transport = None
            try:
                transport = self.factory()
                central = Central(transport, self.clock)
                central.on_advertisement = self._on_adv
                central.drain(self.cfg.settle_s)
                central.init()
                log.info("Eigener BLE-Controller bereit (Adresse %s, ACL %d Byte)", central.address, central.acl_mtu)
                self._loop(central)
            except Exception as exc:  # noqa: BLE001
                log.error("HCI-Controller-Fehler: %s – Neustart in %.0fs", exc, self.cfg.reopen_delay_s)
                self._stop.wait(self.cfg.reopen_delay_s)
            finally:
                if transport is not None:
                    transport.close()

    def run_once(self, central: Central, max_seconds: float) -> None:
        """Für Tests: eine begrenzte Zeit lang die Hauptschleife fahren."""
        central.on_advertisement = self._on_adv
        end = self.clock() + max_seconds
        self._loop(central, until=end)

    def _loop(self, central: Central, until: Optional[float] = None) -> None:
        self._foreign_seen = central.foreign_commands
        self.scan_restarts = getattr(self, "scan_restarts", 0)
        central.start_scan(self.cfg.scan_interval_ms, self.cfg.scan_window_ms, active=False)
        while not self._stop.is_set() and (until is None or self.clock() < until):
            central.pump(0.5)
            self._guard_scan(central)
            for target in self.targets.values():
                ok, _why = target.schedule.should_connect()
                if ok and target.address_type is not None:
                    self._measure(central, target)
                    break

    def _guard_scan(self, central: Central) -> None:
        """Scan nach Fremdzugriff oder langer Funkstille neu setzen."""
        reason = None
        if central.foreign_commands > self._foreign_seen:
            self._foreign_seen = central.foreign_commands
            reason = (f"fremdes HCI-Kommando 0x{central.last_foreign_opcode:04X} auf dem Dongle "
                      "(vermutlich dbus-ble-sensors per Raw-HCI)")
        elif (central.last_advertisement_at is not None
              and self.clock() - central.last_advertisement_at > self.cfg.scan_watchdog_s):
            reason = f"seit {self.cfg.scan_watchdog_s:.0f}s kein Advertisement empfangen"
        if reason:
            log.warning("Scan wird neu gesetzt: %s", reason)
            self.scan_restarts += 1
            central.start_scan(self.cfg.scan_interval_ms, self.cfg.scan_window_ms, active=False, force=True)

    def _on_adv(self, adv: Advertisement) -> None:
        target = self.targets.get(adv.address)
        if self._adv_log is not None and (target is not None or 0x0A00 in _uuid16s(adv)):
            self._adv_log.write(json.dumps({
                "t": round(time.time(), 2), "addr": adv.address, "type": adv.address_type, "evt": adv.event_type,
                "rssi": adv.rssi, "name": adv.name, "data": adv.data.hex(),
            }) + "\n")
            self._adv_log.flush()
        if target is None:
            return
        # Nur verbindbare Advertisements (ADV_IND=0, ADV_DIRECT_IND=1) öffnen ein Fenster
        target.address_type = adv.address_type
        target.rssi = adv.rssi
        target.name = adv.name or target.name
        if adv.event_type in (0x00, 0x01):
            target.schedule.note_advertisement()

    def _measure(self, central: Central, target: Target) -> None:
        sched = target.schedule
        sched.note_attempt()
        addr = target.address
        handle = None
        t0 = self.clock()
        try:
            central.stop_scan(force=True)
            handle = central.connect(addr, target.address_type, self.cfg.connect_timeout_s)
            chars = central.discover_characteristics(handle)
            try:
                h_pw, h_meas = chars[UUID_PASSWORD], chars[UUID_MEASUREMENT]
            except KeyError as exc:
                raise HciError(f"Charakteristik {exc} fehlt – abweichende Firmware?") from None
            cached = self.get_password(addr)
            password = cached if cached is not None else central.read(handle, h_pw)
            if self.cfg.trigger_measurement and UUID_TRIGGER in chars:
                central.write_without_response(handle, chars[UUID_TRIGGER], bytes([TRIGGER_INIT]))
                central.wait(0.4)
                central.write_without_response(handle, chars[UUID_TRIGGER], bytes([TRIGGER_MEASURE]))
                central.wait(self.cfg.measure_wait_s)
            raw = central.read(handle, h_meas)
            try:
                reading = decode_measurement(password, raw)
            except ProtocolError:
                if cached is None:
                    raise
                log.warning("%s: Cache-Schlüssel unplausibel, Passwort wird neu gelesen", addr)
                password = central.read(handle, h_pw)
                reading = decode_measurement(password, raw)
            sched.note_success()
            log.info("%s: Messung in %.1fs (RSSI %s)", addr, self.clock() - t0, target.rssi)
            self.on_reading(addr, reading, target.rssi, password)
        except Exception as exc:  # noqa: BLE001
            sched.note_failure()
            self.on_failure(addr, exc)
        finally:
            if handle is not None:
                try:
                    central.disconnect(handle)
                except Exception:  # noqa: BLE001
                    pass
            try:
                central.start_scan(self.cfg.scan_interval_ms, self.cfg.scan_window_ms, active=False)
            except HciError as exc:
                log.warning("Scan-Neustart fehlgeschlagen: %s", exc)


def _uuid16s(adv: Advertisement) -> set[int]:
    out = set()
    for u in adv.uuids:
        if u.endswith("-0000-1000-8000-00805f9b34fb") and u.startswith("0000"):
            out.add(int(u[4:8], 16))
    return out

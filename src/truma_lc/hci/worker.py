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
from .stack import (OP_LE_SET_SCAN_PARAMS, Advertisement, AttError, Central, Disconnected, HciError,
                    Transport)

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
    conn_interval_max_ms: float = 30.0      # Obergrenze beim Annehmen der Sensor-Wunschparameter
    conn_param_policy: str = "keep"         # keep | fast | accept
    connect_interval_ms: tuple = (100.0, 200.0)  # Intervall beim Aufbau (PPCP des Sensors)
    trigger_mode: str = "auto"              # always | never | auto (Energie sparen)
    trigger_min_interval_s: float = 21600.0  # auto: höchstens alle 6 h auslösen
    measure_wait_s: float = 3.0
    adv_log_path: Optional[str] = None  # Rohdaten-Log für Hypothese H1
    reopen_delay_s: float = 30.0
    # Nach dem Öffnen warten, bis dbus-ble-sensors seinen (vergeblichen) Zugriff
    # auf den Dongle abgeschlossen hat; danach setzt HCI_Reset alles zurück.
    settle_s: float = 6.0       # so lange Ruhe (kein Fremdkommando) abwarten …
    settle_max_s: float = 40.0  # … höchstens aber so lange
    # Kein einziges Advertisement (irgendeines Geräts) so lange -> Scan neu setzen
    scan_watchdog_s: float = 120.0
    # Verbindungen in die Lücke hinter dem 10-s-Takt von dbus-ble-sensors legen
    phase_lock: bool = True
    phase_window_s: float = 7.0   # so viel freie Zeit bis zum nächsten Fremdkommando verlangen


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
        get_handles: Optional[Callable[[str], Optional[dict]]] = None,
        set_handles: Optional[Callable[[str, Optional[dict]], None]] = None,
    ) -> None:
        super().__init__(name="truma-lc-hci", daemon=True)
        self.factory = transport_factory
        self.targets = {t.address.upper(): t for t in targets}
        self.cfg = cfg
        self.get_password = get_password
        self.on_reading = on_reading
        self.on_failure = on_failure
        self.clock = clock
        # Handle-Cache: GATT-Discovery (beim LevelControl > 30 Runden) nur einmal je Sensor
        self._handles_mem: dict[str, dict] = {}
        self.get_handles = get_handles or self._handles_mem.get
        self.set_handles = set_handles or (lambda a, h: self._handles_mem.__setitem__(a, h) if h
                                           else self._handles_mem.pop(a, None))
        self.last_timings: dict[str, float] = {}
        self._last_values: dict[str, tuple[int, int]] = {}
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
                central.fast_interval_max = max(6, int(self.cfg.conn_interval_max_ms / 1.25))
                central.param_policy = self.cfg.conn_param_policy
                central.conn_interval_range = tuple(max(6, int(v / 1.25)) for v in self.cfg.connect_interval_ms)
                waited = central.drain_until_quiet(self.cfg.settle_s, self.cfg.settle_max_s)
                if central.foreign_commands:
                    log.info("Einschwingen %.0fs: %d fremde HCI-Kommandos (dbus-ble-sensors) abgewartet",
                             waited, central.foreign_commands)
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
        self._check_scan_at: Optional[float] = None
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
        """Scan nach Fremdzugriff oder langer Funkstille neu setzen.

        - fremdes 'Set Scan Parameters' (0x200B): sofort neu setzen (Fenster/Intervall verstellt)
        - fremdes 'Set Scan Enable' (0x200C): Der 10-s-Takt von dbus-ble-sensors schaltet nur EIN
          und ist bei laufendem Scan harmlos. Neu setzen nur, wenn danach 3 s lang nichts mehr
          empfangen wird (dann war es ein 'Scan aus')."""
        now = self.clock()
        reason = None
        if central.foreign_commands > self._foreign_seen:
            self._foreign_seen = central.foreign_commands
            if central.last_foreign_opcode == OP_LE_SET_SCAN_PARAMS:
                reason = "fremde Scan-Parameter (dbus-ble-sensors per Raw-HCI)"
            else:
                self._check_scan_at = now + 3.0
        if reason is None and self._check_scan_at is not None and now >= self._check_scan_at:
            self._check_scan_at = None
            if (central.last_advertisement_at is None or central.last_foreign_at is None
                    or central.last_advertisement_at < central.last_foreign_at):
                reason = "nach fremdem Scan-Kommando nichts mehr empfangen"
        if (reason is None and central.last_advertisement_at is not None
                and now - central.last_advertisement_at > self.cfg.scan_watchdog_s):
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
            self._align_to_foreign_gap(central)
            central.stop_scan(force=True)
            timings: dict[str, float] = {}
            t = self.clock()
            handle = central.connect(addr, target.address_type, self.cfg.connect_timeout_s)
            timings["verbinden"] = self.clock() - t
            trigger = sched.wants_trigger(self.cfg.trigger_mode, self.cfg.trigger_min_interval_s)
            reading, password = self._session(central, handle, addr, timings, trigger)
            if trigger:
                sched.note_trigger()
            self.last_timings = timings
            self.last_triggered = trigger
            key = (reading.percent, reading.grams)
            changed = self._last_values.get(addr) != key if addr in self._last_values else None
            self._last_values[addr] = key
            sched.note_success(changed)
            log.info("%s: Messung in %.1fs (RSSI %s, Trigger %s, %s); nächste in ~%.0f min", addr,
                     self.clock() - t0, target.rssi, "ja" if trigger else "nein",
                     ", ".join(f"{k} {v:.1f}s" for k, v in timings.items()),
                     (sched.current_interval or 0) / 60)
            self.on_reading(addr, reading, target.rssi, password)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, Disconnected) and exc.reason == 0x3E:
                sched.note_soft_failure()   # Aufbau gescheitert: Sensor war noch nicht in einer Sitzung
            else:
                sched.note_failure()
            start = t0
            log.warning("%s: Ablauf vor dem Fehler:\n%s", addr, "\n".join(
                f"  {ts - start:+6.2f}s  {txt}" for ts, txt in central.timeline if ts >= start - 12))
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


    def _align_to_foreign_gap(self, central: Central) -> None:
        """Verbindungsaufbau direkt hinter ein periodisches Fremdkommando legen.

        Fremdes 'Scan an' während Verbindungsaufbau/-sitzung führte im Feld zu Abbrüchen
        (0x3E, 0x08). Ist eine Periode erkennbar und reicht die Restzeit nicht, warten wir
        auf das nächste Fremdkommando und verbinden sofort danach."""
        if not self.cfg.phase_lock:
            return
        period = central.foreign_period()
        if period is None or central.last_foreign_at is None:
            return
        remaining = period - (self.clock() - central.last_foreign_at)
        if remaining >= self.cfg.phase_window_s:
            return
        if central.wait_for_foreign(remaining + 1.5):
            self.phase_waits = getattr(self, "phase_waits", 0) + 1
            log.debug("Verbindung hinter Fremdkommando gelegt (Periode %.1fs)", period)

    def _session(self, central: Central, handle: int, addr: str, timings: dict,
                 trigger: bool) -> tuple[Reading, bytes]:
        """Messung auf bestehender Verbindung; nutzt gecachte Handles, entdeckt bei Bedarf neu."""
        chars = self.get_handles(addr)
        from_cache = bool(chars) and UUID_PASSWORD in chars and UUID_MEASUREMENT in chars
        if not from_cache:
            t = self.clock()
            central.exchange_mtu(handle)  # nur hier nötig: Discovery profitiert von großen Paketen
            found = central.discover_characteristics(handle)
            timings["discovery"] = self.clock() - t
            chars = {u: h for u, h in found.items() if u in (UUID_PASSWORD, UUID_MEASUREMENT, UUID_TRIGGER)}
            if UUID_PASSWORD not in chars or UUID_MEASUREMENT not in chars:
                raise HciError("LevelControl-Charakteristiken fehlen – abweichende Firmware?")
            self.set_handles(addr, chars)
        try:
            return self._read_values(central, handle, addr, chars, timings, trigger)
        except (AttError, ProtocolError) as exc:
            if not from_cache:
                raise
            # Gecachte Handles evtl. veraltet (Firmware-Update) -> einmal neu entdecken
            log.warning("%s: gecachte Handles unbrauchbar (%s), neue Discovery", addr, exc)
            self.set_handles(addr, None)
            return self._session(central, handle, addr, timings, trigger)

    def _read_values(self, central: Central, handle: int, addr: str, chars: dict,
                     timings: dict, trigger: bool) -> tuple[Reading, bytes]:
        h_pw, h_meas = chars[UUID_PASSWORD], chars[UUID_MEASUREMENT]
        cached = self.get_password(addr)
        t = self.clock()
        password = cached if cached is not None else central.read(handle, h_pw)
        if trigger and UUID_TRIGGER in chars:
            central.write_without_response(handle, chars[UUID_TRIGGER], bytes([TRIGGER_INIT]))
            central.wait(0.4)
            central.write_without_response(handle, chars[UUID_TRIGGER], bytes([TRIGGER_MEASURE]))
            central.wait(self.cfg.measure_wait_s)
        raw = central.read(handle, h_meas)
        timings["lesen"] = self.clock() - t
        try:
            return decode_measurement(password, raw), password
        except ProtocolError:
            if cached is None:
                raise
            log.warning("%s: Cache-Schlüssel unplausibel, Passwort wird neu gelesen", addr)
            password = central.read(handle, h_pw)
            return decode_measurement(password, raw), password


def _uuid16s(adv: Advertisement) -> set[int]:
    out = set()
    for u in adv.uuids:
        if u.endswith("-0000-1000-8000-00805f9b34fb") and u.startswith("0000"):
            out.add(int(u[4:8], 16))
    return out

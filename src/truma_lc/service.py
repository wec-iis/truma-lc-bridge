"""Hauptdienst für Venus OS: direkte BLE-Verbindung zur LevelControl -> Tankdienste.

Transporte:
* ``hci``   – eigener USB-Dongle exklusiv im HCI User Channel (empfohlen,
              ADR-001). Ein Worker-Thread besitzt den Controller.
* ``bluez`` – gemeinsamer Adapter über bluetoothd (Fallback, ADR-003).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from .config import AppConfig, BottleConfig
from .etiquette import DeviceSchedule, radio_lock
from .protocol import Reading, parse_plaintext
from .state import StateStore
from .venus_tank import TankPublisher

log = logging.getLogger(__name__)


class Bottle:
    def __init__(self, cfg: BottleConfig, schedule: DeviceSchedule, publisher: TankPublisher) -> None:
        self.cfg = cfg
        self.schedule = schedule
        self.publisher = publisher


class Service:
    def __init__(self, app: AppConfig, transport_factory=None) -> None:
        self.app = app
        self.state = StateStore(app.state_path)
        self.bottles: dict[str, Bottle] = {}
        self._transport_factory = transport_factory
        self._busy = threading.Event()
        self.worker = None
        self.GLib = None

    # ---------------------------------------------------------------- setup
    def start(self, run_loop: bool = True) -> None:
        import dbus
        from dbus.mainloop.glib import DBusGMainLoop, threads_init
        from gi.repository import GLib

        self.GLib = GLib
        threads_init()
        DBusGMainLoop(set_as_default=True)

        for b in self.app.bottles:
            sched = DeviceSchedule(self.app.etiquette)
            pub = TankPublisher(
                b.id, b.device_instance, b.name, b.bottle_kg, self.app.lpg_density_kg_l,
                self.app.stale_after_s, self.app.vedbus_path, on_measure_now=sched.request_now,
                temperature_service=self.app.temperature_service,
                due_at=lambda sched=sched: sched.due_at,
                stale_grace_s=self.app.stale_grace_s,
                stale_fallback_s=self._max_interval_s() + self.app.stale_grace_s,
            )
            bottle = Bottle(b, sched, pub)
            self.bottles[b.address] = bottle
            self._restore(bottle)

        if self.app.radio.transport == "hci":
            self._start_hci()
        else:
            self._watch_bluez(dbus.SystemBus())
            GLib.timeout_add_seconds(2, self._bluez_tick)
        GLib.timeout_add_seconds(30, self._refresh)
        log.info("truma-lc-bridge läuft: %d Flasche(n), Transport %s",
                 len(self.bottles), self.app.radio.transport)
        if run_loop:
            GLib.MainLoop().run()

    def _max_interval_s(self) -> float:
        """Längster planmäßiger Messabstand inkl. Jitter (Rückfall ohne bekannte Fälligkeit)."""
        e = self.app.etiquette
        base = e.interval_max_s if e.adaptive else e.interval_s
        return base * (1.0 + e.jitter)

    def _restore(self, bottle: Bottle) -> None:
        dev = self.state.device(bottle.cfg.address)
        if dev.get("last_plain") and dev.get("last_wall"):
            try:
                reading = parse_plaintext(bytes.fromhex(dev["last_plain"]))
                age = max(0.0, time.time() - float(dev["last_wall"]))
                bottle.publisher.publish(reading, "gespeichert", age_s=age)
            except Exception as exc:  # noqa: BLE001
                log.warning("Gespeicherter Wert für %s unbrauchbar: %s", bottle.cfg.address, exc)

    # ------------------------------------------------------------ HCI (Primär)
    def _start_hci(self) -> None:
        from .hci.worker import HciWorker, Target, WorkerConfig

        rc = self.app.radio
        factory = self._transport_factory or self._open_user_channel
        cfg = WorkerConfig(
            scan_interval_ms=rc.scan_interval_ms, scan_window_ms=rc.scan_window_ms,
            connect_timeout_s=rc.connect_timeout_s, trigger_mode=rc.trigger_mode,
            trigger_min_interval_s=rc.trigger_min_interval_s, conn_interval_max_ms=rc.conn_interval_max_ms,
            conn_param_policy=rc.conn_param_policy, connect_interval_ms=rc.connect_interval_ms,
            measure_wait_s=rc.measure_wait_s, adv_log_path=rc.adv_log_path,
            settle_s=rc.settle_s, settle_max_s=rc.settle_max_s, phase_lock=rc.phase_lock, scan_watchdog_s=rc.scan_watchdog_s,
        )
        targets = [Target(addr, b.schedule) for addr, b in self.bottles.items()]
        self.worker = HciWorker(
            factory, targets, cfg,
            get_password=self.state.get_password,
            on_reading=lambda a, r, rssi, pw: self.GLib.idle_add(self._hci_reading, a, r, rssi, pw),
            on_failure=lambda a, e: self.GLib.idle_add(self._failure, a, e),
            get_handles=lambda a: self.state.device(a).get("handles"),
            set_handles=lambda a, h: self.state.update(a, handles=h),
        )
        self.worker.start()

    def _open_user_channel(self):
        from .hci.linux import UserChannel, resolve_adapter

        rc = self.app.radio
        adapter = resolve_adapter(rc.adapter_address, rc.adapter_index, rc.allow_non_usb)
        log.info("Übernehme %s (%s, %s) exklusiv per HCI User Channel", adapter.name, adapter.address, adapter.bus)
        return UserChannel.open(adapter.index)

    def _hci_reading(self, addr: str, reading: Reading, rssi: Optional[int], password: bytes) -> bool:
        self.state.set_password(addr, password)
        bottle = self.bottles.get(addr)
        if bottle:
            self._accept(bottle, reading, "hci", rssi)
        return False

    def _failure(self, addr: str, exc: Exception) -> bool:
        b = self.bottles.get(addr)
        wait = (b.schedule.next_allowed - time.monotonic()) if b else 0
        log.warning("%s: Messung fehlgeschlagen (%s); nächster Versuch frühestens in %.0fs", addr, exc, wait)
        return False

    # ------------------------------------------------------ BlueZ (Fallback)
    def _watch_bluez(self, bus) -> None:
        from .bluez_gatt import ADAPTER_IFACE, BLUEZ, DEVICE_IFACE, OM_IFACE, PROPS_IFACE, find_adapter_path

        def on_props(interface, changed, _invalidated, path=None):
            if interface != DEVICE_IFACE or not path or "/dev_" not in path:
                return
            bottle = self.bottles.get(path.rsplit("/dev_", 1)[1].replace("_", ":").upper())
            if bottle and ("RSSI" in changed or "ManufacturerData" in changed or "ServiceData" in changed):
                bottle.schedule.note_advertisement()

        bus.add_signal_receiver(on_props, dbus_interface=PROPS_IFACE,
                                signal_name="PropertiesChanged", path_keyword="path")
        try:
            import dbus

            objs = dbus.Interface(bus.get_object(BLUEZ, "/"), OM_IFACE).GetManagedObjects()
            apath = find_adapter_path(objs, self.app.radio.adapter_address)
            adapter = dbus.Interface(bus.get_object(BLUEZ, apath), ADAPTER_IFACE)
            adapter.SetDiscoveryFilter({"Transport": "le", "DuplicateData": dbus.Boolean(True)})
            adapter.StartDiscovery()
            self._adapter = adapter  # Referenz halten: Discovery endet mit dem Client
        except Exception as exc:  # noqa: BLE001
            log.warning("BlueZ-Discovery nicht startbar (nicht fatal): %s", exc)

    def _bluez_tick(self) -> bool:
        if self._busy.is_set():
            return True
        for bottle in self.bottles.values():
            ok, _why = bottle.schedule.should_connect()
            if ok:
                bottle.schedule.note_attempt()
                self._busy.set()
                threading.Thread(target=self._bluez_worker, args=(bottle,), daemon=True).start()
                break
        return True

    def _bluez_worker(self, bottle: Bottle) -> None:
        from .bluez_gatt import BluezGattReader

        rc = self.app.radio
        trigger = bottle.schedule.wants_trigger(rc.trigger_mode, rc.trigger_min_interval_s)
        reader = BluezGattReader(rc.adapter_address, trigger, rc.measure_wait_s)
        addr = bottle.cfg.address
        try:
            with radio_lock() as held:
                if not held:
                    raise TimeoutError("Funk-Sperre belegt")
                reading, password = reader.read(addr, self.state.get_password(addr))
            if trigger:
                bottle.schedule.note_trigger()
            self.GLib.idle_add(self._bluez_done, bottle, reading, password, None)
        except Exception as exc:  # noqa: BLE001
            self.GLib.idle_add(self._bluez_done, bottle, None, None, exc)

    def _bluez_done(self, bottle: Bottle, reading, password, exc) -> bool:
        self._busy.clear()
        if reading is not None:
            prev = self.state.device(bottle.cfg.address).get("last_plain")
            changed = None if prev is None else prev[:6] != reading.plaintext_hex[:6]  # % + Gramm
            bottle.schedule.note_success(changed)
            self.state.set_password(bottle.cfg.address, password)
            self._accept(bottle, reading, "bluez")
        else:
            bottle.schedule.note_failure()
            self._failure(bottle.cfg.address, exc)
        return False

    # --------------------------------------------------------------- common
    def _accept(self, bottle: Bottle, reading: Reading, source: str, rssi: Optional[int] = None) -> None:
        log.info("%s [%s]: %d %% / %.2f kg / %d °C / Batt %d %%", bottle.cfg.name, source,
                 reading.percent, reading.kg, reading.temperature_c, reading.battery)
        bottle.publisher.publish(reading, source, rssi)
        self.state.update(bottle.cfg.address, last_plain=reading.plaintext_hex,
                          last_wall=int(time.time()), source=source)

    def _refresh(self) -> bool:
        for b in self.bottles.values():
            b.publisher.refresh_status()
        return True

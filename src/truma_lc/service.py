"""Hauptdienst für Venus OS: Quellen (UDP-Knoten, lokales BlueZ) -> Tankdienste."""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Optional

from .bluez_gatt import DEVICE_IFACE, PROPS_IFACE, BluezGattReader
from .config import AppConfig, BottleConfig
from .etiquette import DeviceSchedule, radio_lock
from .ingest_udp import DatagramDecoder, IngestError
from .protocol import Reading, parse_plaintext
from .state import StateStore
from .venus_tank import TankPublisher

log = logging.getLogger(__name__)


class Bottle:
    def __init__(self, cfg: BottleConfig, app: AppConfig, publisher: TankPublisher) -> None:
        self.cfg = cfg
        self.publisher = publisher
        self.schedule = DeviceSchedule(app.etiquette)
        self.last_remote: Optional[float] = None

    def wants_local(self, remote_grace_s: float) -> bool:
        if self.cfg.transport == "remote":
            return False
        if self.cfg.transport == "local":
            return True
        # auto: lokal nur, solange kein Funkknoten liefert
        return self.last_remote is None or time.monotonic() - self.last_remote > remote_grace_s


class Service:
    def __init__(self, app: AppConfig) -> None:
        self.app = app
        self.state = StateStore(app.state_path)
        self.bottles: dict[str, Bottle] = {}
        self.decoder = DatagramDecoder(app.udp_secret)
        self.reader = BluezGattReader(app.adapter_address, app.trigger_measurement)
        self._busy = threading.Event()
        self.GLib = None

    # ---------------------------------------------------------------- setup
    def start(self) -> None:
        import dbus
        from dbus.mainloop.glib import DBusGMainLoop, threads_init
        from gi.repository import GLib

        self.GLib = GLib
        threads_init()
        DBusGMainLoop(set_as_default=True)

        for b in self.app.bottles:
            pub = TankPublisher(
                b.id, b.device_instance, b.name, b.bottle_kg,
                self.app.lpg_density_kg_l, self.app.stale_after_s, self.app.vedbus_path,
            )
            bottle = Bottle(b, self.app, pub)
            self.bottles[b.address] = bottle
            self._restore(bottle)

        self._open_udp()
        if self.app.local_enabled and any(b.cfg.transport != "remote" for b in self.bottles.values()):
            self._watch_bluez(dbus.SystemBus())
            GLib.timeout_add_seconds(2, self._tick)
        GLib.timeout_add_seconds(30, self._refresh)
        log.info("truma-lc-bridge läuft: %d Flasche(n), UDP %s:%d, lokal=%s",
                 len(self.bottles), self.app.udp_bind, self.app.udp_port, self.app.local_enabled)
        GLib.MainLoop().run()

    def _restore(self, bottle: Bottle) -> None:
        dev = self.state.device(bottle.cfg.address)
        if dev.get("last_plain") and dev.get("last_wall"):
            try:
                reading = parse_plaintext(bytes.fromhex(dev["last_plain"]))
                age = max(0.0, time.time() - float(dev["last_wall"]))
                bottle.publisher.publish(reading, f"{dev.get('source', '?')} (gespeichert)", age_s=age)
            except Exception as exc:  # noqa: BLE001
                log.warning("Gespeicherter Wert für %s unbrauchbar: %s", bottle.cfg.address, exc)

    # --------------------------------------------------------------- remote
    def _open_udp(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.app.udp_bind, self.app.udp_port))
        sock.setblocking(False)
        self._sock = sock
        self.GLib.io_add_watch(sock.fileno(), self.GLib.IO_IN, self._on_udp)

    def _on_udp(self, *_args) -> bool:
        try:
            data, src = self._sock.recvfrom(1024)
        except BlockingIOError:
            return True
        try:
            rr = self.decoder.decode(data)
        except IngestError as exc:
            log.warning("UDP von %s verworfen: %s", src[0], exc)
            return True
        bottle = self.bottles.get(rr.address)
        if bottle is None:
            log.debug("UDP-Messung für unkonfigurierte Adresse %s", rr.address)
            return True
        bottle.last_remote = time.monotonic()
        self._accept(bottle, rr.reading, f"remote:{rr.node}", rr.rssi)
        return True

    # ---------------------------------------------------------------- local
    def _watch_bluez(self, bus) -> None:
        def on_props(interface, changed, _invalidated, path=None):
            if interface != DEVICE_IFACE or not path or "/dev_" not in path:
                return
            addr = path.rsplit("/dev_", 1)[1].replace("_", ":").upper()
            bottle = self.bottles.get(addr)
            if bottle and ("RSSI" in changed or "ManufacturerData" in changed or "ServiceData" in changed):
                bottle.schedule.note_advertisement()

        bus.add_signal_receiver(on_props, dbus_interface=PROPS_IFACE,
                                signal_name="PropertiesChanged", path_keyword="path")
        # An bestehender BlueZ-Discovery teilnehmen (BlueZ bündelt Discovery-Clients).
        try:
            import dbus

            from .bluez_gatt import ADAPTER_IFACE, BLUEZ, OM_IFACE, find_adapter_path

            objs = dbus.Interface(bus.get_object(BLUEZ, "/"), OM_IFACE).GetManagedObjects()
            apath = find_adapter_path(objs, self.app.adapter_address)
            adapter = dbus.Interface(bus.get_object(BLUEZ, apath), ADAPTER_IFACE)
            adapter.SetDiscoveryFilter({"Transport": "le", "DuplicateData": dbus.Boolean(True)})
            adapter.StartDiscovery()
            self._adapter = adapter  # Referenz halten: Discovery endet mit dem Client
        except Exception as exc:  # noqa: BLE001
            log.warning("BlueZ-Discovery nicht startbar (nicht fatal): %s", exc)

    def _tick(self) -> bool:
        if self._busy.is_set():
            return True
        for bottle in self.bottles.values():
            if not bottle.wants_local(self.app.remote_grace_s):
                continue
            ok, why = bottle.schedule.should_connect()
            if not ok:
                log.debug("%s: kein Verbindungsaufbau (%s)", bottle.cfg.address, why)
                continue
            bottle.schedule.note_attempt()
            self._busy.set()
            threading.Thread(target=self._local_worker, args=(bottle,), daemon=True).start()
            break  # immer nur eine GATT-Verbindung gleichzeitig
        return True

    def _local_worker(self, bottle: Bottle) -> None:
        addr = bottle.cfg.address
        try:
            with radio_lock() as held:
                if not held:
                    raise TimeoutError("Funk-Sperre belegt")
                reading, password = self.reader.read(addr, self.state.get_password(addr))
            self.state.set_password(addr, password)
            self.GLib.idle_add(self._local_done, bottle, reading, None)
        except Exception as exc:  # noqa: BLE001
            self.GLib.idle_add(self._local_done, bottle, None, exc)

    def _local_done(self, bottle: Bottle, reading: Optional[Reading], exc: Optional[Exception]) -> bool:
        self._busy.clear()
        if reading is not None:
            bottle.schedule.note_success()
            self._accept(bottle, reading, "local")
        else:
            bottle.schedule.note_failure()
            log.warning("%s: lokale Messung fehlgeschlagen (%s); nächster Versuch frühestens in %.0fs",
                        bottle.cfg.address, exc, bottle.schedule.next_allowed - time.monotonic())
        return False

    # --------------------------------------------------------------- common
    def _accept(self, bottle: Bottle, reading: Reading, source: str, rssi: Optional[int] = None) -> None:
        log.info("%s [%s]: %d %% / %.2f kg / %d °C / Batt %d %%", bottle.cfg.name, source,
                 reading.percent, reading.kg, reading.temperature_c, reading.battery)
        bottle.publisher.publish(reading, source, rssi)
        self.state.update(bottle.cfg.address, last_plain=reading.plaintext_hex,
                          last_wall=int(time.time()), source=source.split(":")[0])

    def _refresh(self) -> bool:
        for b in self.bottles.values():
            b.publisher.refresh_status()
        return True

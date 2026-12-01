"""Lokaler Transport: GATT über die BlueZ-D-Bus-API (ohne bleak, ohne pip).

Venus OS bringt dbus-python, PyGObject und bluetoothd mit (vgl. VenusOS_BLE,
das ebenfalls ohne bleak auskommt). Die blockierenden GATT-Aufrufe laufen in
einem Worker-Thread auf einer *privaten* System-Bus-Verbindung, damit der
GLib-Hauptloop (und damit der Venus-D-Bus-Dienst) nie blockiert.

Wichtig: Dieser Transport ist der *Fallback* (transport = bluez). Empfohlen ist
der exklusive Dongle über den HCI User Channel (docs/ARCHITEKTUR.md, ADR-001).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

from .protocol import (
    TRIGGER_INIT,
    TRIGGER_MEASURE,
    UUID_MEASUREMENT,
    UUID_PASSWORD,
    UUID_TRIGGER,
    ProtocolError,
    Reading,
    decode_measurement,
)

log = logging.getLogger(__name__)

BLUEZ = "org.bluez"
ADAPTER_IFACE = "org.bluez.Adapter1"
DEVICE_IFACE = "org.bluez.Device1"
CHAR_IFACE = "org.bluez.GattCharacteristic1"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
OM_IFACE = "org.freedesktop.DBus.ObjectManager"


def device_path(adapter_path: str, address: str) -> str:
    return f"{adapter_path}/dev_{address.upper().replace(':', '_')}"


def find_adapter_path(objects: dict, adapter_address: Optional[str]) -> Optional[str]:
    """hciX-Nummern sind nicht stabil; Auswahl daher bevorzugt über die MAC."""
    candidates = []
    for path, ifaces in objects.items():
        props = ifaces.get(ADAPTER_IFACE)
        if props is None:
            continue
        if adapter_address and str(props.get("Address", "")).upper() == adapter_address.upper():
            return str(path)
        candidates.append(str(path))
    if adapter_address:
        return None
    return sorted(candidates)[0] if candidates else None


class BluezGattReader:
    """Eine Messung = Verbinden, (Passwort), Trigger, Lesen, Trennen."""

    def __init__(
        self,
        adapter_address: Optional[str] = None,
        trigger_measurement: bool = True,
        measure_wait_s: float = 3.0,
        connect_timeout_s: float = 20.0,
        bus_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.adapter_address = adapter_address
        self.trigger_measurement = trigger_measurement
        self.measure_wait_s = measure_wait_s
        self.connect_timeout_s = connect_timeout_s
        self._bus_factory = bus_factory

    def _bus(self):
        if self._bus_factory:
            return self._bus_factory()
        import dbus

        return dbus.SystemBus(private=True)

    def read(self, address: str, cached_password: Optional[bytes]) -> tuple[Reading, bytes]:
        """Blockierend. Liefert (Messung, verwendetes Passwort)."""
        import dbus

        bus = self._bus()
        try:
            om = dbus.Interface(bus.get_object(BLUEZ, "/"), OM_IFACE)
            objects = om.GetManagedObjects()
            adapter = find_adapter_path(objects, self.adapter_address)
            if adapter is None:
                raise RuntimeError(f"Bluetooth-Adapter {self.adapter_address or ''} nicht gefunden")
            dpath = device_path(adapter, address)
            if dpath not in objects:
                raise RuntimeError(f"{address} ist BlueZ (noch) unbekannt – kein Advertisement empfangen")

            dev_obj = bus.get_object(BLUEZ, dpath)
            dev = dbus.Interface(dev_obj, DEVICE_IFACE)
            props = dbus.Interface(dev_obj, PROPS_IFACE)
            t0 = time.monotonic()
            dev.Connect(timeout=self.connect_timeout_s)
            try:
                self._wait_services(props)
                chars = self._characteristics(om, dpath)
                password = cached_password
                if password is None:
                    password = bytes(self._char(bus, chars, UUID_PASSWORD).ReadValue({}, timeout=10))
                if self.trigger_measurement:
                    trig = self._char(bus, chars, UUID_TRIGGER)
                    for value in (TRIGGER_INIT, TRIGGER_MEASURE):
                        try:
                            trig.WriteValue([dbus.Byte(value)], {"type": "command"}, timeout=10)
                        except dbus.DBusException as exc:
                            log.debug("Trigger %#x fehlgeschlagen: %s", value, exc)
                        time.sleep(0.4)
                    time.sleep(self.measure_wait_s)
                raw = bytes(self._char(bus, chars, UUID_MEASUREMENT).ReadValue({}, timeout=10))
                try:
                    reading = decode_measurement(password, raw)
                except ProtocolError:
                    if cached_password is None:
                        raise
                    # Cache evtl. veraltet (Sensor getauscht/neu gekoppelt) -> einmal frisch lesen
                    log.warning("%s: Entschlüsselung mit Cache-Schlüssel unplausibel, lese Passwort neu", address)
                    password = bytes(self._char(bus, chars, UUID_PASSWORD).ReadValue({}, timeout=10))
                    reading = decode_measurement(password, raw)
                log.info("%s: Messung in %.1fs gelesen", address, time.monotonic() - t0)
                return reading, password
            finally:
                try:
                    dev.Disconnect(timeout=5)
                except Exception as exc:  # noqa: BLE001
                    log.debug("Disconnect: %s", exc)
        finally:
            try:
                bus.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _wait_services(props, timeout_s: float = 15.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if bool(props.Get(DEVICE_IFACE, "ServicesResolved")):
                return
            time.sleep(0.2)
        raise TimeoutError("GATT-Dienste nicht rechtzeitig aufgelöst")

    @staticmethod
    def _characteristics(om, dpath: str) -> dict[str, str]:
        found = {}
        for path, ifaces in om.GetManagedObjects().items():
            c = ifaces.get(CHAR_IFACE)
            if c is not None and str(path).startswith(dpath + "/"):
                found[str(c["UUID"]).lower()] = str(path)
        return found

    @staticmethod
    def _char(bus, chars: dict[str, str], uuid: str):
        import dbus

        path = chars.get(uuid)
        if path is None:
            raise RuntimeError(f"Charakteristik {uuid} nicht gefunden (Firmware abweichend?)")
        return dbus.Interface(bus.get_object(BLUEZ, path), CHAR_IFACE)

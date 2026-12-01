#!/usr/bin/env python3
"""Diagnosewerkzeug zur Verifikation der offenen Hypothesen (docs/VERIFIKATIONSPLAN.md).

Läuft auf Venus OS oder jedem Linux mit BlueZ + dbus-python + PyGObject.

  python3 lc_probe.py scan --seconds 900 --csv adv.csv
      Protokolliert jedes Advertisement von LevelControl-Kandidaten
      (Zeit, RSSI, Name, Hersteller-/Service-Daten). Beantwortet:
      H1 (stecken Messwerte im Advertisement?), Advertising-Intervall, Reichweite.

  python3 lc_probe.py gatt AA:BB:CC:DD:EE:FF [--no-trigger]
      Einmalige Verbindung: listet alle GATT-Charakteristiken mit Flags,
      liest lesbare Werte (hex), misst Dauer jeder Phase. Beantwortet H2/H4.

Hinweis: Während `gatt` nicht gleichzeitig App oder iNet-X-Panel verbinden
lassen – der Sensor akzeptiert nur eine Verbindung.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from truma_lc import protocol  # noqa: E402
from truma_lc.bluez_gatt import (  # noqa: E402
    ADAPTER_IFACE, BLUEZ, CHAR_IFACE, DEVICE_IFACE, OM_IFACE, PROPS_IFACE, BluezGattReader, find_adapter_path,
)


def _hexmap(d) -> str:
    if not d:
        return ""
    return ";".join(f"{k}={bytes(v).hex()}" for k, v in d.items())


def cmd_scan(args) -> None:
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    om = dbus.Interface(bus.get_object(BLUEZ, "/"), OM_IFACE)
    apath = find_adapter_path(om.GetManagedObjects(), args.adapter)
    adapter = dbus.Interface(bus.get_object(BLUEZ, apath), ADAPTER_IFACE)
    out = open(args.csv, "w", newline="") if args.csv else None
    writer = csv.writer(out) if out else None
    if writer:
        writer.writerow(["t", "address", "rssi", "name", "manufacturer", "service_data", "uuids"])
    cache: dict[str, dict] = {}
    t0 = time.monotonic()

    def handle(path, props):
        if "/dev_" not in path:
            return
        addr = path.rsplit("/dev_", 1)[1].replace("_", ":")
        merged = cache.setdefault(addr, {})
        merged.update(props)
        uuids = [str(u) for u in merged.get("UUIDs", [])]
        mfg = merged.get("ManufacturerData") or {}
        if not protocol.looks_like_levelcontrol(uuids, [int(k) for k in mfg]) and \
                (args.address or "").upper() != addr.upper():
            return
        row = [f"{time.monotonic() - t0:.1f}", addr, props.get("RSSI", merged.get("RSSI")),
               protocol.friendly_name(str(merged.get("Name", ""))), _hexmap(props.get("ManufacturerData")),
               _hexmap(props.get("ServiceData")), ",".join(uuids)]
        print(*row, sep=" | ", flush=True)
        if writer:
            writer.writerow(row)
            out.flush()

    bus.add_signal_receiver(lambda p, i: handle(str(p), i.get(DEVICE_IFACE, {})),
                            dbus_interface=OM_IFACE, signal_name="InterfacesAdded")
    bus.add_signal_receiver(lambda iface, ch, _inv, path=None: iface == DEVICE_IFACE and handle(str(path), ch),
                            dbus_interface=PROPS_IFACE, signal_name="PropertiesChanged", path_keyword="path")
    try:
        adapter.SetDiscoveryFilter({"Transport": "le", "DuplicateData": dbus.Boolean(True)})
        adapter.StartDiscovery()
    except dbus.DBusException as exc:
        print(f"Hinweis: StartDiscovery: {exc} – nutze laufende Discovery anderer Dienste", file=sys.stderr)
    loop = GLib.MainLoop()
    GLib.timeout_add_seconds(args.seconds, loop.quit)
    print(f"Scanne {args.seconds}s auf {apath} … (Strg+C beendet)", file=sys.stderr)
    try:
        loop.run()
    except KeyboardInterrupt:
        pass


def cmd_gatt(args) -> None:
    import dbus

    bus = dbus.SystemBus()
    om = dbus.Interface(bus.get_object(BLUEZ, "/"), OM_IFACE)
    objs = om.GetManagedObjects()
    apath = find_adapter_path(objs, args.adapter)
    dpath = f"{apath}/dev_{args.address.upper().replace(':', '_')}"
    if dpath not in objs:
        sys.exit("Gerät BlueZ unbekannt – zuerst `scan` laufen lassen, bis es auftaucht.")
    dev = dbus.Interface(bus.get_object(BLUEZ, dpath), DEVICE_IFACE)
    props = dbus.Interface(bus.get_object(BLUEZ, dpath), PROPS_IFACE)
    t = time.monotonic()
    dev.Connect(timeout=30)
    print(f"verbunden nach {time.monotonic() - t:.1f}s")
    try:
        BluezGattReader._wait_services(props)
        print(f"Dienste aufgelöst nach {time.monotonic() - t:.1f}s")
        for path, ifaces in sorted(om.GetManagedObjects().items()):
            c = ifaces.get(CHAR_IFACE)
            if c is None or not str(path).startswith(dpath + "/"):
                continue
            flags = ",".join(str(f) for f in c.get("Flags", []))
            value = ""
            if "read" in flags:
                try:
                    ch = dbus.Interface(bus.get_object(BLUEZ, path), CHAR_IFACE)
                    value = bytes(ch.ReadValue({}, timeout=10)).hex()
                except dbus.DBusException as exc:
                    value = f"<{exc.get_dbus_name()}>"
            print(f"{c['UUID']}  [{flags}]  {value}")
    finally:
        dev.Disconnect()
    reader = BluezGattReader(args.adapter, trigger_measurement=not args.no_trigger)
    t = time.monotonic()
    reading, pw = reader.read(args.address, None)
    print(f"Messung ({'mit' if not args.no_trigger else 'ohne'} Trigger) in {time.monotonic() - t:.1f}s: {reading}")
    print(f"Passwort (für H2 mehrfach vergleichen): {pw.hex()}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--adapter", help="MAC des Bluetooth-Adapters (Default: erster)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--seconds", type=int, default=600)
    s.add_argument("--csv")
    s.add_argument("--address", help="zusätzlich diese MAC protokollieren")
    g = sub.add_parser("gatt")
    g.add_argument("address")
    g.add_argument("--no-trigger", action="store_true")
    args = ap.parse_args()
    {"scan": cmd_scan, "gatt": cmd_gatt}[args.cmd](args)


if __name__ == "__main__":
    main()

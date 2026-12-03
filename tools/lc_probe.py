#!/usr/bin/env python3
"""Diagnosewerkzeug (BlueZ- und direkter HCI-Modus) zur Verifikation der offenen Hypothesen (docs/VERIFIKATIONSPLAN.md).

Läuft auf Venus OS oder jedem Linux mit BlueZ + dbus-python + PyGObject.

  python3 lc_probe.py scan --seconds 900 --csv adv.csv
      Protokolliert jedes Advertisement von LevelControl-Kandidaten
      (Zeit, RSSI, Name, Hersteller-/Service-Daten). Beantwortet:
      H1 (stecken Messwerte im Advertisement?), Advertising-Intervall, Reichweite.

  python3 lc_probe.py gatt AA:BB:CC:DD:EE:FF [--no-trigger]
      Einmalige Verbindung: listet alle GATT-Charakteristiken mit Flags,
      liest lesbare Werte (hex), misst Dauer jeder Phase. Beantwortet H2/H4.

  Direkter Weg über den eigenen Dongle (Dienst vorher stoppen:
  svc -d /service/truma-lc-bridge):

  python3 lc_probe.py adapters
      Listet alle Bluetooth-Controller mit MAC und Bus (USB/UART).
  python3 lc_probe.py adv-check --dongle 00:1A:7D:DA:71:13 AA:BB:CC:DD:EE:FF --seconds 900
      Hypothese H1 (größte Energieersparnis): Stecken die Messwerte schon in den
      Advertisements? Liest einmal Passwort + gespeicherten Messwert (ohne Trigger),
      hört dann passiv zu und sucht den bekannten Messwert verschlüsselt/entschlüsselt
      in jedem Advertisement des Sensors.
  python3 lc_probe.py who [--config /data/truma-lc/truma-lc.ini]
      Wer nutzt welchen Adapter? hci-Nummer, MAC, Bus, BlueZ (Powered/
      Discovering), dbus-ble-sensors (GUI-Liste), truma-lc-bridge-Dongle,
      Kernel-Hinweise auf Fremdzugriffe. Nach jedem Reboot ausführen.
  python3 lc_probe.py hci-scan --dongle 00:1A:7D:DA:71:13 --seconds 600
      Passiver Scan im exklusiven HCI User Channel (sieht, was der Dienst sieht).
  python3 lc_probe.py hci-read --dongle 00:1A:7D:DA:71:13 AA:BB:CC:DD:EE:FF
      Eine komplette Messung über den Mini-Stack mit Zeitmessung je Phase.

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


_OPEN_CENTRALS: list = []


def _central(args):
    from truma_lc.hci.linux import UserChannel, list_adapters, resolve_adapter
    from truma_lc.hci.stack import Central

    try:
        a = resolve_adapter(args.dongle, None, args.allow_non_usb)
    except (LookupError, PermissionError) as exc:
        lines = [f"Abbruch: {exc}", "", "Vorhandene Bluetooth-Adapter:"]
        adapters = list_adapters()
        lines += [f"  hci{x.index}  {x.address}  Bus={x.bus}" for x in adapters] or ["  (keine)"]
        if not any(x.bus == "USB" for x in adapters):
            lines += ["", "Kein USB-Dongle erkannt. Prüfen: Dongle eingesteckt? `lsusb`,",
                      "`dmesg | grep -i -E 'btusb|bluetooth|hci'`."]
        else:
            lines += ["", "Für --dongle die MAC des Adapters mit Bus=USB verwenden."]
        sys.exit("\n".join(lines))
    print(f"Übernehme {a.name} ({a.address}, {a.bus}) exklusiv …", file=sys.stderr)
    c = Central(UserChannel.open(a.index))
    c.fast_interval_max = max(6, int(getattr(args, "max_interval_ms", 30.0) / 1.25))
    c.param_policy = getattr(args, "param_policy", "keep")
    ci = getattr(args, "connect_interval", "100-200").split("-")
    c.conn_interval_range = (max(6, int(float(ci[0]) / 1.25)), max(6, int(float(ci[-1]) / 1.25)))
    # Einschwingen: dbus-ble-sensors öffnet den Dongle nach INDEX_REMOVED evtl. per Raw-HCI neu
    waited = c.drain_until_quiet(6.0, 40.0)
    if c.foreign_commands:
        print(f"Hinweis H12: {c.foreign_commands} fremde HCI-Antwort(en), {waited:.0f}s bis Ruhe "
              f"(letzte 0x{c.last_foreign_opcode:04X})", file=sys.stderr)
    c.init()
    _OPEN_CENTRALS.append(c)
    return c


def _close_all() -> None:
    while _OPEN_CENTRALS:
        c = _OPEN_CENTRALS.pop()
        try:
            c.t.close()
        except Exception:  # noqa: BLE001
            pass


def _keep_scanning(c, seen_foreign: list, active: bool = False) -> None:
    """Scan neu setzen, wenn ein Fremdzugriff ihn verstellt/abgeschaltet hat.

    seen_foreign = [Zähler, Prüfzeitpunkt]. Der 10-s-Takt 'Scan an' von dbus-ble-sensors ist bei
    laufendem Scan harmlos; neu gesetzt wird bei fremden Scan-Parametern oder wenn nach einem
    fremden Kommando 3 s lang nichts mehr empfangen wird."""
    from truma_lc.hci.stack import OP_LE_SET_SCAN_PARAMS

    if len(seen_foreign) < 2:
        seen_foreign.append(None)
    now = time.monotonic()
    reason = None
    if c.foreign_commands != seen_foreign[0]:
        seen_foreign[0] = c.foreign_commands
        if c.last_foreign_opcode == OP_LE_SET_SCAN_PARAMS:
            reason = "fremde Scan-Parameter"
        else:
            seen_foreign[1] = now + 3.0
    if reason is None and seen_foreign[1] is not None and now >= seen_foreign[1]:
        seen_foreign[1] = None
        if c.last_advertisement_at is None or c.last_advertisement_at < (c.last_foreign_at or 0):
            reason = "nach fremdem Scan-Kommando nichts mehr empfangen"
    if reason:
        print(f"Hinweis H12: {reason} – Scan wird neu gesetzt", file=sys.stderr)
        c.start_scan(100, 100, active=active, force=True)


def _phase_lock(c) -> None:
    """Verbindung direkt hinter das periodische Fremdkommando (10-s-Takt) legen."""
    period = c.foreign_period()
    if period is None or c.last_foreign_at is None:
        return
    remaining = period - (time.monotonic() - c.last_foreign_at)
    if remaining < 7.0:
        print(f"Warte {remaining:.1f}s auf die nächste Lücke im 10-s-Takt von dbus-ble-sensors …",
              file=sys.stderr)
        c.wait_for_foreign(remaining + 1.5)


def cmd_adapters(_args) -> None:
    from truma_lc.hci.linux import list_adapters

    for a in list_adapters():
        print(f"hci{a.index}  {a.address}  Bus={a.bus:<5} up={a.up}")


def cmd_who(args) -> None:
    import subprocess

    from truma_lc.hci.linux import list_adapters

    dongle = None
    if args.config and os.path.exists(args.config):
        try:
            from truma_lc.config import load

            dongle = (load(args.config).radio.adapter_address or "").upper() or None
        except Exception as exc:  # noqa: BLE001
            print(f"Konfiguration nicht lesbar: {exc}", file=sys.stderr)

    bluez, ble_ifaces = {}, {}
    try:
        import dbus

        bus = dbus.SystemBus()
        objs = dbus.Interface(bus.get_object(BLUEZ, "/"), OM_IFACE).GetManagedObjects()
        for path, ifaces in objs.items():
            a = ifaces.get(ADAPTER_IFACE)
            if a is not None:
                bluez[str(a.get("Address", "")).upper()] = (str(path), bool(a.get("Powered")), bool(a.get("Discovering")))
    except Exception as exc:  # noqa: BLE001
        print(f"BlueZ nicht abfragbar: {exc}", file=sys.stderr)
    try:
        import dbus

        val = dbus.SystemBus().get_object("com.victronenergy.ble", "/Interfaces").GetValue()
        # Erwartet: {"hci0": {"Address": "..."}, ...} bzw. {"hci0/Address": "..."}
        for k, v in dict(val).items():
            name = str(k).split("/")[0]
            addr = v.get("Address") if hasattr(v, "get") else v
            ble_ifaces[str(addr).upper()] = name
    except Exception as exc:  # noqa: BLE001
        print(f"dbus-ble-sensors (com.victronenergy.ble) nicht abfragbar: {exc}", file=sys.stderr)

    vble_addr = None  # None = VenusOS_BLE nicht gefunden, "" = ohne adapter_address
    if os.path.exists(args.vble_config):
        import re

        m = re.search(r'^\s*adapter_address\s*=\s*"([^"]*)"', open(args.vble_config).read(), re.M)
        vble_addr = m.group(1).upper() if m else ""
    print(f"{'hci':<5} {'MAC':<17} {'Bus':<5} {'up':<5} {'BlueZ':<28} {'dbus-ble-sensors':<17} Rolle")
    for a in list_adapters():
        bz = bluez.get(a.address)
        bz_txt = "-" if bz is None else f"{bz[0].rsplit('/', 1)[-1]} pow={int(bz[1])} disc={int(bz[2])}"
        role = []
        if dongle and a.address == dongle:
            role.append("truma-lc-bridge (exklusiv erwartet)")
            if bz is not None:
                role.append("WARNUNG: noch in BlueZ sichtbar -> Dienst läuft nicht/hat ihn nicht übernommen")
        if a.bus == "UART":
            role.append("Onboard")
        if vble_addr is not None:
            if vble_addr and a.address == vble_addr:
                role.append("VenusOS_BLE (adapter_address)")
            elif not vble_addr and a.index == 0:
                role.append("VenusOS_BLE ohne adapter_address -> nutzt hci0")
        print(f"hci{a.index:<2} {a.address:<17} {a.bus:<5} {str(a.up):<5} {bz_txt:<28} "
              f"{ble_ifaces.get(a.address, '-'):<17} {'; '.join(role)}")
    try:
        log = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=10).stdout
        hits = [ln for ln in log.splitlines() if "tx timeout" in ln and "hci" in ln]
        if hits:
            print("\nKernel meldet Kommando-Timeouts (Hinweis auf Raw-HCI-Fremdzugriff auf einen User-Channel-Dongle):")
            print("\n".join(hits[-5:]))
    except Exception:  # noqa: BLE001
        pass


def cmd_hci_scan(args) -> None:
    c = _central(args)
    t0 = time.monotonic()

    def on_adv(adv):
        lc = protocol.looks_like_levelcontrol(adv.uuids, list(adv.manufacturer))
        if lc or (args.address or "").upper() == adv.address:
            print(f"{time.monotonic() - t0:7.1f}s {adv.address} typ={adv.address_type} evt={adv.event_type} "
                  f"rssi={adv.rssi} name={protocol.friendly_name(adv.name)!r} data={adv.data.hex()}", flush=True)

    c.on_advertisement = on_adv
    c.start_scan(100, 100 if args.continuous else 30)
    end = time.monotonic() + args.seconds
    try:
        while time.monotonic() < end:
            c.pump(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        c.stop_scan()
        c.t.close()


def cmd_hci_read(args) -> None:
    from truma_lc.protocol import TRIGGER_INIT, TRIGGER_MEASURE, UUID_MEASUREMENT, UUID_PASSWORD, UUID_TRIGGER

    c = _central(args)
    seen, others = {}, set()

    def on_adv(adv):
        others.add(adv.address)
        if adv.address == args.address.upper() and adv.event_type in (0x00, 0x01):
            seen.setdefault("adv", adv)

    c.on_advertisement = on_adv
    c.start_scan(100, 100)
    foreign = [c.foreign_commands]
    t = time.monotonic()
    last_report = t
    while "adv" not in seen and time.monotonic() - t < args.wait:
        c.pump(0.5)
        _keep_scanning(c, foreign)
        if time.monotonic() - last_report > 30:
            last_report = time.monotonic()
            print(f"… {time.monotonic() - t:.0f}s, {len(others)} Geräte gehört, Sensor noch nicht", file=sys.stderr)
    if "adv" not in seen:
        c.t.close()
        sys.exit(f"Kein verbindbares Advertisement von {args.address} in {args.wait}s "
                 f"({len(others)} andere Geräte gehört)")
    adv = seen["adv"]
    print(f"Advertisement nach {time.monotonic() - t:.1f}s, RSSI {adv.rssi}, Adresstyp {adv.address_type}")
    c.stop_scan()
    phases: list[tuple[str, float]] = []
    t_all = time.monotonic()

    def phase(name, t0):
        phases.append((name, time.monotonic() - t0))

    _phase_lock(c)
    c.stop_scan(force=True)
    t = time.monotonic()
    h = c.connect(adv.address, adv.address_type, 15)
    phase("verbinden", t)
    try:
        t = time.monotonic()
        mtu = c.exchange_mtu(h)
        phase(f"MTU-Austausch (-> {mtu})", t)
        t = time.monotonic()
        chars = c.discover_characteristics(h)
        phase(f"Discovery ({len(chars)} Charakteristiken)", t)
        if args.list:
            for uuid, vh in sorted(chars.items(), key=lambda kv: kv[1]):
                print(f"  0x{vh:04X}  {uuid}")
        if args.dump:
            t = time.monotonic()
            _dump_chars(c, h, chars)
            phase("Dump aller Charakteristiken", t)
        if args.info:
            t = time.monotonic()
            for short, label in INFO_CHARS:
                uuid = f"0000{short:04x}-0000-1000-8000-00805f9b34fb"
                if uuid in chars:
                    try:
                        v = c.read(h, chars[uuid])
                        txt = str(v[0]) + " %" if short == 0x2A19 and v else v.decode("utf-8", "replace").strip("\x00")
                    except Exception as exc:  # noqa: BLE001
                        txt = f"<{exc}>"
                    print(f"  {label:<22} {txt}")
            phase("Geräteinfo lesen", t)
        t = time.monotonic()
        pw = c.read(h, chars[UUID_PASSWORD])
        phase("Passwort lesen", t)
        if not args.no_trigger:
            t = time.monotonic()
            c.write_without_response(h, chars[UUID_TRIGGER], bytes([TRIGGER_INIT]))
            c.wait(0.4)
            c.write_without_response(h, chars[UUID_TRIGGER], bytes([TRIGGER_MEASURE]))
            c.wait(3.0)
            phase("Messung auslösen + 3,4 s warten", t)
        t = time.monotonic()
        raw = c.read(h, chars[UUID_MEASUREMENT])
        phase("Messwert lesen", t)
        print(f"Rohwert {raw.hex()}")
        print(protocol.decode_measurement(pw, raw))
    finally:
        t = time.monotonic()
        c.disconnect(h)
        phase("trennen", t)
        c.t.close()
    print("\nZeiten je Phase:")
    for name, dt in phases:
        print(f"  {name:<40} {dt:6.1f} s")
    print(f"  {'gesamt':<40} {time.monotonic() - t_all:6.1f} s")
    for (imin, imax, lat, to), (amin, amax, _l, _t) in zip(c.param_requests, c.applied_params):
        print(f"Sensor bot Verbindungsintervall {imin * 1.25:.1f}–{imax * 1.25:.1f} ms an "
              f"(Latenz {lat}, Timeout {to * 10} ms); gewählt: {amin * 1.25:.1f}–{amax * 1.25:.1f} ms")
    if not c.param_requests:
        print("Sensor hat keine Änderung der Verbindungsparameter angefragt.")
    print(f"Fremde HCI-Antworten insgesamt (H12): {c.foreign_commands}")
    print("Hinweis: Der Dienst merkt sich die Handles; ab der 2. Messung entfällt die Discovery.")


def _adv_fields(adv) -> list[tuple[str, bytes]]:
    """Alle Datenfelder eines Advertisements, inkl. Hersteller-ID-Bytes."""
    out = [("roh", adv.data)]
    for cid, data in adv.manufacturer.items():
        out.append((f"hersteller 0x{cid:04X}", cid.to_bytes(2, "little") + data))
    for uuid, data in adv.service_data.items():
        out.append((f"servicedaten {uuid[4:8]}", data))
    return out


def cmd_adv_check(args) -> None:
    from truma_lc.hci.stack import HciError
    from truma_lc.protocol import (UUID_MEASUREMENT, UUID_PASSWORD, derive_key, parse_plaintext,
                                   plausibility_errors, rc4)

    c = _central(args)
    target = args.address.upper()
    seen = {}

    def first(adv):
        if adv.address == target and adv.event_type in (0x00, 0x01):
            seen.setdefault("adv", adv)

    c.on_advertisement = first
    c.start_scan(100, 100)
    t = time.monotonic()
    while "adv" not in seen and time.monotonic() - t < args.wait:
        c.pump(0.5)
    if "adv" not in seen:
        c.t.close()
        sys.exit("Sensor nicht gefunden")
    pw, plain = None, None
    dumped: dict = {}
    if args.password:
        pw = bytes.fromhex(args.password)
    elif os.path.exists(args.state):
        try:
            import json

            hexpw = json.load(open(args.state)).get("devices", {}).get(target, {}).get("password")
            pw = bytes.fromhex(hexpw) if hexpw else None
            if pw:
                print(f"Passwort aus {args.state} übernommen – keine Verbindung nötig.", file=sys.stderr)
        except Exception:  # noqa: BLE001
            pw = None
    if not args.no_reference:
        t_learn = time.monotonic()
        while c.foreign_period() is None and time.monotonic() - t_learn < 45:
            c.pump(0.5)  # Takt der Fremdkommandos lernen (max. 45 s)
        _phase_lock(c)
        c.stop_scan(force=True)
        h = None
        try:
            h = c.connect(target, seen["adv"].address_type, 15)
            c.exchange_mtu(h)
            chars = c.discover_characteristics(h)
            if pw is None:
                pw = c.read(h, chars[UUID_PASSWORD])
            cipher = c.read(h, chars[UUID_MEASUREMENT])  # ohne Trigger: kein Ultraschall
            if args.dump:
                dumped.update(_dump_chars(c, h, chars))
            plain = rc4(derive_key(pw), cipher)
        except HciError as exc:
            starts = [ts for ts, txt in c.timeline if "Verbindungsaufbau" in txt]
            t_ref = starts[-1] if starts else 0
            print(f"Referenzmessung gescheitert ({exc}) – höre trotzdem zu.", file=sys.stderr)
            print("  Ablauf:\n" + "\n".join(f"    {ts - t_ref:+6.2f}s  {txt}" for ts, txt in c.timeline
                                           if ts >= t_ref - 12), file=sys.stderr)
        finally:
            if h is not None:
                try:
                    c.disconnect(h)
                except HciError:
                    pass
    key = derive_key(pw) if pw else None
    probe = plain[:4] if plain else None
    cipher = rc4(key, plain) if (key and plain) else None
    if plain:
        ref = parse_plaintext(plain)
        print(f"Referenz (ohne Trigger gelesen): {ref.percent} %, {ref.kg:.1f} kg, Batt {ref.battery} %, "
              f"Klartext {plain.hex()}")
    elif key:
        print("Keine Referenz: Suche nach plausibel entschlüsselbaren Feldern mit bekanntem Schlüssel.")
    else:
        print("Weder Referenz noch Passwort: nur Rohdaten und wechselnde Bytes werden gezeigt.")
    print(f"Höre {args.seconds}s {'aktiv' if args.active else 'passiv'} zu …\n")

    stats = {"adv": 0, "unique": set(), "hits": [], "samples": {}}
    prev = {}

    def on_adv(adv):
        if adv.address != target:
            return
        stats["adv"] += 1
        if adv.data in stats["unique"]:
            return
        stats["unique"].add(adv.data)
        for cid, data in adv.manufacturer.items():
            if len(data) == 8:  # Zähler steckt in den "Company-ID"-Bytes
                stats["samples"][cid.to_bytes(2, "little")] = data
        kind = {0: "ADV_IND", 1: "DIRECT", 2: "SCAN_IND", 3: "NONCONN", 4: "SCAN_RSP"}.get(adv.event_type, "?")
        stamp = f"{time.strftime('%H:%M:%S')} {time.monotonic() - t0:7.1f}s {kind:<8} rssi={adv.rssi}"
        print(f"{stamp} roh={adv.data.hex()}")
        for name, field in _adv_fields(adv):
            old = prev.get(name)
            if old is not None and len(old) == len(field):
                diff = [i for i in range(len(field)) if old[i] != field[i]]
                if diff:
                    print(f"          {name}: geänderte Byte-Positionen {diff}")
            prev[name] = field
            if cipher and cipher in field:
                stats["hits"].append((name, "verschlüsselter Messwert unverändert enthalten"))
            if probe and probe in field:
                stats["hits"].append((name, "Klartext-Messwert enthalten"))
            if key:
                for off in range(0, max(0, len(field) - 4)):
                    dec = rc4(key, field[off:])
                    if probe is not None:
                        if dec[:4] == probe:
                            stats["hits"].append((name, f"RC4 ab Offset {off} ergibt den Messwert"))
                    else:
                        try:
                            cand = parse_plaintext(dec[:8])
                        except Exception:  # noqa: BLE001
                            continue
                        if not plausibility_errors(cand) and cand.grams > 0:
                            stats["hits"].append((name, f"RC4 ab Offset {off} plausibel: {cand.percent} %, "
                                                        f"{cand.kg:.1f} kg, Batt {cand.battery} %"))

    heard = {"n": 0, "devices": set()}
    target_handler = on_adv

    def on_any(adv):
        heard["n"] += 1
        heard["devices"].add(adv.address)
        target_handler(adv)

    c.on_advertisement = on_any
    burst = args.burst_every > 0
    # Im Burst-Modus nur alle burst_every s für burst_on s aktiv scannen (schont den Sensor)
    active_now = args.active and not burst
    c.start_scan(100, 100, active=active_now)
    if args.active:
        print("AKTIVER Scan: Der Sensor sendet auf jede Anfrage eine Scan-Antwort (kostet Sensorenergie"
              + (f"; nur {args.burst_on:.0f}s je {args.burst_every:.0f}s)." if burst else ", nur kurz testen)."),
              file=sys.stderr)
    foreign = [c.foreign_commands]
    t0 = time.monotonic()
    last_report = last_any = t0
    next_burst = t0 + 1.0
    burst_end = None
    triggered = args.trigger_after <= 0
    seen_n = 0
    try:
        while time.monotonic() - t0 < args.seconds:
            c.pump(0.5)
            now = time.monotonic()
            if burst and args.active:
                if burst_end is None and now >= next_burst:
                    c.start_scan(100, 100, active=True)
                    burst_end, next_burst = now + args.burst_on, now + args.burst_every
                elif burst_end is not None and now >= burst_end:
                    c.start_scan(100, 100, active=False)
                    burst_end = None
                active_now = burst_end is not None
            if not triggered and now - t0 >= args.trigger_after:
                triggered = True
                _trigger_measurement(c, target, seen["adv"].address_type, pw)
                c.start_scan(100, 100, active=active_now, force=True)
            _keep_scanning(c, foreign, active=active_now)
            if heard["n"] != seen_n:
                seen_n, last_any = heard["n"], now
            elif now - last_any > 60:
                print("Hinweis: 60 s gar kein Advertisement – Scan wird neu gesetzt", file=sys.stderr)
                c.start_scan(100, 100, active=active_now, force=True)
                last_any = now
            if now - last_report > 60:
                last_report = now
                print(f"… {now - t0:.0f}s: {heard['n']} Advertisements von {len(heard['devices'])} Geräten, "
                      f"davon Sensor {stats['adv']}, {len(stats['unique'])} verschiedene", file=sys.stderr)
    except KeyboardInterrupt:
        pass
    finally:
        c.stop_scan(force=True)
        c.t.close()
    print(f"\n{stats['adv']} Advertisements des Sensors, {len(stats['unique'])} verschiedene "
          f"(insgesamt {heard['n']} von {len(heard['devices'])} Geräten gehört).")
    if dumped:
        cand = _test_key_candidates(dumped, sorted(stats["samples"].items()), plain)
        print(f"\nSchlüsselsuche mit {len(dumped)} gelesenen Werten über {len(stats['samples'])} "
              f"Scan-Antwort-Varianten: " + ("; ".join(cand) if cand else "kein Treffer"))
    if stats["hits"]:
        print("TREFFER – Messwerte stecken offenbar im Advertisement (H1):")
        for name, what in sorted(set(stats["hits"])):
            print(f"  {name}: {what}")
    else:
        print("Kein Treffer: Der aktuelle Messwert ließ sich in keinem Advertisement-Feld finden "
              "(weder direkt noch mit dem GATT-Schlüssel per RC4 ab beliebigem Offset). "
              "Andere Kodierungen sind damit nicht ausgeschlossen.")


def _dump_chars(c, h, chars: dict) -> dict:
    """Alle lesbaren Charakteristiken lesen und mit Deutungshilfen ausgeben."""
    import struct as _st

    from truma_lc.hci.stack import HciError

    values = {}
    print("\nDump aller Charakteristiken (Handle, UUID, Wert):")
    for uuid, vh in sorted(chars.items(), key=lambda kv: kv[1]):
        try:
            v = c.read(h, vh)
        except HciError as exc:
            print(f"  0x{vh:04X}  {uuid}  <{getattr(exc, 'status', None) and hex(exc.status) or exc}>")
            continue
        values[uuid] = v
        txt = v.decode("ascii", "replace") if v and all(32 <= b < 127 for b in v) else ""
        hints = []
        if len(v) >= 4:
            for name, fmt in (("u32le", "<I"), ("u32be", ">I")):
                x = _st.unpack(fmt, v[:4])[0]
                if 1577836800 <= x <= 1893456000:  # 2020..2030 als Unix-Zeit
                    hints.append(f"{name}={time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(x))} UTC?")
                elif 0 < x < 10 * 365 * 86400 and name == "u32le":
                    hints.append(f"u32le={x} (≈{x / 86400:.1f} d, falls Sekunden)")
        if len(v) == 2:
            hints.append(f"u16le={_st.unpack('<H', v)[0]} u16be={_st.unpack('>H', v)[0]}")
        shown = repr(txt) if txt else ""
        print(f"  0x{vh:04X}  {uuid}  {v.hex() or '(leer)'}  {shown} {' '.join(hints)}")
    return values


def _test_key_candidates(values: dict, samples: list, plain) -> list:
    """Jeden gelesenen Wert als RC4-Schlüssel (pur, mit Zähler, XOR 'TRUMA') für die
    Scan-Antwort-Nutzlast probieren. samples = [(zähler2, nutzlast8)], plain = GATT-Klartext."""
    from truma_lc.protocol import KEY_MASK, rc4

    if not plain or not samples:
        return []
    known = {i: plain[i] for i in (0, 1, 2, 3, 4, 6, 7)}
    hits = []
    for uuid, v in values.items():
        if len(v) < 4:
            continue
        bases = {"wert": v}
        if len(v) == 5:
            bases["wert^TRUMA"] = bytes(a ^ b for a, b in zip(v, KEY_MASK))
        for bn, b in bases.items():
            for form in ("k", "k+c", "c+k", "k+crev", "crev+k"):
                good = 0
                for ctr, ct in samples:
                    key = {"k": b, "k+c": b + ctr, "c+k": ctr + b, "k+crev": b + ctr[::-1],
                           "crev+k": ctr[::-1] + b}[form]
                    pt = bytes(x ^ y for x, y in zip(ct, rc4(key, bytes(8))))
                    if sum(pt[i] == val for i, val in known.items()) >= 6:
                        good += 1
                if good:
                    hits.append(f"{uuid} ({bn}, RC4 {form}): {good}/{len(samples)} Proben plausibel")
    return hits


def _trigger_measurement(c, target: str, addr_type: int, pw) -> None:
    """Zwischendurch eine frische Ultraschallmessung auslösen und den Klartext ausgeben (Korrelation H1)."""
    from truma_lc.hci.stack import HciError
    from truma_lc.protocol import (TRIGGER_INIT, TRIGGER_MEASURE, UUID_MEASUREMENT, UUID_PASSWORD,
                                   UUID_TRIGGER, derive_key, parse_plaintext, rc4)

    print(f"\n--- {time.strftime('%H:%M:%S')} löse Messung aus (Korrelation) ---", file=sys.stderr)
    _phase_lock(c)
    c.stop_scan(force=True)
    h = None
    try:
        h = c.connect(target, addr_type, 15)
        chars = c.discover_characteristics(h)
        key_pw = pw or c.read(h, chars[UUID_PASSWORD])
        c.write_without_response(h, chars[UUID_TRIGGER], bytes([TRIGGER_INIT]))
        c.wait(0.4)
        c.write_without_response(h, chars[UUID_TRIGGER], bytes([TRIGGER_MEASURE]))
        c.wait(3.0)
        plain = rc4(derive_key(key_pw), c.read(h, chars[UUID_MEASUREMENT]))
        r = parse_plaintext(plain)
        print(f"--- neue Messung: {r.percent} %, {r.kg:.1f} kg, Klartext {plain.hex()} ---\n")
    except HciError as exc:
        print(f"--- Messung gescheitert: {exc} ---\n", file=sys.stderr)
    finally:
        if h is not None:
            try:
                c.disconnect(h)
            except HciError:
                pass


INFO_CHARS = [
    (0x2A29, "Hersteller"), (0x2A24, "Modell"), (0x2A25, "Seriennummer"),
    (0x2A27, "Hardware-Version"), (0x2A26, "Firmware-Version"), (0x2A28, "Software-Version"),
    (0x2A19, "Batterie (Standard)"),
]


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
    sub.add_parser("adapters")
    ac = sub.add_parser("adv-check")
    ac.add_argument("--dongle", required=True)
    ac.add_argument("address")
    ac.add_argument("--seconds", type=int, default=900)
    ac.add_argument("--wait", type=int, default=600)
    ac.add_argument("--password", help="Sensor-Passwort (hex), falls bekannt")
    ac.add_argument("--state", default="/data/truma-lc/state.json",
                    help="Zustandsdatei des Dienstes (Passwort wird dort gesucht)")
    ac.add_argument("--no-reference", action="store_true", help="keine Verbindung, nur zuhören")
    ac.add_argument("--dump", action="store_true",
                    help="bei der Referenzmessung alle Charakteristiken lesen und als Schlüssel testen")
    ac.add_argument("--burst-every", type=float, default=0,
                    help="nur alle N s aktiv scannen (mit --active; schont den Sensor), z. B. 60")
    ac.add_argument("--burst-on", type=float, default=3.0, help="Dauer je aktivem Scan-Burst in s")
    ac.add_argument("--trigger-after", type=float, default=0,
                    help="nach N s eine Messung auslösen und den Klartext zeigen (Korrelation)")
    ac.add_argument("--active", action="store_true",
                    help="aktiver Scan: auch Scan-Antworten (SCAN_RSP) prüfen – kostet Sensorenergie, kurz halten")
    ac.add_argument("--allow-non-usb", action="store_true")
    ac.add_argument("--connect-interval", default="100-200",
                    help="Verbindungsintervall beim Aufbau in ms, z. B. 100-200 (Default) oder 30-50")
    ac.add_argument("--param-policy", choices=("keep", "fast", "accept"), default="keep",
                    help="Umgang mit dem Intervallwunsch des Sensors (Default keep = kein Wechsel)")
    ac.add_argument("--max-interval-ms", type=float, default=30.0,
                    help="Obergrenze Verbindungsintervall beim Annehmen der Sensor-Wünsche (Default 30)")
    w = sub.add_parser("who")
    w.add_argument("--config", default="/data/truma-lc/truma-lc.ini")
    w.add_argument("--vble-config", default="/data/victron-ble-dbus/config.toml")
    hs = sub.add_parser("hci-scan")
    hs.add_argument("--dongle", required=True, help="MAC des eigenen USB-Dongles")
    hs.add_argument("--seconds", type=int, default=600)
    hs.add_argument("--continuous", action="store_true", help="100 %% Scan-Duty statt 30 %%")
    hs.add_argument("--address")
    hs.add_argument("--allow-non-usb", action="store_true")
    hr = sub.add_parser("hci-read")
    hr.add_argument("--dongle", required=True)
    hr.add_argument("address")
    hr.add_argument("--wait", type=int, default=600, help="max. Sekunden auf ein Advertisement warten")
    hr.add_argument("--no-trigger", action="store_true")
    hr.add_argument("--list", action="store_true", help="alle Charakteristiken auflisten")
    hr.add_argument("--info", action="store_true", help="Hersteller/Firmware/Batterie (Standard-GATT) lesen")
    hr.add_argument("--dump", action="store_true", help="alle lesbaren Charakteristiken auslesen (Forschung)")
    hr.add_argument("--allow-non-usb", action="store_true")
    hr.add_argument("--connect-interval", default="100-200",
                    help="Verbindungsintervall beim Aufbau in ms, z. B. 100-200 (Default) oder 30-50")
    hr.add_argument("--param-policy", choices=("keep", "fast", "accept"), default="keep",
                    help="Umgang mit dem Intervallwunsch des Sensors (Default keep = kein Wechsel)")
    hr.add_argument("--max-interval-ms", type=float, default=30.0,
                    help="Obergrenze Verbindungsintervall beim Annehmen der Sensor-Wünsche (Default 30)")
    args = ap.parse_args()
    handlers = {"scan": cmd_scan, "gatt": cmd_gatt, "adapters": cmd_adapters, "who": cmd_who, "adv-check": cmd_adv_check,
     "hci-scan": cmd_hci_scan, "hci-read": cmd_hci_read}
    from truma_lc.hci.stack import HciError

    attempts = 2 if args.cmd in ("hci-read", "adv-check") else 1
    for attempt in range(1, attempts + 1):
        try:
            handlers[args.cmd](args)
            return
        except HciError as exc:
            diag, timeline = [], ""
            for c in _OPEN_CENTRALS:
                for imin, imax, lat, to in c.param_requests:
                    diag.append(f"Sensor bot {imin * 1.25:.1f}–{imax * 1.25:.1f} ms an")
                for imin, imax, _l, _t in c.applied_params:
                    diag.append(f"gewählt {imin * 1.25:.1f}–{imax * 1.25:.1f} ms")
                diag.append(f"ATT-MTU {c.att_mtu}, fremde HCI-Antworten {c.foreign_commands}, "
                            f"Strategie {c.param_policy}")
                starts = [ts for ts, txt in c.timeline if "Verbindungsaufbau" in txt]
                t_ref = starts[-1] if starts else (c.timeline[0][0] if c.timeline else 0)
                timeline = "\n".join(f"    {ts - t_ref:+6.2f}s  {txt}" for ts, txt in c.timeline
                                      if ts >= t_ref - 12)
            _close_all()
            print(f"\nFehler (Versuch {attempt}/{attempts}): {exc}", file=sys.stderr)
            if diag:
                print("  " + "; ".join(diag), file=sys.stderr)
                print("  Ablauf (relativ zum Verbindungsaufbau):\n" + timeline, file=sys.stderr)
            if attempt < attempts:
                print("Zweiter Versuch in 5 s …\n", file=sys.stderr)
                time.sleep(5)
            else:
                sys.exit(1)


if __name__ == "__main__":
    main()

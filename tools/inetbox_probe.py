#!/usr/bin/env python3
"""Prüfwerkzeug für die klassische Truma iNet Box (nur lesen). Siehe docs/HEIZUNG-MACHBARKEIT.md.

Der Pi gibt sich über BlueZ als Truma-App aus: Er wirbt mit der App-UUID und bietet
einen kleinen GATT-Dienst an. Die iNet Box verbindet sich daraufhin zum Pi. Danach
liest das Werkzeug die Werte der Box über GATT. Es schreibt **nie** auf die Box
(kein WriteValue, kein StartNotify).

Läuft auf Venus OS ab v3.85 ohne Zusatzpakete (Python 3.12, BlueZ 5.72, dbus-fast 2.21.1).
Der Onboard-Chip wird über BlueZ genutzt; der Dongle der Gas-Bridge bleibt unberührt.

  python3 inetbox_probe.py check [--adapter DC:A6:32:80:93:FA]
      Nur lesen: Kann der Adapter werben und GATT-Dienste anbieten? Welche
      Geräte kennt BlueZ schon (gekoppelt/verbunden)? Ändert nichts.

  python3 inetbox_probe.py pair [--adapter MAC] [--box AA:BB:CC:DD:EE:FF] [--window 180]
      Werben + Kopplungsfenster. Während des Fensters die Bluetooth-Taste an der
      iNet Box drücken. Ohne --box wird die erste Gegenstelle akzeptiert, die sich
      im Fenster verbindet; ist sie keine iNet Box, wird sie wieder getrennt und
      die Kopplung entfernt. Danach wie `read`.

  python3 inetbox_probe.py read --box AA:BB:CC:DD:EE:FF [--hold 0] [--interval 30]
      Werben ohne Kopplungsfenster und warten, bis sich die schon gekoppelte Box
      verbindet (prüft R4: Wiedererkennung trotz `Privacy = device`). Liest dann
      GATT-Tabelle, Messwerte, Einstellungen und Störungen. Mit --hold N bleibt die
      Verbindung N Sekunden bestehen und wird alle --interval Sekunden gelesen (R1).

  python3 inetbox_probe.py forget --box AA:BB:CC:DD:EE:FF
      Rückbau: Kopplung mit der Box in BlueZ entfernen.

Während das Werkzeug mit der Box verbunden ist, kommt die Truma-App nicht an die
Box (sie hält nur eine Verbindung). Bei Kopplung: Bluetooth auf Handys, die mit der
Box gekoppelt sind, vorher ausschalten, sonst belegt ein Handy die Box.

Nebenwirkungen auf dem Pi (alle nur zur Laufzeit, ein Neustart stellt den alten
Zustand her): eine zusätzliche Werbung (1 von 4 Plätzen), ein GATT-Dienst und bei
`pair` ein Kopplungs-Agent, der für die Dauer des Fensters Standard-Agent von BlueZ
ist (R6). Am Ende werden Werbung, Dienst und Agent wieder abgemeldet. Ob danach ein
zuvor registrierter Standard-Agent eines anderen Dienstes wieder greift, ist nicht
geprüft; ein Neustart des Pi stellt ihn sicher wieder her.

Protokollangaben (UUIDs, Kodierungen) nach Lorilonlon/truma-home-assistant-bridge
(MIT-Lizenz, PROTOCOL.md, bridge/protocol.py, bridge/faults.py). Der Code hier ist
eigenständig geschrieben.
"""

import argparse
import asyncio
import json
import re
import signal
import sys
import time

# ---------------------------------------------------------------------------
# Protokoll (rein, ohne D-Bus; getestet in tests/test_inetbox_probe.py)
# ---------------------------------------------------------------------------

ADVERTISED_UUID = "61808880-b7b3-11e4-b3a4-0002a5d5c51b"
PHONE_SERVICE = "73a58d00-c5a1-4f8e-8f55-1def871ddc81"
PHONE_CHARACTERISTIC = "73a58d01-c5a1-4f8e-8f55-1def871ddc81"
VENDOR_SUFFIX = "-0000-0000fe088214"

MEASUREMENT_SERVICE = "00000000-0003-0001-0000-0000fe088214"
MEASUREMENTS = {
    "room_temperature": "00000001-0003-0001-0000-0000fe088214",
    "water_temperature": "00000003-0003-0001-0000-0000fe088214",
    "voltage": "00000004-0003-0001-0000-0000fe088214",
}
HEATER_SERVICE = "00010000-0004-0001-0000-0000fe088214"
SETTINGS = {
    "target_temperature": "00010001-0004-0001-0000-0000fe088214",
    "fan": "00010002-0004-0001-0000-0000fe088214",
    "water_mode": "00010004-0004-0001-0000-0000fe088214",
}
FAULT_CHARACTERISTIC = "00000108-0004-0001-0000-0000fe088214"
FAULT_SERVICES = {
    "panel": "00030000-0004-0001-0000-0000fe088214",
    "heater": "00010000-0004-0001-0000-0000fe088214",
    "ac1": "00020000-0004-0001-0000-0000fe088214",
    "ac2": "00021000-0004-0001-0000-0000fe088214",
    "schaudt": "00040000-0004-0001-0000-0000fe088214",
}
FANS = {0: "Aus", 1: "Eco", 10: "High"}
WATER_MODES = {0: "Aus", 3130: "40 °C", 3330: "60 °C", 4730: "Boost"}

ADV_MAX_NAME = 8  # 3 (Flags) + 18 (128-Bit-UUID) + 2 + 8 = 31 Byte Werbedaten

MAC_RE = re.compile(r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")


def normalize_mac(value):
    mac = (value or "").strip().upper().replace("-", ":")
    if not MAC_RE.match(mac) or mac == "00:00:00:00:00:00":
        raise ValueError(f"Ungültige Bluetooth-Adresse: {value!r}")
    return mac


def _u16(payload):
    payload = bytes(payload)
    if len(payload) != 2:
        return None
    return int.from_bytes(payload, "little")


def decode_measurement(kind, payload):
    """Rohwert/10 − 273 °C bzw. Rohwert/10 V. Unplausibel → None."""
    raw = _u16(payload)
    if raw is None or raw in (0, 0xFFFF):
        return None
    if kind == "room_temperature":
        value = round(raw / 10 - 273, 1)
        return value if -40 <= value <= 85 else None
    if kind == "water_temperature":
        value = round(raw / 10 - 273, 1)
        return value if 0 <= value <= 100 else None
    if kind == "voltage":
        value = round(raw / 10, 1)
        return value if 0 < value <= 40 else None
    raise ValueError(f"Unbekannter Messwert {kind}")


def decode_target(payload):
    """(°C + 273) × 10; 0 = Heizung aus. Liefert (Text, Wert oder None)."""
    raw = _u16(payload)
    if raw is None:
        return "unbekannt (Länge)", None
    if raw == 0:
        return "aus", None
    value = raw / 10 - 273
    if 5 <= value <= 30 and value.is_integer():
        return f"{int(value)} °C", int(value)
    return f"unbekannt (Rohwert {raw})", None


def decode_choice(payload, choices):
    payload = bytes(payload)
    if len(payload) not in (1, 2):
        return "unbekannt (Länge)"
    raw = int.from_bytes(payload, "little")
    return choices.get(raw, f"unbekannt (Rohwert {raw})")


def decode_fault(payload):
    """Byte 0: 1 = Warnung, 2 = Störung; Rest ASCII-Code. Leer → None."""
    raw = bytes(payload).rstrip(b"\0")
    if not raw:
        return None
    severity = {1: "Warnung", 2: "Störung"}.get(raw[0], f"unbekannt ({raw[0]})")
    text = raw[1:].decode("latin-1")
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in text):
        return {"severity": severity, "code": None, "raw": raw.hex()}
    return {"severity": severity, "code": text or "ohne Code", "raw": raw.hex()}


def device_path(adapter_path, mac):
    return f"{adapter_path}/dev_{mac.replace(':', '_')}"


def mac_from_path(path):
    if "/dev_" not in path:
        return None
    return path.rsplit("/dev_", 1)[1].split("/", 1)[0].replace("_", ":")


def select_adapter(objects, wanted=None):
    """Adapter über MAC oder hciN wählen; ohne Angabe nur, wenn genau einer da ist."""
    adapters = {p: i["org.bluez.Adapter1"] for p, i in objects.items() if "org.bluez.Adapter1" in i}
    if wanted:
        w = wanted.strip()
        for path, props in adapters.items():
            if path.rsplit("/", 1)[-1] == w or str(props.get("Address", "")).upper() == w.upper():
                return path
        raise RuntimeError(f"Adapter {wanted} nicht in BlueZ gefunden (vorhanden: {', '.join(sorted(adapters)) or '-'})")
    if len(adapters) != 1:
        raise RuntimeError(f"{len(adapters)} Adapter in BlueZ; bitte --adapter <MAC> angeben")
    return next(iter(adapters))


def adapter_report(objects, adapter_path):
    """Fähigkeiten des Adapters; 'ok' nur, wenn Werbung und GATT-Server gehen."""
    ifaces = objects.get(adapter_path, {})
    props = ifaces.get("org.bluez.Adapter1", {})
    adv = ifaces.get("org.bluez.LEAdvertisingManager1")
    report = {
        "path": adapter_path,
        "address": props.get("Address"),
        "powered": bool(props.get("Powered")),
        "pairable": props.get("Pairable"),
        "discoverable": props.get("Discoverable"),
        "roles": list(props.get("Roles", [])),
        "gatt_manager": "org.bluez.GattManager1" in ifaces,
        "advertising_manager": adv is not None,
        "adv_active": (adv or {}).get("ActiveInstances"),
        "adv_supported": (adv or {}).get("SupportedInstances"),
    }
    problems = []
    if not report["powered"]:
        problems.append("Adapter ist ausgeschaltet")
    if not report["gatt_manager"]:
        problems.append("kein GattManager1 (GATT-Server)")
    if not report["advertising_manager"]:
        problems.append("kein LEAdvertisingManager1 (Werbung)")
    elif report["adv_active"] is not None and report["adv_supported"] is not None \
            and report["adv_active"] >= report["adv_supported"]:
        problems.append("alle Werbeplätze belegt")
    if report["roles"] and "peripheral" not in report["roles"]:
        problems.append("Rolle 'peripheral' fehlt")
    report["problems"] = problems
    report["ok"] = not problems
    return report


def known_devices(objects, adapter_path):
    out = []
    for path, ifaces in objects.items():
        dev = ifaces.get("org.bluez.Device1")
        if not dev or dev.get("Adapter") != adapter_path:
            continue
        if dev.get("Paired") or dev.get("Connected") or dev.get("Bonded"):
            out.append({k: dev.get(k) for k in ("Address", "AddressType", "Name", "Paired", "Bonded",
                                               "Trusted", "Connected")})
    return sorted(out, key=lambda d: str(d.get("Address")))


def gatt_inventory(objects, dev_path):
    """Alle Dienste/Characteristics unter dev_path; Dienst-UUID je Characteristic aufgelöst."""
    services = {p: i["org.bluez.GattService1"].get("UUID", "").lower()
                for p, i in objects.items()
                if p.startswith(dev_path + "/") and "org.bluez.GattService1" in i}
    chars = []
    for p, i in objects.items():
        c = i.get("org.bluez.GattCharacteristic1")
        if not c or not p.startswith(dev_path + "/"):
            continue
        chars.append({"path": p, "uuid": c.get("UUID", "").lower(), "service_path": c.get("Service"),
                      "service": services.get(c.get("Service"), "?"), "flags": list(c.get("Flags", []))})
    chars.sort(key=lambda c: c["path"])
    return services, chars


def is_inet_box(services):
    return HEATER_SERVICE in services.values() or MEASUREMENT_SERVICE in services.values()


def plan_reads(chars):
    """Ordnet bekannte Characteristics zu. Eindeutigkeit wird verlangt, sonst 'mehrdeutig'."""
    plan, issues = {}, []

    def pick(name, uuid, service_uuid):
        hits = [c for c in chars if c["uuid"] == uuid and c["service"] == service_uuid and "read" in c["flags"]]
        if len(hits) == 1:
            plan[name] = hits[0]["path"]
        elif len(hits) > 1:
            issues.append(f"{name}: mehrdeutig ({len(hits)} Treffer)")

    for name, uuid in MEASUREMENTS.items():
        pick(name, uuid, MEASUREMENT_SERVICE)
    for name, uuid in SETTINGS.items():
        pick(name, uuid, HEATER_SERVICE)
    for source, service_uuid in FAULT_SERVICES.items():
        pick("fault_" + source, FAULT_CHARACTERISTIC, service_uuid)
    return plan, issues


def decode_values(raw):
    """raw: {name: bytes|None} → lesbare Werte."""
    out = {}
    for name, payload in raw.items():
        if payload is None:
            out[name] = None
        elif name in MEASUREMENTS:
            out[name] = decode_measurement(name, payload)
        elif name == "target_temperature":
            out[name] = decode_target(payload)[0]
        elif name == "fan":
            out[name] = decode_choice(payload, FANS)
        elif name == "water_mode":
            out[name] = decode_choice(payload, WATER_MODES)
        elif name.startswith("fault_"):
            out[name] = decode_fault(payload)
    return out


# ---------------------------------------------------------------------------
# D-Bus (dbus-fast, erst bei Bedarf importiert, damit die Tests ohne D-Bus laufen)
# ---------------------------------------------------------------------------

# Unter ROOT liegen nur GATT-Objekte: BlueZ holt sie per GetManagedObjects(ROOT), das dbus-fast
# selbst beantwortet. Werbung und Agent liegen deshalb daneben, nicht darunter.
BASE = "/de/truma_lc/inetbox_probe"
ROOT = BASE + "/app"
APP_SERVICE = ROOT + "/service0"
APP_CHAR = APP_SERVICE + "/char0"
ADV_PATH = BASE + "/advertisement0"
AGENT_PATH = BASE + "/agent"

_T0 = time.monotonic()


def log(msg):
    print(f"[{time.monotonic() - _T0:8.2f}s] {msg}", flush=True)


def _plain(v):
    from dbus_fast import Variant
    if isinstance(v, Variant):
        return _plain(v.value)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _build_exports(probe):
    """Objekte, die BlueZ bei uns abfragt: Werbung, GATT-Anwendung, Agent."""
    from dbus_fast import DBusError
    from dbus_fast.constants import PropertyAccess
    from dbus_fast.service import ServiceInterface, dbus_property, method

    class Advertisement(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.LEAdvertisement1")

        @dbus_property(access=PropertyAccess.READ)
        def Type(self) -> "s":
            return "peripheral"

        @dbus_property(access=PropertyAccess.READ)
        def ServiceUUIDs(self) -> "as":
            return [ADVERTISED_UUID]

        @dbus_property(access=PropertyAccess.READ)
        def LocalName(self) -> "s":
            return probe.name

        @dbus_property(access=PropertyAccess.READ)
        def Discoverable(self) -> "b":
            return True

        @method()
        def Release(self):
            log("BlueZ hat die Werbung freigegeben")

    class GattService(ServiceInterface):
        def __init__(self):
            super().__init__("org.bluez.GattService1")

        @dbus_property(access=PropertyAccess.READ)
        def UUID(self) -> "s":
            return PHONE_SERVICE

        @dbus_property(access=PropertyAccess.READ)
        def Primary(self) -> "b":
            return True

    class GattCharacteristic(ServiceInterface):
        """App-Dienst. Die Box abonniert ihn; Inhalte sind unbekannt, daher keine Daten."""

        def __init__(self):
            super().__init__("org.bluez.GattCharacteristic1")
            self.notifying = False

        @dbus_property(access=PropertyAccess.READ)
        def UUID(self) -> "s":
            return PHONE_CHARACTERISTIC

        @dbus_property(access=PropertyAccess.READ)
        def Service(self) -> "o":
            return APP_SERVICE

        @dbus_property(access=PropertyAccess.READ)
        def Flags(self) -> "as":
            return ["read", "notify"]

        @dbus_property(access=PropertyAccess.READ)
        def Notifying(self) -> "b":
            return self.notifying

        @method()
        def ReadValue(self, options: "a{sv}") -> "ay":
            log(f"Gegenstelle {mac_from_path(str(_plain(options).get('device', '')))} liest den App-Dienst; "
                "Inhalt unbekannt, abgelehnt")
            raise DBusError("org.bluez.Error.NotSupported", "Inhalt unbekannt")

        @method()
        def StartNotify(self):
            self.notifying = True
            self.emit_properties_changed({"Notifying": True})
            log("Box hat den App-Dienst abonniert")

        @method()
        def StopNotify(self):
            self.notifying = False
            self.emit_properties_changed({"Notifying": False})

    class Agent(ServiceInterface):
        """NoInputNoOutput. Akzeptiert nur im Kopplungsfenster und nur die Box (falls bekannt)."""

        def __init__(self):
            super().__init__("org.bluez.Agent1")

        def _check(self, device, what):
            mac = mac_from_path(device)
            if not probe.pair_window_open():
                log(f"Agent: {what} von {mac} abgelehnt (kein Kopplungsfenster)")
                raise DBusError("org.bluez.Error.Rejected", "Kein Kopplungsfenster")
            if probe.box and mac != probe.box:
                log(f"Agent: {what} von {mac} abgelehnt (nicht die Box {probe.box})")
                raise DBusError("org.bluez.Error.Rejected", "Nicht die konfigurierte Box")
            log(f"Agent: {what} von {mac} angenommen")

        @method()
        def Release(self):
            log("Agent von BlueZ freigegeben")

        @method()
        def Cancel(self):
            log("Agent: Kopplung abgebrochen (Cancel)")

        @method()
        def RequestAuthorization(self, device: "o"):
            self._check(device, "Kopplung (Just Works)")

        @method()
        def AuthorizeService(self, device: "o", uuid: "s"):
            self._check(device, f"Dienst {uuid}")

        @method()
        def RequestConfirmation(self, device: "o", passkey: "u"):
            log(f"Agent: Zahlenvergleich ({passkey:06d}) von {mac_from_path(device)} abgelehnt (nicht unterstützt)")
            raise DBusError("org.bluez.Error.Rejected", "Zahlenvergleich nicht unterstützt")

        @method()
        def RequestPinCode(self, device: "o") -> "s":
            log(f"Agent: PIN-Anfrage von {mac_from_path(device)} abgelehnt")
            raise DBusError("org.bluez.Error.Rejected", "PIN nicht unterstützt")

        @method()
        def RequestPasskey(self, device: "o") -> "u":
            log(f"Agent: Passkey-Anfrage von {mac_from_path(device)} abgelehnt")
            raise DBusError("org.bluez.Error.Rejected", "Passkey nicht unterstützt")

    return {APP_SERVICE: GattService(), APP_CHAR: GattCharacteristic(),
            ADV_PATH: Advertisement(), AGENT_PATH: Agent()}


class Probe:
    def __init__(self, args):
        self.args = args
        self.box = normalize_mac(args.box) if getattr(args, "box", None) else None
        self.name = getattr(args, "name", "Truma VE")
        self.bus = None
        self.adapter = None
        self.pair_until = 0.0
        self.original_pairable = None
        self.registered_app = self.registered_adv = self.registered_agent = False
        self.exported = False
        self.candidate = None  # Gerätepfad, der sich im Fenster verbunden hat
        self.changed = asyncio.Event()
        self.events = []

    def pair_window_open(self):
        return time.monotonic() < self.pair_until

    # --- D-Bus-Hilfen ------------------------------------------------------
    async def call(self, path, interface, member, signature="", body=None, timeout=20, dest="org.bluez"):
        from dbus_fast import DBusError, Message, MessageType
        reply = await asyncio.wait_for(self.bus.call(Message(
            destination=dest, path=path, interface=interface, member=member,
            signature=signature, body=body or [])), timeout)
        if reply.message_type == MessageType.ERROR:
            raise DBusError(reply.error_name, str(reply.body[0]) if reply.body else member)
        return reply.body

    async def objects(self):
        return _plain((await self.call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"))[0])

    async def set_prop(self, path, iface, name, sig, value):
        from dbus_fast import Variant
        await self.call(path, "org.freedesktop.DBus.Properties", "Set", "ssv", [iface, name, Variant(sig, value)])

    def _device_update(self, path, props, added=False):
        """Gemeinsame Auswertung für PropertiesChanged und InterfacesAdded eines Device1."""
        if not self.adapter or not path.startswith(self.adapter + "/dev_") or path.count("/") != 4:
            return
        mac = mac_from_path(path)
        changes = {k: v for k, v in props.items()
                   if k in ("Connected", "Paired", "Bonded", "ServicesResolved", "Trusted", "Name")}
        if added:
            log(f"{mac}: neu in BlueZ {changes}")
        elif changes:
            log(f"{mac}: {changes}")
        if changes:
            self.events.append({"t": round(time.monotonic() - _T0, 2), "mac": mac, "added": added, **changes})
        if changes.get("Connected") and self.candidate is None and self.pair_window_open() \
                and (self.box is None or mac == self.box):
            self.candidate = path
            log(f"{mac}: als Box-Kandidat übernommen")
        self.changed.set()

    def _on_message(self, msg):
        from dbus_fast import MessageType
        if msg.message_type != MessageType.SIGNAL or not msg.body:
            return
        if msg.member == "PropertiesChanged" and msg.body[0] == "org.bluez.Device1" and msg.path:
            self._device_update(msg.path, {k: _plain(v) for k, v in msg.body[1].items()})
        elif msg.member == "InterfacesAdded" and "org.bluez.Device1" in msg.body[1]:
            # Pfad des Signals ist "/", der Gerätepfad steht im ersten Argument
            self._device_update(msg.body[0], _plain(msg.body[1]["org.bluez.Device1"]), added=True)

    async def connect(self):
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self.bus.add_message_handler(self._on_message)
        await self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s",
                        ["type='signal',sender='org.bluez'"], dest="org.freedesktop.DBus")
        objs = await self.objects()
        self.adapter = select_adapter(objs, getattr(self.args, "adapter", None))
        return objs

    # --- Schritte ----------------------------------------------------------
    async def register(self):
        for path, obj in _build_exports(self).items():
            self.bus.export(path, obj)
        self.exported = True
        await self.call(self.adapter, "org.bluez.GattManager1", "RegisterApplication", "oa{sv}", [ROOT, {}])
        self.registered_app = True
        log("GATT-Dienst (App-Dienst) registriert")
        await self.call(self.adapter, "org.bluez.LEAdvertisingManager1", "RegisterAdvertisement",
                        "oa{sv}", [ADV_PATH, {}])
        self.registered_adv = True
        log(f"Werbung aktiv (UUID {ADVERTISED_UUID}, Name {self.name!r})")

    async def open_pair_window(self, seconds):
        props = _plain((await self.call(self.adapter, "org.freedesktop.DBus.Properties", "GetAll", "s",
                                        ["org.bluez.Adapter1"]))[0])
        self.original_pairable = bool(props.get("Pairable"))
        await self.call("/org/bluez", "org.bluez.AgentManager1", "RegisterAgent", "os",
                        [AGENT_PATH, "NoInputNoOutput"])
        self.registered_agent = True
        await self.call("/org/bluez", "org.bluez.AgentManager1", "RequestDefaultAgent", "o", [AGENT_PATH])
        if not self.original_pairable:
            await self.set_prop(self.adapter, "org.bluez.Adapter1", "Pairable", "b", True)
        self.pair_until = time.monotonic() + seconds
        log(f"Kopplungsfenster offen für {seconds} s. JETZT die Bluetooth-Taste an der iNet Box drücken.")

    async def close_pair_window(self):
        self.pair_until = 0.0
        if self.original_pairable is False:
            try:
                await self.set_prop(self.adapter, "org.bluez.Adapter1", "Pairable", "b", False)
            except Exception as exc:  # noqa: BLE001
                log(f"Pairable zurücksetzen fehlgeschlagen: {exc}")
        if self.registered_agent:
            try:
                await self.call("/org/bluez", "org.bluez.AgentManager1", "UnregisterAgent", "o", [AGENT_PATH])
            except Exception as exc:  # noqa: BLE001
                log(f"Agent abmelden fehlgeschlagen: {exc}")
            self.registered_agent = False
            log("Kopplungsfenster geschlossen, Agent abgemeldet")

    async def device_props(self, path):
        try:
            return _plain((await self.call(path, "org.freedesktop.DBus.Properties", "GetAll", "s",
                                           ["org.bluez.Device1"]))[0])
        except Exception:  # noqa: BLE001
            return {}

    async def wait_for_box(self, timeout, need_paired):
        """Wartet, bis die Box verbunden, Dienste aufgelöst und (falls verlangt) gekoppelt ist."""
        deadline = time.monotonic() + timeout
        resolved_hint_at = None
        hinted = False
        while time.monotonic() < deadline:
            path = device_path(self.adapter, self.box) if self.box else self.candidate
            if path:
                p = await self.device_props(path)
                paired = p.get("Paired") or p.get("Bonded")
                if p.get("Connected") and p.get("ServicesResolved") and (paired or not need_paired):
                    return path, p
                if p.get("Connected") and paired and not p.get("ServicesResolved"):
                    resolved_hint_at = resolved_hint_at or time.monotonic()
                    if not hinted and time.monotonic() - resolved_hint_at > 15:
                        hinted = True
                        log("Box verbunden und gekoppelt, aber BlueZ löst ihre Dienste nicht auf. Auf Venus OS "
                            "liegt das an `ReverseServiceDiscovery = false` in /etc/bluetooth/ble.conf: BlueZ "
                            "legt für eingehende Verbindungen dann keinen GATT-Client an.")
                else:
                    resolved_hint_at = None
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), min(2.0, max(0.1, deadline - time.monotonic())))
            except asyncio.TimeoutError:
                pass
        return None, None

    async def read_char(self, path):
        body = await self.call(path, "org.bluez.GattCharacteristic1", "ReadValue", "a{sv}", [{}], timeout=5)
        return bytes(body[0])

    async def read_all(self, plan):
        raw = {}
        for name, path in plan.items():
            try:
                raw[name] = await self.read_char(path)
            except Exception as exc:  # noqa: BLE001
                log(f"Lesen {name} fehlgeschlagen: {type(exc).__name__}: {exc}")
                raw[name] = None
        return raw

    async def cleanup(self, disconnect_path=None):
        await self.close_pair_window()
        if self.registered_adv:
            try:
                await self.call(self.adapter, "org.bluez.LEAdvertisingManager1", "UnregisterAdvertisement",
                                "o", [ADV_PATH])
                log("Werbung beendet")
            except Exception as exc:  # noqa: BLE001
                log(f"Werbung beenden fehlgeschlagen: {exc}")
            self.registered_adv = False
        if self.registered_app:
            try:
                await self.call(self.adapter, "org.bluez.GattManager1", "UnregisterApplication", "o", [ROOT])
                log("GATT-Dienst abgemeldet")
            except Exception as exc:  # noqa: BLE001
                log(f"GATT-Dienst abmelden fehlgeschlagen: {exc}")
            self.registered_app = False
        if disconnect_path:
            p = await self.device_props(disconnect_path)
            if p.get("Connected"):
                try:
                    await self.call(disconnect_path, "org.bluez.Device1", "Disconnect")
                    log("Verbindung zur Box getrennt (Truma-App kann wieder verbinden)")
                except Exception as exc:  # noqa: BLE001
                    log(f"Trennen fehlgeschlagen: {exc}")
        if self.bus:
            self.bus.disconnect()
            self.bus = None


# ---------------------------------------------------------------------------
# Befehle
# ---------------------------------------------------------------------------

def _print_adapter(rep):
    log(f"Adapter {rep['path']} ({rep['address']}): eingeschaltet={rep['powered']}, "
        f"koppelbar={rep['pairable']}, sichtbar={rep['discoverable']}, Rollen={rep['roles']}")
    log(f"  GATT-Server={rep['gatt_manager']}, Werbung={rep['advertising_manager']} "
        f"(belegt {rep['adv_active']} von {rep['adv_supported']})")
    if rep["problems"]:
        log("  PROBLEM: " + "; ".join(rep["problems"]))


async def cmd_check(args):
    probe = Probe(args)
    try:
        objs = await probe.connect()
        rep = adapter_report(objs, probe.adapter)
        _print_adapter(rep)
        devs = known_devices(objs, probe.adapter)
        log(f"Gekoppelte/verbundene Geräte an diesem Adapter: {len(devs)}")
        for d in devs:
            log(f"  {d}")
        if args.box:
            path = device_path(probe.adapter, normalize_mac(args.box))
            if path in objs:
                services, _ = gatt_inventory(objs, path)
                log(f"Box {args.box}: {objs[path].get('org.bluez.Device1', {})}; "
                    f"iNet-Box-Dienste im Cache: {is_inet_box(services)}")
            else:
                log(f"Box {args.box} ist BlueZ unbekannt (noch nie gekoppelt/gesehen)")
        log("Ergebnis: Adapter geeignet" if rep["ok"] else "Ergebnis: Adapter NICHT geeignet")
        return 0 if rep["ok"] else 2
    finally:
        if probe.bus:
            probe.bus.disconnect()


async def _session(args, pair):
    probe = Probe(args)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover
            pass
    box_path = None
    result = {"ok": False, "box": probe.box, "events": probe.events}
    try:
        objs = await probe.connect()
        rep = adapter_report(objs, probe.adapter)
        _print_adapter(rep)
        if not rep["ok"]:
            log("Abbruch: Adapter nicht geeignet")
            return 2
        if not pair:
            p = await probe.device_props(device_path(probe.adapter, probe.box))
            if not p.get("Paired"):
                log(f"Box {probe.box} ist nicht gekoppelt. Zuerst `pair` ausführen.")
                return 2
            log(f"Box {probe.box} ist gekoppelt (Trusted={p.get('Trusted')}); warte auf Verbindung der Box")
        await probe.register()
        if pair:
            await probe.open_pair_window(args.window)
        wait_s = args.window if pair else args.wait
        t_wait = time.monotonic()
        waiter = asyncio.ensure_future(probe.wait_for_box(wait_s, need_paired=True))
        stopper = asyncio.ensure_future(stop.wait())
        await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if stopper.done():
            waiter.cancel()
            log("Abgebrochen")
            return 130
        stopper.cancel()
        box_path, props = waiter.result()
        if pair:
            await probe.close_pair_window()
        if not box_path:
            cand = probe.box and device_path(probe.adapter, probe.box) or probe.candidate
            p = await probe.device_props(cand) if cand else {}
            if cand:
                result["box"] = mac_from_path(cand)
            log(f"Keine nutzbare Verbindung in {wait_s} s. Gegenstelle {mac_from_path(cand) if cand else '-'}: "
                f"Connected={p.get('Connected')}, ServicesResolved={p.get('ServicesResolved')}, "
                f"Paired={p.get('Paired')}, Bonded={p.get('Bonded')}")
            if p.get("Connected") and not (p.get("Paired") or p.get("Bonded")):
                log("Hinweis: Verbindung ohne Kopplung. Möglich ist das Zeitproblem beim Koppeln (R3).")
            box_path = cand
            return 1
        mac = mac_from_path(box_path)
        result["box"] = mac
        log(f"Box {mac} verbunden und gekoppelt nach {time.monotonic() - t_wait:.1f} s "
            f"(AddressType={props.get('AddressType')}, Name={props.get('Name')!r})")

        objs = await probe.objects()
        services, chars = gatt_inventory(objs, box_path)
        log(f"GATT-Tabelle: {len(services)} Dienste, {len(chars)} Characteristics")
        for c in chars:
            log(f"  {c['service']} / {c['uuid']}  {','.join(c['flags'])}")
        result["gatt"] = [{k: c[k] for k in ("service", "uuid", "flags")} for c in chars]
        if not is_inet_box(services):
            log("Diese Gegenstelle bietet keine iNet-Box-Dienste an.")
            if pair and not args.box:
                log("Sie war nicht vorgegeben: Kopplung wird wieder entfernt.")
                await probe.call(probe.adapter, "org.bluez.Adapter1", "RemoveDevice", "o", [box_path])
                box_path = None
            return 1

        if args.trust and not props.get("Trusted"):
            await probe.set_prop(box_path, "org.bluez.Device1", "Trusted", "b", True)
            log("Box in BlueZ als vertrauenswürdig markiert (nur lokal auf dem Pi)")

        plan, issues = plan_reads(chars)
        for i in issues:
            log("Hinweis: " + i)
        if args.dump:
            readable = [c for c in chars if "read" in c["flags"]]
            log(f"Rohdaten aller {len(readable)} lesbaren Characteristics:")
            dump = {}
            for c in readable:
                try:
                    v = await probe.read_char(c["path"])
                    dump[c["uuid"]] = v.hex()
                    log(f"  {c['uuid']} = {v.hex()}")
                except Exception as exc:  # noqa: BLE001
                    log(f"  {c['uuid']} nicht lesbar: {type(exc).__name__}")
            result["dump"] = dump

        hold_until = time.monotonic() + max(0, args.hold)
        readings = []
        while True:
            p = await probe.device_props(box_path)
            if not p.get("Connected"):
                log("Box hat die Verbindung getrennt")
                break
            raw = await probe.read_all(plan)
            values = decode_values(raw)
            readings.append({"t": round(time.monotonic() - _T0, 1),
                             "raw": {k: (v.hex() if v is not None else None) for k, v in raw.items()},
                             "values": values})
            log("Werte: " + json.dumps(values, ensure_ascii=False))
            if time.monotonic() >= hold_until or stop.is_set():
                break
            try:
                await asyncio.wait_for(stop.wait(), args.interval)
            except asyncio.TimeoutError:
                pass
        result["readings"] = readings
        result["ok"] = bool(readings)
        return 0 if readings else 1
    finally:
        if probe.bus:
            await probe.cleanup(disconnect_path=None if getattr(args, "stay", False) else box_path)
        if getattr(args, "json", None):
            with open(args.json, "w") as fh:
                json.dump(result, fh, ensure_ascii=False, indent=2, default=str)
            log(f"Ergebnis gespeichert: {args.json}")


async def cmd_forget(args):
    probe = Probe(args)
    try:
        objs = await probe.connect()
        path = device_path(probe.adapter, probe.box)
        if path not in objs:
            log(f"{probe.box} ist BlueZ unbekannt, nichts zu tun")
            return 0
        await probe.call(probe.adapter, "org.bluez.Adapter1", "RemoveDevice", "o", [path])
        log(f"Kopplung mit {probe.box} entfernt")
        return 0
    finally:
        if probe.bus:
            probe.bus.disconnect()


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, box_required=False):
        p.add_argument("--adapter", help="MAC oder hciN des Onboard-Adapters (Standard: der einzige in BlueZ)")
        p.add_argument("--box", required=box_required, help="Bluetooth-Adresse der iNet Box")

    p = sub.add_parser("check", help="Adapter und bekannte Geräte prüfen (ändert nichts)")
    common(p)

    for name, is_pair in (("pair", True), ("read", False)):
        p = sub.add_parser(name, help="koppeln und lesen" if is_pair else "gekoppelte Box lesen")
        common(p, box_required=not is_pair)
        if is_pair:
            p.add_argument("--window", type=int, default=180, help="Kopplungsfenster in s (Standard 180)")
        else:
            p.add_argument("--wait", type=int, default=120, help="Wartezeit auf die Box in s (Standard 120)")
        p.add_argument("--hold", type=int, default=0, help="Verbindung N s halten und wiederholt lesen")
        p.add_argument("--interval", type=int, default=30, help="Leseabstand bei --hold in s")
        p.add_argument("--dump", action="store_true", help="zusätzlich alle lesbaren Characteristics roh lesen")
        p.add_argument("--no-trust", dest="trust", action="store_false",
                       help="Box nicht als Trusted markieren (Standard: markieren)")
        p.add_argument("--stay", action="store_true", help="am Ende nicht aktiv trennen")
        p.add_argument("--name", default="Truma VE", help=f"Name in der Werbung (max. {ADV_MAX_NAME} Zeichen)")
        p.add_argument("--json", help="Ergebnis zusätzlich als JSON-Datei speichern")

    p = sub.add_parser("forget", help="Kopplung mit der Box entfernen (Rückbau)")
    common(p, box_required=True)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    if getattr(args, "box", None):
        try:
            args.box = normalize_mac(args.box)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
    if len(getattr(args, "name", "") or "") > ADV_MAX_NAME:
        print(f"--name darf höchstens {ADV_MAX_NAME} Zeichen haben (31-Byte-Grenze der Werbung)", file=sys.stderr)
        return 2
    try:
        import dbus_fast  # noqa: F401
    except ImportError:
        print("dbus_fast fehlt (auf Venus OS ab v3.85 vorhanden)", file=sys.stderr)
        return 2
    if args.cmd == "check":
        coro = cmd_check(args)
    elif args.cmd == "pair":
        coro = _session(args, pair=True)
    elif args.cmd == "read":
        coro = _session(args, pair=False)
    else:
        coro = cmd_forget(args)
    try:
        return asyncio.run(coro)
    except Exception as exc:  # noqa: BLE001
        log(f"Fehler: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

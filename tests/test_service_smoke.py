"""Smoke-Test des Venus-Dienstes mit gefälschten dbus/GLib/vedbus-Modulen.

Prüft die Verdrahtung UDP-Eingang -> Tankdienst -> Zustandsdatei, ohne
Venus OS. (Echte D-Bus-/BlueZ-Interaktion ist damit NICHT getestet.)
"""

import json
import socket
import sys
import time
import types

from truma_lc.ingest_udp import sign


class FakeVeDbusService(dict):
    instances = []

    def __init__(self, name, bus=None, register=True):
        super().__init__()
        self.name = name
        FakeVeDbusService.instances.append(self)

    def add_path(self, path, value, writeable=False, **_):
        self[path] = value

    def register(self):
        pass


def _install_fakes(monkeypatch):
    dbus = types.ModuleType("dbus")
    dbus.SystemBus = lambda private=False: object()
    dbus.Boolean = bool
    mainloop = types.ModuleType("dbus.mainloop")
    glibml = types.ModuleType("dbus.mainloop.glib")
    glibml.DBusGMainLoop = lambda set_as_default=False: None
    glibml.threads_init = lambda: None
    gi = types.ModuleType("gi")
    repo = types.ModuleType("gi.repository")

    class GLib:
        IO_IN = 1
        watches = []

        @staticmethod
        def io_add_watch(fd, cond, cb):
            GLib.watches.append(cb)

        @staticmethod
        def timeout_add_seconds(_s, _cb):
            pass

        class MainLoop:
            def run(self):
                pass

    repo.GLib = GLib
    vedbus = types.ModuleType("vedbus")
    vedbus.VeDbusService = FakeVeDbusService
    for name, mod in {"dbus": dbus, "dbus.mainloop": mainloop, "dbus.mainloop.glib": glibml,
                      "gi": gi, "gi.repository": repo, "vedbus": vedbus}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return GLib


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_udp_to_tank(monkeypatch, tmp_path):
    glib = _install_fakes(monkeypatch)
    from truma_lc.config import AppConfig, BottleConfig
    from truma_lc.service import Service

    port = _free_port()
    app = AppConfig(state_path=str(tmp_path / "state.json"), udp_bind="127.0.0.1", udp_port=port,
                    udp_secret=b"k", vedbus_path="")
    app.bottles = [BottleConfig("links", "AA:BB:CC:DD:EE:FF", "Gas links", 11.0, 40, "remote")]
    svc = Service(app)
    svc.start()
    tank = FakeVeDbusService.instances[-1]
    assert tank.name == "com.victronenergy.tank.truma_lc_links"
    assert tank["/Status"] == 1

    body = json.dumps({"v": 1, "node": "gk", "boot": "x", "seq": 1, "mac": "aa:bb:cc:dd:ee:ff",
                       "dec": bytes([42, 46, 0, 77, 0xFE, 0, 0x80]).hex()}).encode()
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx.sendto(sign(b"k", body), ("127.0.0.1", port))
    time.sleep(0.1)
    glib.watches[-1]()

    assert (tank["/Level"], tank["/Truma/RemainingKg"], tank["/Temperature"]) == (42, 4.6, -2)
    assert tank["/Status"] == 0 and tank["/Truma/Source"] == "remote:gk"
    saved = json.loads((tmp_path / "state.json").read_text())
    assert saved["devices"]["AA:BB:CC:DD:EE:FF"]["last_plain"].startswith("2a2e00")

    # Neustart: gespeicherter Wert wird wieder angezeigt
    Service(app).start()
    restored = FakeVeDbusService.instances[-1]
    assert restored["/Level"] == 42 and restored["/Status"] == 0
    svc._sock.close()

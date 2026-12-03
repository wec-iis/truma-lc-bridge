"""Smoke-Test des Venus-Dienstes: simulierter Controller -> HCI-Worker -> GLib -> Tankdienst.

dbus/GLib/vedbus sind gefälscht; echte Venus- und Kernel-Interaktion ist damit
NICHT getestet.
"""

import json
import sys
import time
import types

from fake_controller import FakeLevelControl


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
    glibml = types.ModuleType("dbus.mainloop.glib")
    glibml.DBusGMainLoop = lambda set_as_default=False: None
    glibml.threads_init = lambda: None
    repo = types.ModuleType("gi.repository")

    class GLib:
        pending = []

        @staticmethod
        def idle_add(fn, *args):
            GLib.pending.append((fn, args))

        @staticmethod
        def timeout_add_seconds(_s, _cb):
            pass

    repo.GLib = GLib
    vedbus = types.ModuleType("vedbus")
    vedbus.VeDbusService = FakeVeDbusService
    for name, mod in {"dbus": dbus, "dbus.mainloop": types.ModuleType("dbus.mainloop"),
                      "dbus.mainloop.glib": glibml, "gi": types.ModuleType("gi"),
                      "gi.repository": repo, "vedbus": vedbus}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return GLib


def test_hci_to_tank(monkeypatch, tmp_path):
    glib = _install_fakes(monkeypatch)
    from truma_lc.config import AppConfig, BottleConfig
    from truma_lc.service import Service

    fake = FakeLevelControl()
    app = AppConfig(state_path=str(tmp_path / "state.json"), vedbus_path="")
    app.radio.adapter_address = "00:1A:7D:DA:71:13"
    app.radio.measure_wait_s = 0.2
    app.radio.settle_s = 0.0
    app.bottles = [BottleConfig("links", fake.address, "Gas links", 11.0, 40)]
    svc = Service(app, transport_factory=lambda: fake)
    svc.start(run_loop=False)
    tank = [x for x in FakeVeDbusService.instances if ".tank." in x.name][-1]
    temp = [x for x in FakeVeDbusService.instances if ".temperature." in x.name][-1]
    assert tank.name == "com.victronenergy.tank.truma_lc_links" and tank["/Status"] == 1

    deadline = time.time() + 10
    while not glib.pending and time.time() < deadline:
        time.sleep(0.05)
    svc.worker.stop()
    for fn, args in glib.pending:
        fn(*args)

    assert (tank["/Level"], tank["/Truma/RemainingKg"], tank["/Temperature"]) == (73, 8.1, -3)
    assert tank["/Status"] == 0 and tank["/Truma/Source"] == "hci" and tank["/Truma/Rssi"] == -67
    assert temp["/Temperature"] == -3 and tank["/GenericInput/gas/Value"] == 8.1
    saved = json.loads((tmp_path / "state.json").read_text())["devices"][fake.address]
    assert saved["password"] == fake.password.hex() and saved["last_plain"].startswith("4951")

    # Neustart: gespeicherter Wert erscheint sofort wieder
    Service(app, transport_factory=lambda: FakeLevelControl(connectable=False)).start(run_loop=False)
    restored = [x for x in FakeVeDbusService.instances if ".tank." in x.name][-1]
    assert restored["/Level"] == 73 and restored["/Status"] == 0

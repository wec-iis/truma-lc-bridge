import textwrap

import pytest

from truma_lc import config
from truma_lc.protocol import parse_plaintext
from truma_lc.venus_tank import FLUID_TYPE_LPG, TankPublisher, kg_to_m3


class FakeService(dict):
    def __init__(self, name, _path):
        super().__init__()
        self.name = name
        self.registered = False

    def add_path(self, path, value, writeable=False, **_):
        self[path] = value

    def register(self):
        self.registered = True


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_tank_paths_and_staleness():
    clk = Clock()
    pub = TankPublisher("links", 40, "Gas links", 11.0, 0.5, stale_after_s=100,
                        service_factory=FakeService, clock=clk)
    s = pub.service
    assert s.name == "com.victronenergy.tank.truma_lc_links" and s.registered
    assert s["/FluidType"] == FLUID_TYPE_LPG
    assert s["/Capacity"] == pytest.approx(0.022)  # 11 kg / 0,5 kg/L = 22 L
    assert s["/Status"] == 1 and s["/Connected"] == 0

    pub.publish(parse_plaintext(bytes([64, 70, 0, 88, 12, 0, 0xC0])), "local", -60)
    assert (s["/Level"], s["/Truma/RemainingKg"], s["/Status"], s["/Connected"]) == (64, 7.0, 0, 1)
    assert s["/Remaining"] == pytest.approx(0.014)
    clk.t = 101
    pub.refresh_status()
    assert s["/Status"] == 1 and s["/Connected"] == 0 and s["/Level"] == 64


def test_kg_to_m3():
    assert kg_to_m3(5.1, 0.51) == pytest.approx(0.01)


def test_gui_button_requests_measurement_and_shows_pending():
    calls = []
    pub = TankPublisher("x", 40, "Gas", 11.0, service_factory=CbService, on_measure_now=lambda: calls.append(1))
    sv = pub.service
    assert sv["/SwitchableOutput/measure/Settings/Type"] == 0 and sv["/SwitchableOutput/measure/Settings/ValidTypes"] == 1
    sv.write("/SwitchableOutput/measure/State", 1)   # Taster gedrückt
    sv.write("/SwitchableOutput/measure/State", 0)   # losgelassen
    assert calls == [1] and sv["/SwitchableOutput/measure/Status"] == 0x09
    sv.write("/SwitchableOutput/measure/Settings/Type", 1)  # nur momentary erlaubt
    assert sv["/SwitchableOutput/measure/Settings/Type"] == 0
    pub.publish(parse_plaintext(bytes([64, 70, 0, 88, 12, 0, 0xC0])), "hci")
    assert sv["/SwitchableOutput/measure/Status"] == 0x00


def test_measure_now_callback():
    calls = []
    pub = TankPublisher("x", 40, "Gas", 11.0, service_factory=CbService, on_measure_now=lambda: calls.append(1))
    pub.service.write("/Truma/MeasureNow", 1)
    assert calls == [1]


class CbService(FakeService):
    def add_path(self, path, value, writeable=False, onchangecallback=None, **_):
        super().add_path(path, value)
        self.setdefault("_cb", {})[path] = onchangecallback

    def write(self, path, value):
        cb = self["_cb"].get(path)
        if cb is None or cb(path, value):
            self[path] = value


def test_config_load(tmp_path):
    ini = tmp_path / "c.ini"
    ini.write_text(textwrap.dedent("""
        [general]
        lpg_density_kg_l = 0.53
        [radio]
        transport = hci
        adapter_address = 00:1a:7d:da:71:13
        scan_interval_ms = 200
        scan_window_ms = 20
        adv_log_path = /data/truma-lc/adv.jsonl
        [schedule]
        interval_s = 900
        [bottle:links]
        address = aa:bb:cc:dd:ee:ff
        bottle_kg = 5
        [bottle:rechts]
        address = 11:22:33:44:55:66
    """))
    c = config.load(str(ini))
    assert c.radio.transport == "hci" and c.radio.adapter_address == "00:1A:7D:DA:71:13"
    assert c.radio.scan_interval_ms == 200 and c.radio.adv_log_path.endswith("adv.jsonl")
    assert c.etiquette.interval_s == 900 and c.lpg_density_kg_l == 0.53
    assert [b.id for b in c.bottles] == ["links", "rechts"]
    assert c.bottles[0].address == "AA:BB:CC:DD:EE:FF" and c.bottles[1].device_instance == 41


@pytest.mark.parametrize("radio", [
    "transport = wifi",
    "transport = hci",                                              # Adapter fehlt
    "transport = bluez\nscan_interval_ms = 10\nscan_window_ms = 20",  # Fenster > Intervall
])
def test_config_rejects(tmp_path, radio):
    ini = tmp_path / "c.ini"
    ini.write_text(f"[radio]\n{radio}\n[bottle:x]\naddress=aa:bb:cc:dd:ee:ff\n")
    with pytest.raises(ValueError):
        config.load(str(ini))


@pytest.mark.parametrize("value,mode", [("auto", "auto"), ("yes", "always"), ("no", "never"), ("Always", "always")])
def test_trigger_mode_parsing(tmp_path, value, mode):
    ini = tmp_path / "c.ini"
    ini.write_text(f"[radio]\ntransport = bluez\ntrigger_measurement = {value}\n[bottle:x]\naddress=aa:bb:cc:dd:ee:ff\n")
    assert config.load(str(ini)).radio.trigger_mode == mode


@pytest.mark.parametrize("second", [
    "[bottle:b]\naddress=aa:bb:cc:dd:ee:ff\ndevice_instance=41\n",   # gleiche MAC
    "[bottle:b]\naddress=11:22:33:44:55:66\ndevice_instance=40\n",   # gleiche Instanz
])
def test_config_rejects_duplicate_bottles(tmp_path, second):
    ini = tmp_path / "c.ini"
    ini.write_text("[radio]\ntransport = bluez\n[bottle:a]\naddress=aa:bb:cc:dd:ee:ff\ndevice_instance=40\n" + second)
    with pytest.raises(ValueError):
        config.load(str(ini))


def test_switch_pane_feedback_generic_inputs():
    clk = Clock()
    answers = [True, False]
    pub = TankPublisher("x", 40, "Gas", 11.0, service_factory=CbService, clock=clk,
                        on_measure_now=lambda: answers.pop(0))
    sv = pub.service
    assert sv["/GenericInput/age/Settings/Unit"] == "min" and sv["/GenericInput/pending/Value"] == 0
    sv.write("/SwitchableOutput/measure/State", 1)        # angenommen
    assert sv["/GenericInput/pending/Value"] == 1
    pub.publish(parse_plaintext(bytes([64, 70, 0, 88, 12, 0, 0xC0])), "hci")
    assert sv["/GenericInput/pending/Value"] == 0 and sv["/GenericInput/age/Value"] == 0
    sv.write("/SwitchableOutput/measure/State", 1)        # abgelehnt (Doppeldruck)
    assert sv["/GenericInput/pending/Value"] == 0
    clk.t = 600
    pub.refresh_status()
    assert sv["/GenericInput/age/Value"] == 10


def test_kg_and_temperature_exposed():
    instances = []

    class Svc(FakeService):
        def __init__(self, name, path):
            super().__init__(name, path)
            instances.append(self)

    pub = TankPublisher("links", 40, "Gas links", 11.0, 0.51, service_factory=Svc, clock=Clock())
    tank, temp = instances
    assert temp.name == "com.victronenergy.temperature.truma_lc_links" and temp["/TemperatureType"] == 2
    assert temp["/CustomName"] == "Gas links"          # Feld-Fehler: hieß "Messung angefordert"
    assert tank["/CustomName"] == "Gas links" and tank["/GenericInput/gas/Settings/Decimals"] == 1
    assert tank["/GenericInput/gas/Settings/Unit"] == "kg"
    assert tank["/GenericInput/temp/Settings/Unit"] == "/Temperature"
    pub.publish(parse_plaintext(bytes([20, 22, 0, 38, 0xFE, 0, 0xC0])), "hci")
    assert tank["/GenericInput/gas/Value"] == 2.2 and tank["/GenericInput/temp/Value"] == -2
    assert temp["/Temperature"] == -2 and temp["/Connected"] == 1
    assert round(tank["/Remaining"] * 1000, 1) == 4.3 and round(tank["/Capacity"] * 1000, 1) == 21.6


def test_temperature_service_can_be_disabled():
    instances = []

    class Svc(FakeService):
        def __init__(self, name, path):
            super().__init__(name, path)
            instances.append(self)

    TankPublisher("x", 40, "Gas", 11.0, service_factory=Svc, temperature_service=False)
    assert len(instances) == 1


def test_staleness_follows_planned_measurement_plus_grace():
    """Feld 2026-12: bei adaptivem Intervall (> 90 min) verschwand die Anzeige."""
    clk = Clock()
    clk.t = 0.0
    due = {"t": None}
    pub = TankPublisher("x", 40, "Gas", 11.0, stale_after_s=5400, service_factory=FakeService,
                        clock=clk, due_at=lambda: due["t"], stale_grace_s=1800,
                        stale_fallback_s=10800 * 1.2 + 1800)
    s = pub.service
    pub.publish(parse_plaintext(bytes([64, 70, 0, 88, 12, 0, 0xC0])), "hci")
    due["t"] = 10800.0                     # nächste Messung in 3 h geplant
    clk.t = 10800 + 1800                   # fällig + Reserve: noch gültig
    pub.refresh_status()
    assert s["/Status"] == 0 and s["/Connected"] == 1
    clk.t = 10800 + 1801                   # Messung ausgeblieben
    pub.refresh_status()
    assert s["/Status"] == 1 and s["/Connected"] == 0 and s["/Level"] == 64


def test_staleness_fallback_without_due_time_and_minimum():
    clk = Clock()
    clk.t = 0.0
    pub = TankPublisher("x", 40, "Gas", 11.0, stale_after_s=5400, service_factory=FakeService,
                        clock=clk, due_at=lambda: None, stale_fallback_s=14760)
    s = pub.service
    pub.publish(parse_plaintext(bytes([64, 70, 0, 88, 12, 0, 0xC0])), "local", age_s=600)
    clk.t = 14760 - 600
    pub.refresh_status()
    assert s["/Status"] == 0
    clk.t = 14761 - 600
    pub.refresh_status()
    assert s["/Status"] == 1
    # Fälligkeit liegt vor dem Wert (alter Plan) -> zählt nicht, Rückfall greift
    pub2 = TankPublisher("y", 41, "Gas", 11.0, stale_after_s=5400, service_factory=FakeService,
                         clock=clk, due_at=lambda: 0.0, stale_fallback_s=0)
    pub2.publish(parse_plaintext(bytes([64, 70, 0, 88, 12, 0, 0xC0])), "hci")
    clk.t += 5400
    pub2.refresh_status()
    assert pub2.service["/Status"] == 0    # Mindestalter stale_after_s
    clk.t += 1
    pub2.refresh_status()
    assert pub2.service["/Status"] == 1

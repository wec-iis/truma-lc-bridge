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


def test_config_load(tmp_path):
    ini = tmp_path / "c.ini"
    ini.write_text(textwrap.dedent("""
        [general]
        lpg_density_kg_l = 0.53
        [remote]
        port = 19000
        secret = abc
        [local]
        enabled = yes
        interval_s = 900
        [bottle:links]
        address = aa:bb:cc:dd:ee:ff
        bottle_kg = 5
        transport = auto
        [bottle:rechts]
        address = 11:22:33:44:55:66
        transport = remote
    """))
    c = config.load(str(ini))
    assert c.udp_port == 19000 and c.udp_secret == b"abc" and c.local_enabled
    assert c.etiquette.interval_s == 900 and c.lpg_density_kg_l == 0.53
    assert [b.id for b in c.bottles] == ["links", "rechts"]
    assert c.bottles[0].address == "AA:BB:CC:DD:EE:FF" and c.bottles[1].device_instance == 41


def test_config_rejects_bad_transport(tmp_path):
    ini = tmp_path / "c.ini"
    ini.write_text("[bottle:x]\naddress=aa:bb:cc:dd:ee:ff\ntransport=wifi\n")
    with pytest.raises(ValueError):
        config.load(str(ini))

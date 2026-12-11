"""Tests für tools/inetbox_probe.py: reine Dekodierung und Zuordnung (ohne D-Bus)."""
import importlib.util
import os

import pytest

_PATH = os.path.join(os.path.dirname(__file__), "..", "tools", "inetbox_probe.py")
_spec = importlib.util.spec_from_file_location("inetbox_probe", _PATH)
ip = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ip)

ADAPTER = "/org/bluez/hci0"
BOX = "AA:BB:CC:DD:EE:01"
DEV = ip.device_path(ADAPTER, BOX)


def test_measurements_examples_from_protocol_md():
    # Rechenbeispiele aus PROTOCOL.md der Vorlage
    assert ip.decode_measurement("room_temperature", bytes.fromhex("bc0b")) == 27.4
    assert ip.decode_measurement("water_temperature", bytes.fromhex("340d")) == 65.0
    assert ip.decode_measurement("voltage", bytes.fromhex("8600")) == 13.4


@pytest.mark.parametrize("payload", [b"", b"\x00", b"\x00\x00", b"\xff\xff", b"\x01\x02\x03"])
def test_measurements_invalid(payload):
    assert ip.decode_measurement("room_temperature", payload) is None


def test_measurement_out_of_range():
    # 1000/10 - 273 = -173 °C → unplausibel
    assert ip.decode_measurement("room_temperature", (1000).to_bytes(2, "little")) is None
    assert ip.decode_measurement("voltage", (500).to_bytes(2, "little")) is None


def test_target():
    assert ip.decode_target(b"\x00\x00") == ("aus", None)
    assert ip.decode_target(((19 + 273) * 10).to_bytes(2, "little")) == ("19 °C", 19)
    assert ip.decode_target(((40 + 273) * 10).to_bytes(2, "little"))[1] is None
    assert ip.decode_target(b"\x01")[1] is None


def test_choices():
    assert ip.decode_choice(b"\x01", ip.FANS) == "Eco"
    assert ip.decode_choice(b"\x0a\x00", ip.FANS) == "High"
    assert ip.decode_choice((4730).to_bytes(2, "little"), ip.WATER_MODES) == "Boost"
    assert ip.decode_choice(b"\x07", ip.FANS).startswith("unbekannt")
    assert ip.decode_choice(b"", ip.FANS).startswith("unbekannt")


def test_fault():
    assert ip.decode_fault(b"\x00\x00\x00") is None
    assert ip.decode_fault(b"\x01W17H\x00\x00") == {"severity": "Warnung", "code": "W17H", "raw": "0157313748"}
    assert ip.decode_fault(b"\x02E\x01")["code"] is None


def test_normalize_mac():
    assert ip.normalize_mac("aa-bb-cc-dd-ee-01") == BOX
    for bad in ("", "00:00:00:00:00:00", "AA:BB", "zz:bb:cc:dd:ee:ff"):
        with pytest.raises(ValueError):
            ip.normalize_mac(bad)


def test_paths():
    assert DEV == "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01"
    assert ip.mac_from_path(DEV + "/service0010/char0011") == BOX
    assert ip.mac_from_path(ADAPTER) is None


def _adapter(addr="DC:A6:32:80:93:FA", **extra):
    ifaces = {"org.bluez.Adapter1": {"Address": addr, "Powered": True, "Roles": ["central", "peripheral"]},
              "org.bluez.GattManager1": {},
              "org.bluez.LEAdvertisingManager1": {"ActiveInstances": 1, "SupportedInstances": 4}}
    ifaces.update(extra)
    return ifaces


def test_select_adapter():
    objs = {ADAPTER: _adapter()}
    assert ip.select_adapter(objs) == ADAPTER
    assert ip.select_adapter(objs, "dc:a6:32:80:93:fa") == ADAPTER
    assert ip.select_adapter(objs, "hci0") == ADAPTER
    with pytest.raises(RuntimeError):
        ip.select_adapter(objs, "hci1")
    with pytest.raises(RuntimeError):
        ip.select_adapter({ADAPTER: _adapter(), "/org/bluez/hci1": _adapter("00:1A:7D:DA:71:13")})


def test_adapter_report_matches_venus_pi():
    # Werte aus `bluetoothctl show` auf dem Venus-Pi (2026-12-11)
    rep = ip.adapter_report({ADAPTER: _adapter()}, ADAPTER)
    assert rep["ok"], rep["problems"]


def test_adapter_report_problems():
    objs = {ADAPTER: _adapter()}
    del objs[ADAPTER]["org.bluez.LEAdvertisingManager1"]
    assert "kein LEAdvertisingManager1 (Werbung)" in ip.adapter_report(objs, ADAPTER)["problems"]
    objs = {ADAPTER: _adapter()}
    objs[ADAPTER]["org.bluez.LEAdvertisingManager1"]["ActiveInstances"] = 4
    assert "alle Werbeplätze belegt" in ip.adapter_report(objs, ADAPTER)["problems"]
    objs = {ADAPTER: _adapter()}
    objs[ADAPTER]["org.bluez.Adapter1"]["Roles"] = ["central"]
    assert not ip.adapter_report(objs, ADAPTER)["ok"]


def _box_objects(extra_heater=False):
    objs = {ADAPTER: _adapter(),
            DEV: {"org.bluez.Device1": {"Address": BOX, "Adapter": ADAPTER, "Paired": True, "Connected": True}}}
    s_meas, s_heat, s_panel = DEV + "/service0010", DEV + "/service0020", DEV + "/service0030"
    objs[s_meas] = {"org.bluez.GattService1": {"UUID": ip.MEASUREMENT_SERVICE.upper()}}
    objs[s_heat] = {"org.bluez.GattService1": {"UUID": ip.HEATER_SERVICE}}
    objs[s_panel] = {"org.bluez.GattService1": {"UUID": ip.FAULT_SERVICES["panel"]}}
    n = 0

    def char(service, uuid, flags=("read",)):
        nonlocal n
        n += 1
        objs[f"{service}/char{n:04x}"] = {"org.bluez.GattCharacteristic1": {
            "UUID": uuid, "Service": service, "Flags": list(flags)}}

    for uuid in ip.MEASUREMENTS.values():
        char(s_meas, uuid)
    for uuid in ip.SETTINGS.values():
        char(s_heat, uuid, ("read", "write"))
    if extra_heater:
        char(s_heat, ip.SETTINGS["fan"], ("read",))
    char(s_heat, ip.FAULT_CHARACTERISTIC)
    char(s_panel, ip.FAULT_CHARACTERISTIC)
    char(s_meas, "00000099-0003-0001-0000-0000fe088214", ("notify",))
    return objs


def test_inventory_and_plan():
    services, chars = ip.gatt_inventory(_box_objects(), DEV)
    assert ip.is_inet_box(services)
    plan, issues = ip.plan_reads(chars)
    assert not issues
    assert set(plan) == set(ip.MEASUREMENTS) | set(ip.SETTINGS) | {"fault_heater", "fault_panel"}


def test_plan_rejects_ambiguous():
    _, chars = ip.gatt_inventory(_box_objects(extra_heater=True), DEV)
    plan, issues = ip.plan_reads(chars)
    assert "fan" not in plan and any("fan" in i for i in issues)


def test_not_a_box():
    objs = {DEV + "/service0001": {"org.bluez.GattService1": {"UUID": "0000180a-0000-1000-8000-00805f9b34fb"}}}
    services, _ = ip.gatt_inventory(objs, DEV)
    assert not ip.is_inet_box(services)


def test_known_devices():
    objs = _box_objects()
    objs["/org/bluez/hci0/dev_11_22_33_44_55_66"] = {"org.bluez.Device1": {
        "Address": "11:22:33:44:55:66", "Adapter": ADAPTER, "Paired": False, "Connected": False}}
    assert [d["Address"] for d in ip.known_devices(objs, ADAPTER)] == [BOX]


def test_decode_values():
    raw = {"room_temperature": bytes.fromhex("bc0b"), "target_temperature": b"\x00\x00",
           "fan": b"\x01", "water_mode": None, "fault_heater": b"\x00"}
    assert ip.decode_values(raw) == {"room_temperature": 27.4, "target_temperature": "aus",
                                     "fan": "Eco", "water_mode": None, "fault_heater": None}


def test_cli_rejects_long_name_and_bad_mac(capsys):
    assert ip.main(["pair", "--name", "VielZuLang"]) == 2
    assert ip.main(["read", "--box", "nope"]) == 2


def test_no_write_calls_in_source():
    # Grundregel des Werkzeugs: nie auf die Box schreiben
    src = open(_PATH, encoding="utf-8").read()
    assert '"WriteValue"' not in src and "'WriteValue'" not in src
    assert '"StartNotify")' not in src

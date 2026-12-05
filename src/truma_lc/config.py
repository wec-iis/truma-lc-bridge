"""INI-Konfiguration (configparser = Standardbibliothek, läuft auf jedem Venus OS)."""

from __future__ import annotations

import configparser
from dataclasses import dataclass, field
from typing import Optional

from .etiquette import EtiquetteConfig


@dataclass
class BottleConfig:
    id: str
    address: str
    name: str
    bottle_kg: float
    device_instance: int


@dataclass
class RadioConfig:
    # "hci"   = eigener USB-Dongle exklusiv per HCI User Channel (empfohlen)
    # "bluez" = gemeinsam genutzter Adapter über bluetoothd (Fallback)
    transport: str = "hci"
    adapter_address: Optional[str] = None
    adapter_index: Optional[int] = None
    allow_non_usb: bool = False
    scan_interval_ms: float = 100.0
    scan_window_ms: float = 30.0
    connect_timeout_s: float = 10.0
    conn_interval_max_ms: float = 30.0
    conn_param_policy: str = "keep"
    connect_interval_ms: tuple = (100.0, 200.0)
    trigger_mode: str = "auto"              # always | never | auto
    trigger_min_interval_s: float = 21600.0
    measure_wait_s: float = 3.0
    adv_log_path: Optional[str] = None
    settle_s: float = 6.0
    settle_max_s: float = 40.0
    phase_lock: bool = True
    scan_watchdog_s: float = 120.0


@dataclass
class AppConfig:
    state_path: str = "/data/truma-lc/state.json"
    lpg_density_kg_l: float = 0.51
    stale_after_s: float = 5400.0
    stale_grace_s: float = 1800.0
    temperature_service: bool = True
    vedbus_path: str = "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python"
    radio: RadioConfig = field(default_factory=RadioConfig)
    etiquette: EtiquetteConfig = field(default_factory=EtiquetteConfig)
    bottles: list[BottleConfig] = field(default_factory=list)


def load(path: str) -> AppConfig:
    cp = configparser.ConfigParser()
    if not cp.read(path, encoding="utf-8"):
        raise FileNotFoundError(path)
    cfg = AppConfig()
    if cp.has_section("general"):
        g = cp["general"]
        cfg.state_path = g.get("state_path", cfg.state_path)
        cfg.lpg_density_kg_l = g.getfloat("lpg_density_kg_l", cfg.lpg_density_kg_l)
        cfg.stale_after_s = g.getfloat("stale_after_s", cfg.stale_after_s)
        cfg.stale_grace_s = g.getfloat("stale_grace_s", cfg.stale_grace_s)
        cfg.temperature_service = g.getboolean("temperature_service", cfg.temperature_service)
        cfg.vedbus_path = g.get("vedbus_path", cfg.vedbus_path)

    if cp.has_section("radio"):
        r, rc = cp["radio"], cfg.radio
        rc.transport = r.get("transport", rc.transport).strip().lower()
        if rc.transport not in ("hci", "bluez"):
            raise ValueError("[radio] transport muss hci oder bluez sein")
        rc.adapter_address = (r.get("adapter_address") or "").strip().upper() or None
        idx = (r.get("adapter_index") or "").strip()
        rc.adapter_index = int(idx) if idx else None
        rc.allow_non_usb = r.getboolean("allow_non_usb", rc.allow_non_usb)
        rc.scan_interval_ms = r.getfloat("scan_interval_ms", rc.scan_interval_ms)
        rc.scan_window_ms = r.getfloat("scan_window_ms", rc.scan_window_ms)
        rc.connect_timeout_s = r.getfloat("connect_timeout_s", rc.connect_timeout_s)
        rc.conn_interval_max_ms = r.getfloat("conn_interval_max_ms", rc.conn_interval_max_ms)
        rc.conn_param_policy = r.get("conn_param_policy", rc.conn_param_policy).strip().lower()
        ci = (r.get("connect_interval_ms") or "").strip()
        if ci:
            lo, _, hi = ci.replace("–", "-").partition("-")
            rc.connect_interval_ms = (float(lo), float(hi or lo))
            if not 7.5 <= rc.connect_interval_ms[0] <= rc.connect_interval_ms[1] <= 4000:
                raise ValueError("[radio] connect_interval_ms muss z. B. 100-200 sein (7,5…4000 ms)")
        if rc.conn_param_policy not in ("keep", "fast", "accept"):
            raise ValueError("[radio] conn_param_policy muss keep, fast oder accept sein")
        rc.trigger_mode = _trigger_mode(r.get("trigger_measurement", rc.trigger_mode))
        rc.trigger_min_interval_s = r.getfloat("trigger_min_interval_s", rc.trigger_min_interval_s)
        rc.measure_wait_s = r.getfloat("measure_wait_s", rc.measure_wait_s)
        rc.adv_log_path = (r.get("adv_log_path") or "").strip() or None
        rc.settle_s = r.getfloat("settle_s", rc.settle_s)
        rc.settle_max_s = r.getfloat("settle_max_s", rc.settle_max_s)
        rc.phase_lock = r.getboolean("phase_lock", rc.phase_lock)
        rc.scan_watchdog_s = r.getfloat("scan_watchdog_s", rc.scan_watchdog_s)
        if rc.scan_window_ms > rc.scan_interval_ms:
            raise ValueError("[radio] scan_window_ms darf nicht größer als scan_interval_ms sein")

    if cp.has_section("schedule"):
        s, e = cp["schedule"], cfg.etiquette
        e.interval_s = s.getfloat("interval_s", e.interval_s)
        e.interval_max_s = s.getfloat("interval_max_s", e.interval_max_s)
        e.adaptive = s.getboolean("adaptive_interval", e.adaptive)
        if e.interval_max_s < e.interval_s:
            raise ValueError("[schedule] interval_max_s darf nicht kleiner als interval_s sein")
        e.adv_fresh_s = s.getfloat("adv_fresh_s", e.adv_fresh_s)
        e.require_advertisement = s.getboolean("require_advertisement", e.require_advertisement)
        e.backoff_initial_s = s.getfloat("backoff_initial_s", e.backoff_initial_s)
        e.backoff_max_s = s.getfloat("backoff_max_s", e.backoff_max_s)
        e.max_attempts_per_hour = s.getint("max_attempts_per_hour", e.max_attempts_per_hour)

    for idx, section in enumerate(x for x in cp.sections() if x.startswith("bottle:")):
        b = cp[section]
        cfg.bottles.append(BottleConfig(
            id=section.split(":", 1)[1].strip(),
            address=b["address"].strip().upper(),
            name=b.get("name", "Gasflasche"),
            bottle_kg=b.getfloat("bottle_kg", 11.0),
            device_instance=b.getint("device_instance", 40 + idx),
        ))
    if not cfg.bottles:
        raise ValueError("keine [bottle:<id>]-Sektion konfiguriert")
    for attr, label in (("address", "MAC-Adresse"), ("device_instance", "device_instance"), ("id", "Flaschen-ID")):
        values = [getattr(b, attr) for b in cfg.bottles]
        dupes = sorted({str(v) for v in values if values.count(v) > 1})
        if dupes:
            raise ValueError(f"{label} mehrfach vergeben: {', '.join(dupes)}")
    if cfg.radio.transport == "hci" and not (cfg.radio.adapter_address or cfg.radio.adapter_index is not None):
        raise ValueError("[radio] transport = hci braucht adapter_address (MAC des eigenen USB-Dongles)")
    return cfg


def _trigger_mode(value: str) -> str:
    v = value.strip().lower()
    if v in ("auto",):
        return "auto"
    if v in ("yes", "true", "on", "1", "always", "immer"):
        return "always"
    if v in ("no", "false", "off", "0", "never", "nie"):
        return "never"
    raise ValueError("[radio] trigger_measurement muss auto, always (yes) oder never (no) sein")

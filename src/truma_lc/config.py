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
    transport: str  # "remote" | "local" | "auto"


@dataclass
class AppConfig:
    state_path: str = "/data/truma-lc/state.json"
    udp_bind: str = "0.0.0.0"
    udp_port: int = 18543
    udp_secret: Optional[bytes] = None
    local_enabled: bool = False
    adapter_address: Optional[str] = None
    trigger_measurement: bool = True
    lpg_density_kg_l: float = 0.51
    stale_after_s: float = 5400.0
    remote_grace_s: float = 3600.0
    vedbus_path: str = "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python"
    etiquette: EtiquetteConfig = field(default_factory=EtiquetteConfig)
    bottles: list[BottleConfig] = field(default_factory=list)


def load(path: str) -> AppConfig:
    cp = configparser.ConfigParser()
    if not cp.read(path, encoding="utf-8"):
        raise FileNotFoundError(path)
    g = cp["general"] if cp.has_section("general") else {}
    lo = cp["local"] if cp.has_section("local") else {}
    cfg = AppConfig()
    cfg.state_path = g.get("state_path", cfg.state_path)
    cfg.lpg_density_kg_l = float(g.get("lpg_density_kg_l", cfg.lpg_density_kg_l))
    cfg.stale_after_s = float(g.get("stale_after_s", cfg.stale_after_s))
    cfg.vedbus_path = g.get("vedbus_path", cfg.vedbus_path)

    if cp.has_section("remote"):
        r = cp["remote"]
        cfg.udp_bind = r.get("bind", cfg.udp_bind)
        cfg.udp_port = r.getint("port", cfg.udp_port)
        secret = r.get("secret", "").strip()
        cfg.udp_secret = secret.encode() if secret else None
        cfg.remote_grace_s = r.getfloat("grace_s", cfg.remote_grace_s)

    if lo:
        cfg.local_enabled = cp.getboolean("local", "enabled", fallback=False)
        cfg.adapter_address = lo.get("adapter_address") or None
        cfg.trigger_measurement = cp.getboolean("local", "trigger_measurement", fallback=True)
        e = cfg.etiquette
        e.interval_s = float(lo.get("interval_s", e.interval_s))
        e.adv_fresh_s = float(lo.get("adv_fresh_s", e.adv_fresh_s))
        e.require_advertisement = cp.getboolean("local", "require_advertisement", fallback=True)
        e.max_attempts_per_hour = int(lo.get("max_attempts_per_hour", e.max_attempts_per_hour))

    for idx, section in enumerate(s for s in cp.sections() if s.startswith("bottle:")):
        b = cp[section]
        transport = b.get("transport", "auto").lower()
        if transport not in ("remote", "local", "auto"):
            raise ValueError(f"[{section}] transport muss remote|local|auto sein")
        cfg.bottles.append(
            BottleConfig(
                id=section.split(":", 1)[1].strip(),
                address=b["address"].strip().upper(),
                name=b.get("name", "Gasflasche"),
                bottle_kg=b.getfloat("bottle_kg", 11.0),
                device_instance=b.getint("device_instance", 40 + idx),
                transport=transport,
            )
        )
    if not cfg.bottles:
        raise ValueError("keine [bottle:<id>]-Sektion konfiguriert")
    return cfg

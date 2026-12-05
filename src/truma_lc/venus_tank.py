"""Abbildung einer LevelControl auf einen nativen Venus-Tankdienst.

Pfade nach victronenergy/venus Wiki "dbus" (Abschnitt "Tank levels"):
/Level (0..100 %), /Remaining (m³), /Capacity (m³), /FluidType (8 = LPG),
/Status (0=Ok, 1=Disconnected, ...), /Temperature.
Zusätzliche, nicht standardisierte Pfade liegen unter /Truma/*.

Umrechnung kg -> m³ (Venus erwartet Volumen): über die Flüssigdichte von
Flüssiggas. Default 0,51 kg/L ist eine ANNAHME (Größenordnung Propan bei
~15 °C); für Butan-Gemische höher. Konfigurierbar über `lpg_density_kg_l`.
"""

from __future__ import annotations

import logging
import sys
import time
from typing import Any, Optional

from .protocol import Reading

log = logging.getLogger(__name__)

FLUID_TYPE_LPG = 8
STATUS_OK = 0
STATUS_DISCONNECTED = 1


def kg_to_m3(kg: float, density_kg_l: float) -> float:
    return kg / density_kg_l / 1000.0


class TankPublisher:
    def __init__(
        self,
        service_suffix: str,
        device_instance: int,
        name: str,
        bottle_kg: float,
        lpg_density_kg_l: float = 0.51,
        stale_after_s: float = 5400.0,
        vedbus_path: str = "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python",
        service_factory: Optional[Any] = None,
        clock=time.monotonic,
        on_measure_now: Optional[Any] = None,
        temperature_service: bool = True,
        due_at: Optional[Any] = None,
        stale_grace_s: float = 1800.0,
        stale_fallback_s: float = 0.0,
    ) -> None:
        self.density = lpg_density_kg_l
        # Veraltet erst, wenn die geplante Messung (due_at()) plus stale_grace_s ausbleibt.
        # stale_after_s ist das Mindestalter; ohne bekannte Fälligkeit (z. B. Wert nach
        # Neustart wiederhergestellt) gilt max(stale_after_s, stale_fallback_s).
        self.stale_after_s = stale_after_s
        self.due_at = due_at
        self.stale_grace_s = stale_grace_s
        self.stale_fallback_s = stale_fallback_s
        self.clock = clock
        self._last_update: Optional[float] = None
        self.service = (service_factory or self._venus_service)(
            f"com.victronenergy.tank.truma_lc_{service_suffix}", vedbus_path
        )
        s = self.service
        s.add_path("/Mgmt/ProcessName", "truma-lc-bridge")
        s.add_path("/Mgmt/ProcessVersion", _version())
        s.add_path("/Mgmt/Connection", "Bluetooth LE (Truma LevelControl)")
        s.add_path("/DeviceInstance", int(device_instance))
        s.add_path("/ProductId", 0xFFFF)  # keine offizielle Victron-ProductId
        s.add_path("/ProductName", "Truma LevelControl")
        s.add_path("/CustomName", name, writeable=True)
        s.add_path("/Connected", 0)
        s.add_path("/FluidType", FLUID_TYPE_LPG, writeable=True)
        s.add_path("/Capacity", round(kg_to_m3(bottle_kg, self.density), 5), writeable=True)
        s.add_path("/Level", None)
        s.add_path("/Remaining", None)
        s.add_path("/Status", STATUS_DISCONNECTED)
        s.add_path("/Temperature", None)
        s.add_path("/Truma/RemainingKg", None)
        s.add_path("/Truma/BatteryPercent", None)
        s.add_path("/Truma/Quality", None)
        s.add_path("/Truma/Rssi", None)
        s.add_path("/Truma/Source", None)
        s.add_path("/Truma/AgeSeconds", None)

        def _request() -> bool:
            accepted = (on_measure_now() is not False) if on_measure_now else False
            if accepted:
                s["/GenericInput/pending/Value"] = 1
                s["/SwitchableOutput/measure/Status"] = 0x09
            else:
                log.info("Messanforderung ignoriert: letzte Messung liegt weniger als 60 s zurück")
            return accepted

        def _measure_now(_path, value):
            if value:
                _request()
            return True

        # 1 schreiben = Messung beim nächsten Advertisement auslösen (Budget gilt weiter)
        s.add_path("/Truma/MeasureNow", 0, writeable=True, onchangecallback=_measure_now)

        # Taster "Gas messen" im Schaltbereich der GUI über die offizielle
        # Switchable-Output-API (venus Wiki "dbus", Abschnitt "switch": die GUI sucht
        # in ALLEN Diensten nach /SwitchableOutput/x/...). Typ 0 = momentary.
        # Status 0x09 ("On") signalisiert: Messung angefordert, noch nicht gelesen.
        def _button(_path, value):
            if value:
                _request()
            return True

        sw = "/SwitchableOutput/measure"
        s.add_path(f"{sw}/Name", "Gas messen")
        s.add_path(f"{sw}/State", 0, writeable=True, onchangecallback=_button)
        s.add_path(f"{sw}/Status", 0x00)
        s.add_path(f"{sw}/Settings/Type", 0, writeable=True, onchangecallback=lambda _p, v: v == 0)
        s.add_path(f"{sw}/Settings/ValidTypes", 0b1)
        s.add_path(f"{sw}/Settings/CustomName", "", writeable=True)
        s.add_path(f"{sw}/Settings/Group", "Gas", writeable=True)
        s.add_path(f"{sw}/Settings/ShowUIControl", 1, writeable=True)

        # Rückmeldung im Schaltbereich über die Generic-Input-API (reine Anzeige):
        # Der Taster selbst zeigt seinen Status in der GUI nicht an (Feld 2026-12-03).
        # Zusätzlich kg und Temperatur: Venus-Tanks kennen nur Volumen (Feld 2026-12-03: "4/22 l"
        # wirkt verwirrend, die LevelControl liefert kg). "/Temperature" = GX-weite Temperatur-
        # einheit (Unit-Schlüsselwort laut venus Wiki "dbus", Switchable-Output-/Generic-Input-API).
        # Achtung: Schleifenvariable NICHT "name" nennen – "name" ist der Flaschenname und wird
        # unten für den Temperatur-Dienst gebraucht (Feld 2026-12-03: Sensor hieß "Messung angefordert").
        for gid, label, gtype, unit, decimals in (("gas", "Gasmenge", 1, "kg", 1),
                                                  ("temp", "Flaschentemperatur", 1, "/Temperature", 0),
                                                  ("age", "Letzte Messung vor", 1, "min", 0),
                                                  ("pending", "Messung angefordert", 0, None, None)):
            gi = f"/GenericInput/{gid}"
            s.add_path(f"{gi}/Name", label)
            s.add_path(f"{gi}/Value", 0 if gid == "pending" else None)
            s.add_path(f"{gi}/Status", 0)
            s.add_path(f"{gi}/Settings/Type", gtype, writeable=True)
            s.add_path(f"{gi}/Settings/ValidTypes", 1 << gtype)
            s.add_path(f"{gi}/Settings/Group", "Gas", writeable=True)
            s.add_path(f"{gi}/Settings/CustomName", "", writeable=True)
            s.add_path(f"{gi}/Settings/ShowUIInput", 6, writeable=True)
            if unit:
                s.add_path(f"{gi}/Settings/Unit", unit)
            if decimals is not None:  # gui-v2 rundet sonst auf ganze Zahlen (Feld: "2 kg" statt 2,2)
                s.add_path(f"{gi}/Settings/Decimals", decimals)
        if hasattr(s, "register"):
            s.register()

        # Eigener Temperatur-Dienst (wie Ruuvi): erscheint in Geräteliste/Übersicht der GUI.
        # Pfade laut venus Wiki "dbus", Abschnitt Temperatures; TemperatureType 2 = generic.
        self.temp_service = None
        if temperature_service:
            t = self.temp_service = (service_factory or self._venus_service)(
                f"com.victronenergy.temperature.truma_lc_{service_suffix}", vedbus_path
            )
            t.add_path("/Mgmt/ProcessName", "truma-lc-bridge")
            t.add_path("/Mgmt/ProcessVersion", _version())
            t.add_path("/Mgmt/Connection", "Bluetooth LE (Truma LevelControl)")
            t.add_path("/DeviceInstance", int(device_instance))
            t.add_path("/ProductId", 0xFFFF)
            t.add_path("/ProductName", "Truma LevelControl")
            t.add_path("/CustomName", name, writeable=True)
            t.add_path("/Connected", 0)
            t.add_path("/Temperature", None)
            t.add_path("/TemperatureType", 2, writeable=True)
            t.add_path("/Status", 0)
            if hasattr(t, "register"):
                t.register()

    @staticmethod
    def _venus_service(name: str, vedbus_path: str):
        if vedbus_path and vedbus_path not in sys.path:
            sys.path.insert(0, vedbus_path)
        import dbus
        from vedbus import VeDbusService

        bus = dbus.SystemBus(private=True)  # je Dienst eigene Verbindung (vgl. VenusOS_BLE)
        try:
            return VeDbusService(name, bus=bus, register=False)
        except TypeError:  # ältere velib_python ohne register-Parameter
            return VeDbusService(name, bus=bus)

    def publish(self, r: Reading, source: str, rssi: Optional[int] = None, age_s: float = 0.0) -> None:
        s = self.service
        s["/Level"] = r.percent
        s["/Remaining"] = round(kg_to_m3(r.kg, self.density), 5)
        s["/Temperature"] = r.temperature_c
        s["/Truma/RemainingKg"] = round(r.kg, 2)
        s["/GenericInput/gas/Value"] = round(r.kg, 1)
        s["/GenericInput/temp/Value"] = r.temperature_c
        if self.temp_service is not None:
            self.temp_service["/Temperature"] = r.temperature_c
        s["/Truma/BatteryPercent"] = r.battery
        s["/Truma/Quality"] = r.quality
        s["/Truma/Rssi"] = rssi
        s["/Truma/Source"] = source
        if source != "gespeichert":
            s["/SwitchableOutput/measure/Status"] = 0x00  # angeforderte Messung erledigt
            s["/GenericInput/pending/Value"] = 0
        self._last_update = self.clock() - age_s
        self.refresh_status()

    def _is_fresh(self, age: float) -> bool:
        if age <= self.stale_after_s:
            return True
        due = self.due_at() if self.due_at is not None else None
        if due is not None and due >= self._last_update:
            return self.clock() <= due + self.stale_grace_s
        return age <= self.stale_fallback_s

    def refresh_status(self) -> None:
        s = self.service
        if self._last_update is None:
            s["/Connected"] = 0
            s["/Status"] = STATUS_DISCONNECTED
            if self.temp_service is not None:
                self.temp_service["/Connected"] = 0
            return
        age = self.clock() - self._last_update
        s["/Truma/AgeSeconds"] = int(age)
        s["/GenericInput/age/Value"] = int(age // 60)
        fresh = self._is_fresh(age)
        s["/Connected"] = 1 if fresh else 0
        s["/Status"] = STATUS_OK if fresh else STATUS_DISCONNECTED
        if self.temp_service is not None:
            self.temp_service["/Connected"] = 1 if fresh else 0


def _version() -> str:
    from . import __version__

    return __version__

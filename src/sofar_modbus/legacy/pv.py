"""G1 PV readings, holding 0x0000-0x0020, as the G1 protocol v1.01."""

from __future__ import annotations

from enum import IntFlag

from modbus_connection.model import enum, flags, gauge, integer, uint32

from ..faults import Fault
from ..model import TornReadCorrectedComponent, corrected_total
from ..variants import PV
from .enums import LegacyFault1, LegacyFault2, LegacyFault4, LegacyFault5, PvRunMode
from .faults import LEGACY_FAULTS_BY_ID

_FAULT_ENUMS: tuple[type[IntFlag], ...] = (
    LegacyFault1,
    LegacyFault2,
    LegacyFault4,
    LegacyFault5,
)

_REGISTER_FAULTS: dict[type[IntFlag], dict[int, Fault]] = {
    register: {
        member.value: LEGACY_FAULTS_BY_ID[int(name.removeprefix("ID").split("_", 1)[0])]
        for name, member in register.__members__.items()
    }
    for register in _FAULT_ENUMS
}


class LegacyPv(TornReadCorrectedComponent):
    """One map for both: a single-phase unit reads zero on S and T."""

    applies_to = PV

    run_mode = enum(0x0000, PvRunMode, signed=False)
    fault_1 = flags(0x0001, LegacyFault1, signed=False)
    fault_2 = flags(0x0002, LegacyFault2, signed=False)
    fault_3 = integer(0x0003, signed=False)  # reserved, no bits assigned
    fault_4 = flags(0x0004, LegacyFault4, signed=False)
    fault_5 = flags(0x0005, LegacyFault5, signed=False)
    pv_voltage_1 = gauge(0x0006, 0.1, signed=False, unit="V")
    pv_current_1 = gauge(0x0007, 0.01, signed=False, unit="A")
    pv_voltage_2 = gauge(0x0008, 0.1, signed=False, unit="V")
    pv_current_2 = gauge(0x0009, 0.01, signed=False, unit="A")
    pv_power_1 = gauge(0x000A, 0.01, signed=False, unit="kW")
    pv_power_2 = gauge(0x000B, 0.01, signed=False, unit="kW")
    active_power = gauge(0x000C, 0.01, signed=False, unit="kW")
    reactive_power = gauge(0x000D, 0.01, signed=True, unit="kvar")
    grid_frequency = gauge(0x000E, 0.01, signed=False, unit="Hz")
    voltage_r = gauge(0x000F, 0.1, signed=False, unit="V")
    current_r = gauge(0x0010, 0.01, signed=False, unit="A")
    voltage_s = gauge(0x0011, 0.1, signed=False, unit="V")
    current_s = gauge(0x0012, 0.01, signed=False, unit="A")
    voltage_t = gauge(0x0013, 0.1, signed=False, unit="V")
    current_t = gauge(0x0014, 0.01, signed=False, unit="A")
    total_production = uint32(0x0015, unit="kWh")
    total_time = uint32(0x0017, unit="h")
    today_production = gauge(0x0019, 0.01, signed=False, unit="kWh")
    today_time = integer(0x001A, signed=False, unit="min")
    module_temperature = integer(0x001B, signed=True, unit="°C")
    inner_temperature = integer(0x001C, signed=True, unit="°C")
    bus_voltage = gauge(0x001D, 0.1, signed=False, unit="V")
    pv_voltage_1_check = gauge(0x001E, 0.1, signed=False, unit="V")
    """PV1 voltage as the slave processor samples it."""
    pv_voltage_2_check = gauge(0x001F, 0.1, signed=False, unit="V")
    """PV2 voltage as the slave processor samples it."""
    countdown = integer(0x0020, signed=False, unit="s")
    """Seconds left before the inverter connects to the grid."""

    total_production_corrected = corrected_total(total_production)
    today_production_corrected = corrected_total(today_production)

    @property
    def pv_power_total(self) -> float | None:
        """Both strings' power together; ``None`` before the first read."""
        if self.pv_power_1 is None or self.pv_power_2 is None:
            return None
        return self.pv_power_1 + self.pv_power_2

    @property
    def active_faults(self) -> frozenset[Fault]:
        """Every fault the inverter currently reports."""
        return frozenset(
            _REGISTER_FAULTS[type(value)][member.value]
            for value in (self.fault_1, self.fault_2, self.fault_4, self.fault_5)
            if value is not None
            for member in value
        )

"""Everything a G1 PV inverter reports, holding registers 0x0000-0x0020.

Laid out as Sofar's "1-40kW-G1" Modbus protocol v1.01 has it, and checked
against an SF4ES005 (KTL-X, three phase) and an SA3ES216 (TL-G3, single
phase); ``tests/test_legacy.py`` pins both.
"""

from __future__ import annotations

from modbus_connection.model import enum, gauge, integer, uint32

from ..model import TornReadCorrectedComponent, corrected_total
from ..variants import PV
from .enums import PvRunMode


class LegacyPv(TornReadCorrectedComponent):
    """A G1 PV inverter's state, strings, grid output and yield.

    One map for single and three phase alike: a single-phase inverter
    reads zero on the S and T phases.
    """

    applies_to = PV

    run_mode = enum(0x0000, PvRunMode, signed=False)
    fault_1 = integer(0x0001, signed=False)
    fault_2 = integer(0x0002, signed=False)
    fault_3 = integer(0x0003, signed=False)
    fault_4 = integer(0x0004, signed=False)
    fault_5 = integer(0x0005, signed=False)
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
    """PV1 voltage as the second (slave) processor samples it."""
    pv_voltage_2_check = gauge(0x001F, 0.1, signed=False, unit="V")
    """PV2 voltage as the second (slave) processor samples it."""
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

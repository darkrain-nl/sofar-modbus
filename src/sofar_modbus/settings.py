"""Settings and commands, the 0x1000 register block.

The device takes paired registers only as one block write.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from modbus_connection import ModbusError
from modbus_connection.encode import encode_int
from modbus_connection.model import boolean, enum, flags, gauge, int32, integer

from .enums import (
    BatteryConfigCellType,
    BatteryConfigProtocol,
    ChargerUseMode,
    EpsControlMode,
    FeedInLimitationMode,
    ParallelControlMode,
    ParallelRole,
    PassiveModeTimeoutAction,
    PowerControlFlags,
    RemoteSwitchOnOff,
    SelfUseFlags,
    SyncRtcResult,
)
from .model import SofarComponent
from .variants import EPS, HYBRID, PM, PV, X3


def _parallel_address(value: int) -> int:
    if not 0 <= value <= 10:
        raise ValueError(f"parallel address {value} is outside 0-10")
    return value


class RtcSync(SofarComponent):
    """Result of the last real-time-clock write."""

    applies_to = PV | HYBRID

    sync_rtc_result = enum(0x100A, SyncRtcResult, signed=False)


class FeedInLimit(SofarComponent):
    """Feed-in (export) limitation settings."""

    applies_to = PV | HYBRID

    feedin_limitation_mode = enum(0x1023, FeedInLimitationMode, signed=False)
    feedin_max_power = gauge(0x1024, 100, signed=False, unit="W")

    async def async_write_limit(
        self, mode: FeedInLimitationMode, max_power: int
    ) -> None:
        """Set the feed-in mode and its power ceiling, in watts.

        The device ignores either register written alone.
        """
        if max_power % 100:
            raise ValueError(f"feed-in power {max_power} is not a multiple of 100 W")
        await self._unit.write_registers(
            FeedInLimit.feedin_limitation_mode.address,
            [int(mode), max_power // 100],
        )


class ActivePowerControl(SofarComponent):
    """Real-time cap on the inverter's own output, registers 1105/1106.

    Caps generation, not export; volatile, so safe to write often.
    """

    applies_to = PV | HYBRID

    power_control = flags(0x1105, PowerControlFlags, signed=False)
    """Which of 1106-1109 the device is currently acting on."""
    active_power_export_limit = gauge(0x1106, 0.1, signed=False, unit="%")
    """Output ceiling, as a percentage of rated power."""

    async def async_write_active_power_limit(
        self, enabled: bool, limit_pct: float
    ) -> None:
        """Cap the inverter's own output at ``limit_pct`` % of rated power.

        The reactive power bits of 1105 stay as the device has them.
        """
        if not 0 <= limit_pct <= 100:
            raise ValueError(f"active power limit {limit_pct}% is outside 0-100")
        [control] = await self._unit.read_holding_registers(
            ActivePowerControl.power_control.address, 1
        )
        await self._unit.write_registers(
            ActivePowerControl.power_control.address,
            [
                control | int(PowerControlFlags.ACTIVE_POWER)
                if enabled
                else control & ~int(PowerControlFlags.ACTIVE_POWER),
                round(limit_pct * 10),
            ],
        )


class EpsControl(SofarComponent):
    """Emergency-power-supply (off-grid) control settings."""

    applies_to = HYBRID | EPS

    eps_control = enum(0x1029, EpsControlMode, signed=False)
    passive_eps_wait_time = integer(0x102A, signed=False, unit="s")

    async def async_write_control(self, mode: EpsControlMode) -> None:
        """Set the EPS mode.

        The wait time is reserved, so it goes out as 0.
        """
        await self._unit.write_registers(EpsControl.eps_control.address, [int(mode), 0])


class BatteryActiveControl(SofarComponent):
    """Battery active-control switch."""

    applies_to = HYBRID

    battery_active_control = boolean(0x102B)


class ParallelControl(SofarComponent):
    """Parallel-system (multi-inverter) settings."""

    applies_to = X3 | PV | HYBRID | PM

    parallel_control = enum(0x1035, ParallelControlMode, signed=False)
    parallel_role = enum(0x1036, ParallelRole, signed=False)
    parallel_address = integer(
        0x1037, signed=False, writable=_parallel_address, force_fc16=True
    )


class BatteryConfigId(SofarComponent):
    """Which battery the configuration block below describes."""

    applies_to = HYBRID
    register_ranges = ((0x1044, 0x1047),)

    bat_config_id = integer(0x1044, signed=False)
    bat_config_address_1 = integer(0x1045, signed=False)
    bat_config_protocol = enum(0x1046, BatteryConfigProtocol, signed=False)
    bat_config_overvoltage_protection = gauge(0x1047, 0.1, signed=False, unit="V")


class BatteryConfig(SofarComponent):
    """Charge and discharge limits of the selected battery."""

    applies_to = HYBRID
    register_ranges = ((0x1048, 0x105A),)

    bat_config_charging_voltage = gauge(0x1048, 0.1, signed=False, unit="V")
    bat_config_undervoltage_protection = gauge(0x1049, 0.1, signed=False, unit="V")
    bat_config_minimum_discharge_voltage = gauge(0x104A, 0.1, signed=False, unit="V")
    bat_config_maximum_charge_current_limit = gauge(
        0x104B, 0.01, signed=False, unit="A"
    )
    bat_config_maximum_discharge_current_limit = gauge(
        0x104C, 0.01, signed=False, unit="A"
    )
    bat_config_depth_of_discharge = integer(0x104D, signed=False, unit="%")
    bat_config_end_of_discharge = integer(0x104E, signed=False, unit="%")
    bat_config_capacity = integer(0x104F, signed=False, unit="Ah")
    bat_config_rated_battery_voltage = gauge(0x1050, 0.1, signed=False, unit="V")
    bat_config_cell_type = enum(0x1051, BatteryConfigCellType, signed=False)
    bat_config_eps_buffer = integer(0x1052, signed=False, unit="%")
    bat_config_address_2 = integer(0x1054, signed=False)
    bat_config_address_3 = integer(0x1055, signed=False)
    bat_config_address_4 = integer(0x1056, signed=False)
    bat_config_tempco = gauge(0x1057, 0.1, signed=True, unit="mV/Cell")
    """Temperature compensation of a lead-acid battery."""
    bat_config_rated_battery_voltage_2 = gauge(0x1058, 0.1, signed=False, unit="V")
    """The lead-acid recovery buffer, whatever the name says."""
    bat_config_voltage_float = gauge(0x105A, 0.1, signed=False, unit="V")
    """Float voltage of a lead-acid battery."""

    @property
    def on_grid_discharge_cutoff_soc(self) -> int | None:
        """Charge left at the on-grid cut-off, in %."""
        if (dod := self.bat_config_depth_of_discharge) is None:
            return None
        return 100 - dod

    @property
    def off_grid_discharge_cutoff_soc(self) -> int | None:
        """Charge left at the off-grid cut-off, in %."""
        if (eod := self.bat_config_end_of_discharge) is None:
            return None
        return 100 - eod

    @property
    def off_grid_recovery_soc(self) -> int | None:
        """Charge at which off-grid output resumes, in %."""
        if (cutoff := self.off_grid_discharge_cutoff_soc) is None or (
            buffer := self.bat_config_eps_buffer
        ) is None:
            return None
        return cutoff + buffer


class BatteryChargeCutoff(SofarComponent):
    """Charge limit of the selected battery, at a reserved address."""

    applies_to = HYBRID

    bat_config_charge_cutoff_soc = integer(0x105B, signed=False, unit="%")


class RemoteControl(SofarComponent):
    """Remote on/off switch."""

    applies_to = PV | HYBRID

    remote_switch_on_off = enum(
        0x1104, RemoteSwitchOnOff, signed=False, writable=True, force_fc16=True
    )

    async def async_write_switch(self, state: RemoteSwitchOnOff) -> None:
        """Switch the inverter on or off."""
        await self.write("remote_switch_on_off", state)


class ChargerMode(SofarComponent):
    """The inverter's energy-management mode."""

    applies_to = HYBRID

    charger_use_mode = enum(
        0x1110, ChargerUseMode, signed=False, writable=True, force_fc16=True
    )

    async def async_write_mode(self, mode: ChargerUseMode) -> None:
        """Set the energy-management mode."""
        await self.write("charger_use_mode", mode)


# SofarCloud stores self-use as time-of-use rule 8, past the spec's 0-7.
_SELF_USE_RULE = 8
_RULE_VIEW = 0x1120
_RULE_VIEW_WORDS = 16
_FLAGS = 0x112B - _RULE_VIEW
_CUTOFF = 0x112C - _RULE_VIEW
_STATUS = 0x112F - _RULE_VIEW
# Writing this to the status word saves the whole view to EEPROM.
_RULE_SAVE = 1
_RULE_SAVED = 0
_RULE_BUSY = 1
# Selecting a rule took under 2 s on an ESI-10K-T1.
_RULE_POLLS = 20
_RULE_POLL_STEP = 0.5


class SelfUseWriteError(ModbusError):
    """The inverter did not take a self-use settings write."""


class SelfUse(SofarComponent):
    """Self-use mode's grid charging and battery priority settings."""

    applies_to = HYBRID

    # The rule view shows whichever rule SofarCloud selected last.
    _rule = integer(_RULE_VIEW, signed=False)
    _flags = flags(_RULE_VIEW + _FLAGS, SelfUseFlags, signed=False)
    _battery_priority_cutoff_soc = integer(_RULE_VIEW + _CUTOFF, signed=False, unit="%")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the component and its write lock."""
        super().__init__(*args, **kwargs)
        self._write_lock = asyncio.Lock()

    @property
    def grid_charging(self) -> bool | None:
        """Whether the battery may charge from the grid."""
        return self._flag(SelfUseFlags.GRID_CHARGING)

    @property
    def battery_priority(self) -> bool | None:
        """Whether the battery holds its charge at the priority cut-off."""
        return self._flag(SelfUseFlags.BATTERY_PRIORITY)

    @property
    def battery_priority_cutoff_soc(self) -> int | None:
        """Charge battery priority holds the battery at, in %."""
        if self._rule != _SELF_USE_RULE:
            return None
        return self._battery_priority_cutoff_soc

    def _flag(self, flag: SelfUseFlags) -> bool | None:
        """Whether ``flag`` is set, while rule 8 shows."""
        if self._rule != _SELF_USE_RULE or (current := self._flags) is None:
            return None
        return flag in current

    async def async_write_settings(
        self,
        *,
        grid_charging: bool | None = None,
        battery_priority: bool | None = None,
        battery_priority_cutoff_soc: int | None = None,
    ) -> None:
        """Change the given settings, keeping the rest of rule 8."""
        if battery_priority_cutoff_soc is not None and not (
            10 <= battery_priority_cutoff_soc <= 100
        ):
            raise ValueError(
                f"battery priority cut-off {battery_priority_cutoff_soc}% "
                "is outside 10-100"
            )
        async with self._write_lock:
            current = await self._async_select_self_use_rule()
            wanted = list(current)
            for flag, on in (
                (SelfUseFlags.GRID_CHARGING, grid_charging),
                (SelfUseFlags.BATTERY_PRIORITY, battery_priority),
            ):
                if on is None:
                    continue
                wanted[_FLAGS] = (
                    wanted[_FLAGS] | int(flag) if on else wanted[_FLAGS] & ~int(flag)
                )
            if battery_priority_cutoff_soc is not None:
                wanted[_CUTOFF] = battery_priority_cutoff_soc
            # Every write wears the EEPROM, so skip one that changes nothing.
            if wanted == current:
                return
            wanted[_STATUS] = _RULE_SAVE
            await self._unit.write_registers(_RULE_VIEW, wanted)
            saved = await self._async_poll_view(
                lambda view: view[_STATUS] != _RULE_BUSY
            )
            if saved[_STATUS] != _RULE_SAVED:
                raise SelfUseWriteError(
                    f"inverter reports self-use write status 0x{saved[_STATUS]:04X}"
                )
            # A stale success reads the same, so only the values prove it.
            if (saved[_FLAGS], saved[_CUTOFF]) != (wanted[_FLAGS], wanted[_CUTOFF]):
                raise SelfUseWriteError("inverter kept its old self-use settings")

    async def _async_select_self_use_rule(self) -> list[int]:
        """Show rule 8 in the view, which saves nothing, and read it."""
        await self._unit.write_registers(_RULE_VIEW, [_SELF_USE_RULE])
        words = await self._async_poll_view(lambda view: view[0] == _SELF_USE_RULE)
        if words[0] != _SELF_USE_RULE:
            raise SelfUseWriteError("inverter did not select self-use rule 8")
        return words

    async def _async_poll_view(self, ready: Callable[[list[int]], bool]) -> list[int]:
        """The view once ``ready`` holds, or the last read if it never does."""
        for attempt in range(_RULE_POLLS):
            if attempt:
                await asyncio.sleep(_RULE_POLL_STEP)
            words = await self._unit.read_holding_registers(
                _RULE_VIEW, _RULE_VIEW_WORDS
            )
            if ready(words):
                return words
        return words


class PassiveMode(SofarComponent):
    """Passive-mode setpoints: the inverter follows these power commands."""

    applies_to = HYBRID

    passive_mode_timeout = integer(0x1184, signed=False)
    passive_mode_timeout_action = enum(0x1185, PassiveModeTimeoutAction, signed=False)
    passive_mode_grid_power = int32(0x1187)
    """Grid power setpoint, in W."""
    passive_mode_battery_power_min = int32(0x1189)
    """Lowest battery power allowed, in W."""
    passive_mode_battery_power_max = int32(0x118B)
    """Highest battery power allowed, in W."""

    async def async_write_timeout(
        self, timeout: int, action: PassiveModeTimeoutAction
    ) -> None:
        """Set how long a passive-mode command holds, and what happens after."""
        if not 0 <= timeout <= 0xFFFF:
            raise ValueError(f"passive-mode timeout {timeout} is outside 0-65535")
        await self._unit.write_registers(
            PassiveMode.passive_mode_timeout.address, [timeout, int(action)]
        )

    async def async_write_power(
        self, grid_power: int, battery_min: int, battery_max: int
    ) -> None:
        """Command the passive-mode setpoints, in watts, in one write.

        The device takes the three int32 values only as one block.
        """
        await self._unit.write_registers(
            PassiveMode.passive_mode_grid_power.address,
            [
                word
                for value in (grid_power, battery_min, battery_max)
                for word in encode_int(value, count=2)
            ],
        )

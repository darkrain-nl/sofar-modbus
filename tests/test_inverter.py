"""The register map, decoded over the mock backend."""

from __future__ import annotations

import logging
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from modbus_connection import (
    IllegalDataAddressError,
    IllegalDataValueError,
    IllegalFunctionError,
    ModbusConnectionError,
    ModbusTimeoutError,
    ServerDeviceFailureError,
)
from modbus_connection.mock import MockModbusUnit, WriteEvent
from modbus_connection.model import Component, ComponentGroup, ManualComponent

from sofar_modbus import (
    BATTERY_PACKS,
    READING_COMPONENTS,
    SETTING_COMPONENTS,
    ChargerUseMode,
    EpsControlMode,
    Fault1,
    Fault5,
    Fault13,
    Fault19,
    Fault30,
    FeedInLimitationMode,
    ParallelControlMode,
    ParallelRole,
    PassiveModeTimeoutAction,
    PowerControlFlags,
    RemoteSwitchOnOff,
    SofarInverter,
    SyncRtcResult,
    SystemState,
    battery_pack,
)
from sofar_modbus.device import identify
from sofar_modbus.variants import (
    BAT_BTS,
    EPS,
    GEN,
    HYBRID,
    MPPT10,
    PM,
    PV,
    X1,
    X3,
    InverterType,
)

from .conftest import HOLDING, HYBRID_SERIAL, ascii_words, fail_then


def test_identify_maps_serial_prefixes() -> None:
    assert identify("SP1ES120N6ABCD") == (HYBRID | X3, "HYD20KTL-3P")
    assert identify(HYBRID_SERIAL) == (HYBRID | X3 | GEN | BAT_BTS, "HYDxxKTL-3P")
    assert identify("SQ1ES1000001") == (PV | X3 | GEN | MPPT10, "100kW KTLX-G4")
    assert identify("SH3E000001") == (PV | X1 | GEN, "4.6 KTLM-G3")
    assert identify("SA1000001") == (PV | X1, None)
    assert identify("NOPE00001") == (0, None)


def test_the_longer_prefix_wins() -> None:
    """SP1ES120N6 is a plain HYD20KTL-3P, not the battery-tower SP1 family."""
    specific, _ = identify("SP1ES120N6ABCD")
    generic, _ = identify("SP1ES999999")
    assert BAT_BTS not in specific
    assert BAT_BTS in generic


async def test_detect_reads_the_serial_and_settles_the_model(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    mock_modbus_unit.holding.update(HOLDING)
    inverter = await SofarInverter.async_detect(mock_modbus_unit, read_pm=True)
    assert inverter.serial_number == HYBRID_SERIAL
    assert inverter.model == "HYDxxKTL-3P"
    assert inverter.inverter_type == HYBRID | X3 | GEN | BAT_BTS | PM
    assert inverter.has_battery_tower is True
    assert inverter.identity.serial_number == HYBRID_SERIAL
    assert [e.address for e in mock_modbus_unit.read_events] == [0x042C, 0x0445]


def test_a_given_type_still_takes_its_model_from_the_serial(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    inverter = SofarInverter(
        mock_modbus_unit, serial_number=HYBRID_SERIAL, inverter_type=PV | X1
    )
    assert inverter.inverter_type == PV | X1
    assert inverter.model == "HYDxxKTL-3P"


def test_a_given_model_wins_over_the_serial(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    inverter = SofarInverter(
        mock_modbus_unit, serial_number=HYBRID_SERIAL, model="HYD10KTL-3PH"
    )
    assert inverter.inverter_type == HYBRID | X3 | GEN | BAT_BTS
    assert inverter.model == "HYD10KTL-3PH"


def test_an_unknown_serial_has_no_type_and_no_model(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    inverter = SofarInverter(mock_modbus_unit, serial_number="NOPE000000001")
    assert inverter.inverter_type == InverterType(0)
    assert inverter.model is None


async def test_setup_settles_eps_on_top_of_the_serial(
    hybrid: SofarInverter,
) -> None:
    await hybrid.async_update()
    assert hybrid.inverter_type == HYBRID | X3 | GEN | BAT_BTS | EPS | PM


async def test_component_names_are_empty_until_setup(
    hybrid: SofarInverter,
) -> None:
    """Callers can see what a set-up inverter polls, per poll group."""
    assert hybrid.readings_components == ()
    assert hybrid.settings_components == ()

    await hybrid.async_update()

    assert "grid" in hybrid.readings_components
    assert "feed_in" in hybrid.settings_components
    assert not set(hybrid.readings_components) & set(hybrid.settings_components)


def test_each_component_name_polls_its_own_attribute(
    hybrid: SofarInverter,
) -> None:
    assert len(READING_COMPONENTS) == 18
    assert len(SETTING_COMPONENTS) == 13
    assert hybrid._components.keys() == {*READING_COMPONENTS, *SETTING_COMPONENTS}
    for name, component in hybrid._components.items():
        assert component is getattr(hybrid, name)


async def test_expected_components_come_from_the_type_before_setup(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """A caller can lay out entities before the inverter first answers."""
    assert hybrid.expected_components == {
        "state",
        "grid",
        "pv_1_2",
        "battery_1_2",
        "battery_3_8",
        "battery_totals",
        "energy",
        "meter_energy",
        "battery_energy",
        "fault_log",
        "rtc_sync",
        "feed_in",
        "battery_active_control",
        "parallel",
        "battery_config_id",
        "battery_config",
        "remote",
        "active_power_control",
        "charger",
        "passive",
        BATTERY_PACKS,
    }
    assert not mock_modbus_unit.read_events


async def test_expected_components_cover_both_polls(
    hybrid: SofarInverter,
) -> None:
    before = hybrid.expected_components

    await hybrid.async_update()

    assert hybrid.expected_components == frozenset(
        hybrid.readings_components + hybrid.settings_components
    ) | {BATTERY_PACKS}
    assert hybrid.expected_components - before == {
        "offgrid",
        "offgrid_three_phase",
        "eps",
    }


async def test_expected_components_survive_a_failed_setup(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A half-run setup must not leave a partial list behind."""
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.fail_read(0x0504, ServerDeviceFailureError())
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)
    before = inverter.expected_components
    with pytest.raises(ServerDeviceFailureError):
        await inverter.async_update()
    assert inverter.expected_components == before


def test_an_unknown_serial_expects_nothing_before_setup(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """The masks settle an unknown type, and they need setup to be read."""
    inverter = SofarInverter(mock_modbus_unit, serial_number="NOPE000000001")
    assert inverter.expected_components == frozenset()


async def test_readings_and_settings_polls_are_disjoint(
    hybrid: SofarInverter,
) -> None:
    """The readings poll and settings poll touch separate components."""
    settings = await hybrid.async_update_settings()
    readings = await hybrid.async_update_readings()

    assert not (settings.updated & readings.updated)
    assert not (settings.updated & set(readings.failed))
    assert not (set(settings.failed) & readings.updated)


def test_every_polled_component_is_a_reading_or_a_setting(
    hybrid: SofarInverter,
) -> None:
    """Callers route a component to its poll before setup settles it."""
    assert not set(READING_COMPONENTS) & set(SETTING_COMPONENTS)
    assert {
        name
        for name, value in vars(hybrid).items()
        if isinstance(value, (Component, ComponentGroup, ManualComponent))
    } == {
        *READING_COMPONENTS,
        *SETTING_COMPONENTS,
        "identity",
        "rating",
        "battery_pack",
        "_battery_tower",
    }


async def test_each_poll_reads_only_its_own_components(
    hybrid: SofarInverter,
) -> None:
    settings = await hybrid.async_update_settings()
    readings = await hybrid.async_update_readings()

    assert readings.updated
    assert readings.updated | set(readings.failed) <= set(READING_COMPONENTS)
    assert settings.updated
    assert settings.updated | set(settings.failed) <= set(SETTING_COMPONENTS)


async def test_setup_never_reads_the_serial_number(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """Identity given to the constructor still gets probed for EPS."""
    await hybrid.async_update()

    mock_modbus_unit.read_events.clear()
    device = SofarInverter(
        mock_modbus_unit,
        serial_number=HYBRID_SERIAL,
        model="HYDxxKTL-3P",
        inverter_type=HYBRID | X3 | GEN | BAT_BTS,
        read_pm=True,
    )
    await device._async_setup()

    # PV mask, rating, EPS probe, tower probe, meter mask, event log,
    # battery config mask, settings mask; never the serial.
    assert [e.address for e in mock_modbus_unit.read_events] == [
        0x0580,
        0x06ED,
        0x0504,
        0x9007,
        0x0680,
        0x1480,
        0x1040,
        0x1100,
    ]
    assert device.serial_number == HYBRID_SERIAL
    assert device.model == "HYDxxKTL-3P"
    assert device.inverter_type == hybrid.inverter_type
    assert device._readings == hybrid._readings
    assert device._settings == hybrid._settings


def _identity_reads(unit: MockModbusUnit) -> int:
    return sum(e.address == 0x0445 for e in unit.read_events)


async def test_a_poll_never_reads_the_identity_unasked(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.async_update()
    await hybrid.async_update_readings()
    assert _identity_reads(mock_modbus_unit) == 0
    assert hybrid.identity.software_version is None


async def test_reading_the_identity_gives_the_versions(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.async_read_identity()
    assert hybrid.identity.hardware_version == "V1"
    assert hybrid.identity.software_version == "V210"
    assert _identity_reads(mock_modbus_unit) == 1


async def test_identity_retries_after_one_failure(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A transient blip is ridden out within the same call."""
    fail_then(monkeypatch, mock_modbus_unit, 0x044D, ServerDeviceFailureError(), None)
    await hybrid.async_read_identity()
    assert hybrid.identity.hardware_version == "V1"
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_an_unreadable_identity_warns_and_never_raises(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_modbus_unit.fail_read(0x044D, ServerDeviceFailureError())
    await hybrid.async_read_identity()

    assert hybrid.identity.software_version is None
    assert _identity_reads(mock_modbus_unit) == 3
    (warning,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert warning.name == "sofar_modbus.device"
    assert warning.getMessage().startswith(
        "Inverter SP1ES12345678: could not read identity after 3 tries: "
    )


async def test_a_later_answering_poll_reads_a_missing_identity(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_modbus_unit.fail_read(0x044D, ServerDeviceFailureError())
    await hybrid.async_read_identity()
    mock_modbus_unit.read_events.clear()
    caplog.clear()

    await hybrid.async_update_readings()  # still failing: one try, quietly
    assert _identity_reads(mock_modbus_unit) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    mock_modbus_unit.fail_read(0x044D, None)
    await hybrid.async_update_settings()
    assert hybrid.identity.software_version == "V210"

    mock_modbus_unit.read_events.clear()
    await hybrid.async_update_readings()
    assert _identity_reads(mock_modbus_unit) == 0


async def test_a_poll_nothing_answered_does_not_ask_for_the_identity(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """An inverter answering nothing would only add a wait."""
    await hybrid.async_update_readings()
    mock_modbus_unit.fail_read(0x044D, ServerDeviceFailureError())
    await hybrid.async_read_identity()
    mock_modbus_unit.fail_requests(IllegalDataAddressError())
    mock_modbus_unit.read_events.clear()

    await hybrid.async_update_readings()

    assert len(mock_modbus_unit.read_events) == len(hybrid.readings_components)


async def test_state_and_faults(hybrid: SofarInverter) -> None:
    await hybrid.async_update()
    assert hybrid.state.system_state is SystemState.GRID_CONNECTED
    assert hybrid.state.fault_1 == Fault1(0)  # 0 decodes to the empty flag
    assert (
        hybrid.state.fault_5
        == Fault5.ID069_PV_OVERVOLTAGE | Fault5.ID070_BATTERY_OVER_VOLTAGE
    )
    assert hybrid.state.fault_13 == Fault13.ID193_STRING_FUSE_OPEN_CIRCUIT_1_1
    assert hybrid.state.fault_19 == Fault19.ID289_COMBINER_OC_17
    assert hybrid.state.fault_20 == 7  # reserved, no bits assigned
    assert hybrid.state.fault_30 == Fault30.ID465_DCDC_FAULT
    assert hybrid.state.waiting_time == 30
    assert hybrid.state.inverter_temperature_1 == 45
    assert hybrid.state.heatsink_temperature_6 == 48
    assert hybrid.state.module_temperature_1 == -10  # signed
    assert hybrid.state.module_temperature_3 == 33
    assert hybrid.state.generation_time_today == 15
    assert hybrid.state.generation_time_total == 100
    assert hybrid.state.service_time_total == 200
    assert hybrid.state.insulation_resistance == 500
    assert {fault.key for fault in hybrid.state.active_faults} == {
        "pv_overvoltage",
        "battery_over_voltage",
        "string_fuse_open_circuit_1_1",
        "combiner_oc_17",
        "dcdc_fault",
    }


async def test_rated_power(hybrid: SofarInverter) -> None:
    await hybrid.async_update()
    assert hybrid.rating.rated_power == pytest.approx(15.0)


async def test_rated_power_zero_is_unavailable(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """A raw 0 is not a real nameplate rating; it decodes as unknown."""
    mock_modbus_unit.holding[0x06ED] = 0
    await hybrid.rating.async_update()
    assert hybrid.rating.rated_power is None


async def test_identity_and_clock(hybrid: SofarInverter) -> None:
    await hybrid.identity.async_update()
    assert hybrid.identity.serial_number == HYBRID_SERIAL
    assert hybrid.identity.hardware_version == "V1"
    assert hybrid.identity.software_version == "V210"
    assert hybrid.identity.rtc == datetime(2025, 8, 12, 14, 30, 5)


async def test_a_blank_clock_reads_as_no_value(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """Month 0 is not a date; the property says so rather than raising."""
    mock_modbus_unit.holding[0x042D] = 0
    await hybrid.identity.async_update()
    assert hybrid.identity.serial_number == HYBRID_SERIAL
    assert hybrid.identity.rtc is None


async def test_grid_output(hybrid: SofarInverter) -> None:
    await hybrid.async_update()
    grid = hybrid.grid
    assert grid.grid_frequency == pytest.approx(50.01)
    assert grid.active_power_output_total == pytest.approx(12.34)
    assert grid.reactive_power_output_total == pytest.approx(-1.0)  # signed
    assert grid.apparent_power_output_total == pytest.approx(12.5)
    assert grid.voltage_l1 == pytest.approx(230.1)
    assert grid.current_output_l1 == pytest.approx(5.43)
    assert grid.power_factor_output_l1 == pytest.approx(0.998)
    assert grid.voltage_line_l3 == pytest.approx(398.1)
    assert grid.active_power_pcc_total_wide == pytest.approx(2.0)
    assert grid.power_factor_output_total == pytest.approx(0.995)


async def test_the_eps_probe_detects_presence(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A hybrid inverter that answers the off-grid block gets EPS set."""
    mock_modbus_unit.holding.update(HOLDING)
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)
    report = await inverter.async_update()
    assert inverter.offgrid.offgrid_frequency == pytest.approx(49.98)
    assert "offgrid" in report.updated
    assert EPS in inverter.inverter_type


@pytest.mark.parametrize(
    "error",
    [IllegalFunctionError(), IllegalDataAddressError(), IllegalDataValueError()],
)
async def test_the_eps_probe_detects_absence(
    mock_modbus_unit: MockModbusUnit, error: Exception
) -> None:
    """Any refusal means the off-grid block does not exist."""
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.fail_read(0x0504, error)
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)
    report = await inverter.async_update()
    assert inverter.offgrid.offgrid_frequency is None
    assert "offgrid" not in report.updated
    assert EPS not in inverter.inverter_type


async def test_the_eps_probe_is_skipped_for_a_pv_only_inverter(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A PV-only inverter can never have EPS, so it is never probed."""
    mock_modbus_unit.holding.update(HOLDING)
    inverter = SofarInverter(
        mock_modbus_unit, serial_number=HYBRID_SERIAL, inverter_type=PV | X1
    )
    await inverter.async_update()
    assert not any(e.address == 0x0504 for e in mock_modbus_unit.read_events)


async def test_a_probe_failure_other_than_absence_propagates(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A real device error is not mistaken for "no EPS" and swallowed."""
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.fail_read(0x0504, ServerDeviceFailureError())
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)
    with pytest.raises(ServerDeviceFailureError):
        await inverter.async_update()
    assert inverter.readings_components == ()

    # Setup did not complete, so the next poll runs it again.
    mock_modbus_unit.fail_read(0x0504, None)
    await inverter.async_update()
    assert "offgrid" in inverter.readings_components


async def test_off_grid_three_phase(hybrid: SofarInverter) -> None:
    report = await hybrid.async_update()
    assert hybrid.offgrid.offgrid_frequency == pytest.approx(49.98)
    assert hybrid.offgrid.active_power_offgrid_total == pytest.approx(3.0)
    assert hybrid.offgrid_three_phase.offgrid_voltage_l1 == pytest.approx(229.5)
    assert hybrid.offgrid_three_phase.offgrid_voltage_l2 == pytest.approx(228.8)
    # The single-phase layout overlaps the three-phase one at 0x050A;
    # only the component matching the phase count is polled.
    assert "offgrid_single_phase" not in report.updated
    assert hybrid.offgrid_single_phase.offgrid_voltage is None


async def test_pv_strings(hybrid: SofarInverter) -> None:
    report = await hybrid.async_update()
    assert hybrid.pv_1_2.pv_voltage_1 == pytest.approx(380.5)
    assert hybrid.pv_1_2.pv_current_1 == pytest.approx(8.12)
    assert hybrid.pv_1_2.pv_power_1 == pytest.approx(3.09)
    assert hybrid.pv_1_2.pv_voltage_2 == pytest.approx(371.2)
    assert hybrid.pv_1_2.pv_power_total == pytest.approx(5.8)
    # A two-MPPT inverter never reads strings 3 and up.
    assert "pv_3" not in report.updated
    assert hybrid.pv_3.pv_voltage_3 is None


async def test_extra_mppt_strings_appear_on_a_ten_mppt_inverter(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.holding[0x059F] = 3600  # PV voltage 10 -> 360.0 V
    inverter = SofarInverter(mock_modbus_unit, serial_number="SQ1ES1000001")
    report = await inverter.async_update()
    assert inverter.model == "100kW KTLX-G4"
    for name in ("pv_3", "pv_4", "pv_5_6", "pv_7_8", "pv_9_10"):
        assert name in report.updated
    assert inverter.pv_9_10.pv_voltage_10 == pytest.approx(360.0)
    # PV-only: no battery, no hybrid-only settings.
    assert "battery_1_2" not in report.updated
    assert "charger" not in report.updated


async def test_battery_strings_and_totals(hybrid: SofarInverter) -> None:
    await hybrid.async_update()
    assert hybrid.battery_1_2.battery_voltage_1 == pytest.approx(204.8)
    assert hybrid.battery_1_2.battery_current_1 == pytest.approx(-10.0)  # signed
    assert hybrid.battery_1_2.battery_power_1 == pytest.approx(-20.0)
    assert hybrid.battery_1_2.battery_capacity_1 == 87
    assert hybrid.battery_1_2.battery_charge_cycle_1 == 412
    assert hybrid.battery_1_2.battery_voltage_2 == pytest.approx(204.4)
    assert hybrid.battery_3_8.battery_voltage_3 == pytest.approx(204.0)
    assert hybrid.battery_totals.battery_power_total == pytest.approx(-6.0)
    assert hybrid.battery_totals.battery_capacity_total == 87
    assert hybrid.battery_totals.current_battery_num == 2


async def test_a_battery_string_is_wired_once_it_reports_a_voltage(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    assert hybrid.wired_battery_strings == frozenset()

    mock_modbus_unit.holding[0x060B] = 0  # string 2 reports no voltage
    await hybrid.async_update_readings()

    assert hybrid.wired_battery_strings == {1, 3}


async def test_a_battery_string_the_model_does_not_serve_is_not_wired(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """A PV inverter's battery registers mean nothing, whatever they hold."""
    mock_modbus_unit.holding.update(HOLDING)
    inverter = SofarInverter(mock_modbus_unit, serial_number="SS2E000001")
    await inverter.battery_1_2.async_update()
    assert inverter.battery_string(1).voltage
    assert inverter.wired_battery_strings == frozenset()


async def test_energy_counters(hybrid: SofarInverter) -> None:
    await hybrid.async_update()
    assert hybrid.energy.solar_generation_today == pytest.approx(12.34)  # uint32
    assert hybrid.energy.solar_generation_total == pytest.approx(10000.0)
    assert hybrid.meter_energy.load_consumption_today == pytest.approx(9.87)
    assert hybrid.battery_energy.battery_input_energy_today == pytest.approx(5.5)


async def test_settings(hybrid: SofarInverter) -> None:
    await hybrid.async_update()
    assert hybrid.rtc_sync.sync_rtc_result is SyncRtcResult.SUCCESSFUL
    assert (
        hybrid.feed_in.feedin_limitation_mode
        is FeedInLimitationMode.ENABLED_FEED_IN_LIMITATION
    )
    assert hybrid.feed_in.feedin_max_power == pytest.approx(5000)  # raw * 100
    assert hybrid.eps.eps_control is EpsControlMode.TURN_ON_ENABLE_COLD_START
    assert hybrid.battery_active_control.battery_active_control is True
    assert hybrid.parallel.parallel_control is ParallelControlMode.AC
    assert hybrid.parallel.parallel_role is ParallelRole.PRIMARY
    assert hybrid.parallel.parallel_address == 3
    assert hybrid.battery_config.bat_config_charging_voltage == pytest.approx(256.0)
    assert hybrid.remote.remote_switch_on_off is RemoteSwitchOnOff.ON
    assert hybrid.active_power_control.power_control is PowerControlFlags.ACTIVE_POWER
    assert hybrid.active_power_control.active_power_export_limit == pytest.approx(70.0)
    assert hybrid.charger.charger_use_mode is ChargerUseMode.TIME_OF_USE
    assert hybrid.passive.passive_mode_timeout == 600
    assert (
        hybrid.passive.passive_mode_timeout_action
        is PassiveModeTimeoutAction.RETURN_TO_PREVIOUS_MODE
    )
    assert hybrid.passive.passive_mode_grid_power == -2000  # int32
    assert hybrid.passive.passive_mode_battery_power_max == 3000


# --- writes ---------------------------------------------------------


async def test_write_charger_mode(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """The mode register takes FC16 even though it is a single register."""
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    await hybrid.charger.write("charger_use_mode", ChargerUseMode.PASSIVE_MODE)
    assert [(e.address, e.values, e.function_code) for e in events] == [
        (0x1110, [3], 0x10)
    ]
    assert await mock_modbus_unit.read_holding_registers(0x1110, 1) == [3]


async def test_write_remote_switch(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.remote.write("remote_switch_on_off", RemoteSwitchOnOff.OFF)
    assert await mock_modbus_unit.read_holding_registers(0x1104, 1) == [0]


async def test_parallel_control_tells_ac_and_battery_apart(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    mock_modbus_unit.holding[0x1035] = 2
    await hybrid.async_update()
    assert hybrid.parallel.parallel_control is ParallelControlMode.AC_AND_BATTERY


async def test_parallel_address_is_validated(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.parallel.write("parallel_address", 7)
    assert await mock_modbus_unit.read_holding_registers(0x1037, 1) == [7]
    with pytest.raises(ValueError, match="outside 0-10"):
        await hybrid.parallel.write("parallel_address", 11)
    assert await mock_modbus_unit.read_holding_registers(0x1037, 1) == [7]  # unchanged


async def test_feed_in_limit_writes_both_registers(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    await hybrid.feed_in.async_write_limit(FeedInLimitationMode.DISABLED, 3000)
    assert [(e.address, e.values) for e in events] == [(0x1023, [0, 30])]
    with pytest.raises(ValueError, match="multiple of 100"):
        await hybrid.feed_in.async_write_limit(FeedInLimitationMode.DISABLED, 3050)


async def test_active_power_limit_writes_both_registers(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    await hybrid.active_power_control.async_write_active_power_limit(True, 30)
    await hybrid.active_power_control.async_write_active_power_limit(False, 80)
    assert [(e.address, e.values) for e in events] == [
        (0x1105, [int(PowerControlFlags.ACTIVE_POWER), 300]),
        (0x1105, [0, 800]),
    ]
    with pytest.raises(ValueError, match="outside 0-100"):
        await hybrid.active_power_control.async_write_active_power_limit(True, 101)


@pytest.mark.parametrize(
    ("before", "enabled", "after"),
    [(0x0A, True, 0x0B), (0x0B, False, 0x0A), (0x0B, True, 0x0B), (0x0A, False, 0x0A)],
)
async def test_active_power_limit_keeps_the_reactive_power_bits(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    before: int,
    enabled: bool,
    after: int,
) -> None:
    """The bits are read fresh: a poll may predate another client's write."""
    mock_modbus_unit.holding[0x1105] = before
    await hybrid.active_power_control.async_write_active_power_limit(enabled, 30)
    assert mock_modbus_unit.holding[0x1105] == after
    assert mock_modbus_unit.holding[0x1106] == 300


async def test_eps_control_writes_the_reserved_wait_time_as_zero(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    await hybrid.eps.async_write_control(EpsControlMode.TURN_OFF)
    assert [(e.address, e.values) for e in events] == [(0x1029, [0, 0])]


async def test_passive_mode_writes(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    await hybrid.passive.async_write_timeout(
        300, PassiveModeTimeoutAction.FORCE_STANDBY
    )
    await hybrid.passive.async_write_power(-2000, 0, 5000)
    assert [(e.address, e.values) for e in events] == [
        (0x1184, [300, 0]),
        # three signed 32-bit values, big-endian word order
        (0x1187, [0xFFFF, 0xF830, 0, 0, 0, 5000]),
    ]


@pytest.mark.parametrize("timeout", [-1, 65536])
async def test_a_passive_timeout_must_fit_its_register(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit, timeout: int
) -> None:
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    with pytest.raises(ValueError, match="outside 0-65535"):
        await hybrid.passive.async_write_timeout(
            timeout, PassiveModeTimeoutAction.FORCE_STANDBY
        )
    assert not events


async def test_the_longest_passive_timeout_is_written(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.passive.async_write_timeout(
        65535, PassiveModeTimeoutAction.FORCE_STANDBY
    )
    assert await mock_modbus_unit.read_holding_registers(0x1184, 1) == [65535]


async def test_set_time_writes_seven_registers(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """The device requires a trailing constant 1 alongside the six date parts."""
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    await hybrid.async_set_time(datetime(2025, 8, 12, 14, 30, 5))
    assert [(e.address, e.values) for e in events] == [
        (0x1004, [25, 8, 12, 14, 30, 5, 1])
    ]


@pytest.mark.parametrize(
    ("serial", "set_time", "iv_curve_scan"),
    [
        pytest.param(HYBRID_SERIAL, True, True, id="hybrid"),
        # A 4.4 KTLX-G3 acknowledges the seven-register clock write.
        pytest.param("SS2E000001", True, False, id="pv"),
        pytest.param("NOPE000000001", False, False, id="unknown"),
    ],
)
def test_which_commands_an_inverter_supports(
    mock_modbus_unit: MockModbusUnit,
    serial: str,
    set_time: bool,
    iv_curve_scan: bool,
) -> None:
    inverter = SofarInverter(mock_modbus_unit, serial_number=serial)
    assert inverter.supports_set_time is set_time
    assert inverter.supports_iv_curve_scan is iv_curve_scan


async def test_iv_curve_scan(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    events: list[WriteEvent] = []
    mock_modbus_unit.on_write(events.append)
    await hybrid.async_start_iv_curve_scan()
    assert [(e.address, e.function_code, e.values) for e in events] == [
        (0x1027, 0x10, [1])
    ]


# --- the BTS battery tower -------------------------------------------


async def test_battery_pack_is_selected_then_read(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    writes: list[WriteEvent] = []
    mock_modbus_unit.on_write(writes.append)
    pack = await hybrid.async_read_pack(pack_nr=1, group_nr=2)
    assert [(e.address, e.function_code, e.values) for e in writes] == [
        (0x9020, 0x10, [(2 << 8) | 1])
    ]
    assert pack.pack_model == "BTS5K"
    assert pack.packs_per_group == 1
    assert pack.parallel_group_count == 3
    assert pack.total_voltage == pytest.approx(51.2)
    assert pack.total_current == pytest.approx(-5.0)
    assert pack.soc == 88
    assert pack.pack_serial_number == "BTSPACK000000001"
    assert pack.cell_1_voltage == pytest.approx(3.3)
    assert pack.cell_16_voltage == pytest.approx(3.298)
    assert pack.cell_17_voltage == pytest.approx(3.301)
    assert pack.cell_24_voltage == pytest.approx(3.299)
    assert pack.pack_temperature_1 == pytest.approx(24.5)
    assert pack.pack_remaining_capacity == pytest.approx(100.0)
    assert pack.pack_time == datetime(2025, 8, 12, 14, 30, 5)
    assert pack.cell_balancing == 0b101
    assert pack.pack_total_voltage == pytest.approx(51.2)
    assert pack.pack_soc == 87
    assert pack.packs_in_group == 1
    assert pack.cells_in_pack == 24


async def test_selecting_the_pack_already_served_writes_nothing(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """A tower may reject 0x9020 while already serving the wanted pack."""
    writes: list[WriteEvent] = []
    mock_modbus_unit.on_write(writes.append)
    pack = await hybrid.async_read_pack(pack_nr=0)
    assert writes == []
    assert pack.pack_id == 0


def serve_selections(unit: MockModbusUnit) -> None:
    """Have the tower serve each pack selection as it is written."""

    def on_write(event: WriteEvent) -> None:
        if event.address == 0x9020:
            unit.holding[0x9044] = event.values[0]

    unit.on_write(on_write)


async def test_a_switching_tower_serves_the_selected_pack(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    serve_selections(mock_modbus_unit)
    pack = await hybrid.async_read_pack(pack_nr=0, group_nr=2)
    assert pack.pack_id == 2 << 8


async def test_a_slow_tower_is_given_time_to_switch(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tower switches a moment after the write, not with it."""
    selected: list[int] = []
    mock_modbus_unit.on_write(lambda event: selected.append(event.values[0]))
    waits = 0

    async def settle(_seconds: float) -> None:
        nonlocal waits
        waits += 1
        if waits == 3:
            mock_modbus_unit.holding[0x9044] = selected[-1]

    monkeypatch.setattr(battery_pack, "sleep", settle)
    pack = await hybrid.async_read_pack(pack_nr=0, group_nr=1)
    assert pack.pack_id == 1 << 8
    # Before the write, right after it, three settling, then the block.
    assert len([e for e in mock_modbus_unit.read_events if e.address == 0x9044]) == 6


async def test_a_tower_switching_with_the_write_is_read_at_once(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A frozen test clock never returns from the settle sleep."""
    serve_selections(mock_modbus_unit)
    settle = AsyncMock()
    monkeypatch.setattr(battery_pack, "sleep", settle)

    assert (await hybrid.async_read_pack(pack_nr=0, group_nr=1)).answered
    settle.assert_not_awaited()


async def test_a_tower_that_never_switches_is_read_anyway(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """The caller learns it from ``pack_id``, not from an error."""
    pack = await hybrid.async_read_pack(pack_nr=0, group_nr=1)
    assert pack.pack_id == 0
    assert (
        len([e for e in mock_modbus_unit.read_events if e.address == 0x9044])
        == 1 + 1 + battery_pack._SETTLE_STEPS + 1
    )


async def test_selecting_outside_the_addressable_range_is_refused(
    hybrid: SofarInverter,
) -> None:
    """The inquiry word gives pack and group four bits each, not eight."""
    with pytest.raises(ValueError, match="battery pack 16 is outside 0-15"):
        await hybrid.async_read_pack(pack_nr=16)
    with pytest.raises(ValueError, match="battery group 16 is outside 0-15"):
        await hybrid.async_read_pack(pack_nr=0, group_nr=16)


async def test_the_battery_tower_is_never_part_of_a_poll(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """Packs share one register block, so a poll cannot read them all."""
    await hybrid.async_ensure_setup()
    mock_modbus_unit.read_events.clear()
    report = await hybrid.async_update()
    assert "battery_pack" not in report.updated
    assert not any(b.address >= 0x9000 for b in mock_modbus_unit.read_events)


# --- what detection, setup and the tower log -------------------------


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "sofar_modbus.device"]


async def test_detection_and_setup_log_what_they_found(
    mock_modbus_unit: MockModbusUnit, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="sofar_modbus")
    mock_modbus_unit.holding.update(HOLDING)
    inverter = await SofarInverter.async_detect(mock_modbus_unit, read_pm=True)
    await inverter.async_update()

    assert _logged(caplog) == [
        "Serial SP1ES12345678 identifies as GEN|X3|HYBRID|BAT_BTS, model HYDxxKTL-3P",
        "Inverter SP1ES12345678 answers the off-grid block",
        "Inverter SP1ES12345678: the battery tower block lays out no packs, "
        "dropping it",
        "Inverter SP1ES12345678 publishes no usable mask for 0x0688, "
        "keeping meter_energy",
        "Inverter SP1ES12345678 does not declare 0x105B in its mask, "
        "dropping battery_charge_cutoff",
        "Inverter SP1ES12345678 does not declare 0x112B in its mask, dropping self_use",
        "Inverter SP1ES12345678 is GEN|X3|HYBRID|EPS|PM|BAT_BTS, model HYDxxKTL-3P; "
        "readings: state, grid, offgrid, offgrid_three_phase, pv_1_2, "
        "battery_1_2, battery_3_8, battery_totals, energy, meter_energy, "
        "battery_energy, fault_log; "
        "settings: rtc_sync, feed_in, eps, battery_active_control, parallel, "
        "battery_config_id, battery_config, remote, active_power_control, "
        "charger, passive",
    ]


async def test_an_unknown_serial_is_logged(
    mock_modbus_unit: MockModbusUnit, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="sofar_modbus")
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.holding[0x0445] = ascii_words("NOPE000000001", 7)
    inverter = await SofarInverter.async_detect(mock_modbus_unit)
    await inverter.async_update()

    assert _logged(caplog)[0] == "Serial NOPE000000001 matches no known model"


async def test_a_refused_off_grid_block_is_logged(
    mock_modbus_unit: MockModbusUnit, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="sofar_modbus")
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.fail_read(0x0504, IllegalDataAddressError())
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)
    await inverter.async_update()

    assert _logged(caplog)[1].startswith(
        "Inverter SP1ES12345678 refuses the off-grid block: "
    )


async def test_a_pack_starting_and_stopping_to_answer_is_logged(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only a change is news; a pack that keeps answering logs once."""
    await hybrid.async_update()
    caplog.set_level(logging.DEBUG, logger="sofar_modbus")
    await hybrid.async_read_pack(pack_nr=0)
    await hybrid.async_read_pack(pack_nr=0)
    mock_modbus_unit.fail_read(0x9007, ModbusTimeoutError("no answer"))
    for _ in range(2):
        with pytest.raises(ModbusTimeoutError):
            await hybrid.async_read_pack(pack_nr=0)
    mock_modbus_unit.fail_read(0x9007, None)
    await hybrid.async_read_pack(pack_nr=0)

    assert _logged(caplog) == [
        "Inverter SP1ES12345678: battery pack 0 of group 0 answers",
        "Inverter SP1ES12345678: battery pack 0 of group 0 does not answer: "
        "ModbusTimeoutError('no answer')",
        "Inverter SP1ES12345678: battery pack 0 of group 0 answers",
    ]


async def test_a_pack_the_tower_did_not_switch_to_is_logged_as_silent(
    hybrid: SofarInverter, caplog: pytest.LogCaptureFixture
) -> None:
    """The block still answers, but with another pack's values."""
    await hybrid.async_update()
    caplog.set_level(logging.DEBUG, logger="sofar_modbus")
    await hybrid.async_read_pack(pack_nr=1, group_nr=2)

    assert _logged(caplog) == [
        "Inverter SP1ES12345678: battery pack 1 of group 2 does not answer: "
        "the tower serves pack 0 of group 0"
    ]


async def test_a_dead_link_says_nothing_about_a_pack(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await hybrid.async_update()
    await hybrid.async_read_pack(pack_nr=0)
    caplog.set_level(logging.DEBUG, logger="sofar_modbus")
    mock_modbus_unit.fail_requests(ModbusConnectionError("link down"))
    with pytest.raises(ModbusConnectionError):
        await hybrid.async_read_pack(pack_nr=0)

    assert _logged(caplog) == []

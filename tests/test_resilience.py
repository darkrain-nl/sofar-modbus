"""One failing block never drags the rest of the poll down."""

from __future__ import annotations

import pytest
from modbus_connection import (
    IllegalDataAddressError,
    ModbusConnectionError,
    ModbusTimeoutError,
    ServerDeviceBusyError,
)
from modbus_connection.mock import MockModbusUnit

from sofar_modbus import SofarInverter

from .conftest import HOLDING, HYBRID_SERIAL, fail_then

STATE_REGISTER = 0x0404
GRID_REGISTER = 0x0484


async def test_a_failed_component_leaves_the_rest_fresh(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.async_update()
    before = hybrid.grid.active_power_output_total

    mock_modbus_unit.holding[0x0485] = 4321  # grid power changes on the device
    mock_modbus_unit.holding[0x0684] = [0, 2000]  # so does solar generation
    mock_modbus_unit.fail_read(0x0484, ModbusTimeoutError("slow grid block"))
    report = await hybrid.async_update()

    assert not report.complete
    assert set(report.failed) == {"grid"}
    assert isinstance(report.failed["grid"], ModbusTimeoutError)
    assert "energy" in report.updated
    assert hybrid.grid.active_power_output_total == before
    assert hybrid.energy.solar_generation_today == 20.0


async def test_listeners_fire_at_the_end_and_only_for_fresh_components(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.async_update()
    seen: list[int] = []
    hybrid.energy.add_update_listener(
        lambda: seen.append(len(mock_modbus_unit.read_events))
    )
    hybrid.grid.add_update_listener(lambda: seen.append(-1))

    mock_modbus_unit.fail_read(0x0484, ModbusTimeoutError("slow grid block"))
    mock_modbus_unit.read_events.clear()
    await hybrid.async_update()

    # One notification after the whole poll; none for the failure.
    assert seen == [len(mock_modbus_unit.read_events)]


async def test_a_dead_link_raises_instead_of_reporting(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.async_update()
    mock_modbus_unit.fail_requests(ModbusConnectionError("link down"))
    with pytest.raises(ModbusConnectionError):
        await hybrid.async_update()


async def test_every_component_refreshes_on_a_healthy_device(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    report = await hybrid.async_update()
    assert report.complete
    assert report.failed == {}
    assert {"state", "grid", "energy", "battery_totals"} <= report.updated
    assert "battery_pack" not in report.updated


async def test_a_failed_setup_still_raises(mock_modbus_unit: MockModbusUnit) -> None:
    """Setup decides what a poll reads; without it nothing is partial."""
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.fail_read(0x06ED, ModbusTimeoutError("no rating"))
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)
    with pytest.raises(ModbusTimeoutError):
        await inverter.async_update()


async def test_a_first_component_losing_one_reply_keeps_the_poll(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    fail_then(
        monkeypatch,
        mock_modbus_unit,
        STATE_REGISTER,
        ModbusTimeoutError("reply lost"),
        None,
    )

    assert (await hybrid.async_update_readings()).complete


async def test_an_inverter_that_answers_again_gets_its_leeway_back(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    mock_modbus_unit.fail_requests(ModbusTimeoutError("inverter asleep"))
    with pytest.raises(ModbusTimeoutError):
        await hybrid.async_update_readings()
    mock_modbus_unit.fail_requests(None)
    await hybrid.async_update_readings()
    fail_then(
        monkeypatch,
        mock_modbus_unit,
        STATE_REGISTER,
        ModbusTimeoutError("reply lost"),
        None,
    )

    assert (await hybrid.async_update_readings()).complete


async def test_a_refusal_on_the_first_component_is_still_contained(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """An exception response proves the inverter is there, so the poll goes on."""
    await hybrid.async_update()

    mock_modbus_unit.fail_read(STATE_REGISTER, IllegalDataAddressError())
    report = await hybrid.async_update()

    assert set(report.failed) == {"state"}
    assert "grid" in report.updated


async def test_the_same_timeout_inside_a_full_update_is_contained(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """The readings already answered, so the inverter is not silent after all."""
    await hybrid.async_update()

    mock_modbus_unit.fail_read(0x100A, ModbusTimeoutError("slow rtc_sync block"))
    report = await hybrid.async_update()

    assert set(report.failed) == {"rtc_sync"}
    assert "state" in report.updated


async def test_a_component_failing_once_is_read_again_in_the_same_poll(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A value only changes here if the retry actually read it."""
    await hybrid.async_update()
    mock_modbus_unit.holding[0x0485] = 4321
    fail_then(
        monkeypatch, mock_modbus_unit, GRID_REGISTER, ServerDeviceBusyError(), None
    )
    report = await hybrid.async_update_readings()

    assert report.failed == {}
    assert "grid" in report.updated
    assert hybrid.grid.active_power_output_total == 43.21


async def test_only_a_component_failing_both_attempts_is_reported(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    await hybrid.async_update()
    mock_modbus_unit.fail_read(GRID_REGISTER, ServerDeviceBusyError())
    mock_modbus_unit.read_events.clear()
    report = await hybrid.async_update_readings()

    assert set(report.failed) == {"grid"}
    grid_reads = [e for e in mock_modbus_unit.read_events if e.address == 0x0484]
    assert len(grid_reads) == 2


async def test_the_link_dying_on_the_retry_fails_the_poll(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    fail_then(
        monkeypatch,
        mock_modbus_unit,
        0x0688,  # meter_energy
        ServerDeviceBusyError(),
        ModbusConnectionError("link dropped"),
    )
    with pytest.raises(ModbusConnectionError):
        await hybrid.async_update_readings()


async def test_a_poll_nothing_answered_is_not_retried(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """A retry would only double what a dead inverter costs."""
    await hybrid.async_update()
    mock_modbus_unit.fail_requests(IllegalDataAddressError())
    mock_modbus_unit.read_events.clear()
    report = await hybrid.async_update_readings()

    assert not report.updated
    assert set(report.failed) == set(hybrid.readings_components)
    assert len(mock_modbus_unit.read_events) == len(hybrid.readings_components)


async def test_a_retried_component_notifies_once_after_the_retry(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    seen: list[str] = []
    hybrid.grid.add_update_listener(lambda: seen.append("grid"))
    hybrid.energy.add_update_listener(
        lambda: seen.append(f"energy after {len(mock_modbus_unit.read_events)}")
    )
    fail_then(
        monkeypatch, mock_modbus_unit, GRID_REGISTER, ServerDeviceBusyError(), None
    )
    mock_modbus_unit.read_events.clear()
    await hybrid.async_update_readings()

    assert seen == ["grid", f"energy after {len(mock_modbus_unit.read_events)}"]

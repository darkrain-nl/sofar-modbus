"""A silent inverter behind an open link raises its own error."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from modbus_connection import (
    GatewayTargetError,
    IllegalDataAddressError,
    ModbusTimeoutError,
)
from modbus_connection.mock import MockModbusConnection, MockModbusUnit

from sofar_modbus import (
    BatteryTowerSilentError,
    InverterSilentError,
    SilentError,
    SofarInverter,
    UpdateReport,
)

from .conftest import HOLDING, HYBRID_SERIAL, drop_link_on_read, fail_then

STATE_REGISTER = 0x0404
GRID_REGISTER = 0x0484
OFFGRID_REGISTER = 0x0504
OFFGRID_THREE_PHASE_REGISTER = 0x050A
PV_REGISTER = 0x0584
BATTERY_TOTALS_REGISTER = 0x0667
ENERGY_REGISTER = 0x0684
METER_ENERGY_REGISTER = 0x0688
RATING_REGISTER = 0x06ED
SERIAL_REGISTER = 0x0445

THREE_IN_A_ROW = (GRID_REGISTER, OFFGRID_REGISTER, OFFGRID_THREE_PHASE_REGISTER)

POLLS = [
    SofarInverter.async_update_readings,
    SofarInverter.async_update_settings,
    SofarInverter.async_update,
]


def answer_with(
    monkeypatch: pytest.MonkeyPatch, unit: MockModbusUnit, errors: dict[int, Exception]
) -> None:
    """Fail every read, with ``errors`` per address and a gateway error else."""

    async def read(address: int, count: int) -> list[int]:
        raise errors.get(address, GatewayTargetError())

    monkeypatch.setattr(unit, "read_holding_registers", read)


@pytest.mark.parametrize("poll", POLLS)
async def test_timeouts_alone_on_an_open_link_are_silence(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    poll: Callable[[SofarInverter], Awaitable[UpdateReport]],
) -> None:
    await hybrid.async_update()
    timeout = ModbusTimeoutError("inverter asleep")
    mock_modbus_unit.fail_requests(timeout)

    with pytest.raises(InverterSilentError, match="inverter asleep") as info:
        await poll(hybrid)

    assert info.value.__cause__ is timeout
    assert hybrid.connected


@pytest.mark.parametrize("poll", POLLS)
async def test_a_silent_inverter_costs_one_run_then_one_timeout_a_poll(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    poll: Callable[[SofarInverter], Awaitable[UpdateReport]],
) -> None:
    """The first component probes only an inverter already found silent."""
    await hybrid.async_update()
    mock_modbus_unit.fail_requests(ModbusTimeoutError("inverter asleep"))
    timeouts = []
    for _ in range(3):
        mock_modbus_unit.read_events.clear()
        with pytest.raises(InverterSilentError):
            await poll(hybrid)
        timeouts.append(len(mock_modbus_unit.read_events))

    assert timeouts == [4, 1, 1]


async def test_a_timeout_during_setup_on_an_open_link_is_silence(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.fail_read(RATING_REGISTER, ModbusTimeoutError("no rating"))
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)

    with pytest.raises(InverterSilentError):
        await inverter.async_update_readings()


@pytest.mark.parametrize("poll", [*POLLS, SofarInverter.async_update_packs])
@pytest.mark.parametrize(
    "serial_number",
    [
        pytest.param(HYBRID_SERIAL, id="pv_tier"),
        pytest.param("NOPE000000001", id="detect_type"),
    ],
)
async def test_a_gateway_during_setup_on_an_open_link_is_silence(
    mock_modbus_unit: MockModbusUnit,
    poll: Callable[[SofarInverter], Awaitable[UpdateReport]],
    serial_number: str,
) -> None:
    gateway = GatewayTargetError()
    mock_modbus_unit.fail_requests(gateway)
    inverter = SofarInverter(mock_modbus_unit, serial_number=serial_number)

    with pytest.raises(InverterSilentError) as info:
        await poll(inverter)

    assert info.value.__cause__ is gateway


async def test_a_gateway_rating_during_setup_is_silence(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    mock_modbus_unit.holding.update(HOLDING)
    mock_modbus_unit.fail_read(RATING_REGISTER, GatewayTargetError())
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)

    with pytest.raises(InverterSilentError):
        await inverter.async_update_readings()


async def test_a_gateway_during_setup_on_a_closed_link_stays_raw(
    mock_modbus_connection: MockModbusConnection,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_modbus_unit.fail_requests(GatewayTargetError())
    drop_link_on_read(monkeypatch, mock_modbus_connection, mock_modbus_unit)
    inverter = SofarInverter(mock_modbus_unit, serial_number=HYBRID_SERIAL)

    with pytest.raises(GatewayTargetError):
        await inverter.async_update_readings()


async def test_a_timeout_that_closes_the_link_stays_a_plain_timeout(
    hybrid: SofarInverter,
    mock_modbus_connection: MockModbusConnection,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    drop_link_on_read(monkeypatch, mock_modbus_connection, mock_modbus_unit)
    mock_modbus_unit.fail_requests(ModbusTimeoutError("adapter gone"))

    with pytest.raises(ModbusTimeoutError) as info:
        await hybrid.async_update_readings()

    assert type(info.value) is ModbusTimeoutError


async def test_a_timeout_after_an_answer_stays_a_plain_timeout(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """Something answered, so the inverter is not silent."""
    await hybrid.async_update()
    mock_modbus_unit.fail_read(GRID_REGISTER, ModbusTimeoutError("slow grid block"))

    report = await hybrid.async_update_readings()

    assert type(report.failed["grid"]) is ModbusTimeoutError


async def test_a_link_that_hangs_mid_poll_is_silence(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """Four known components in a row time out, so the rest is not read."""
    await hybrid.async_update()
    for address in (*THREE_IN_A_ROW, PV_REGISTER):
        mock_modbus_unit.fail_read(address, ModbusTimeoutError("stick hung"))
    mock_modbus_unit.read_events.clear()

    with pytest.raises(InverterSilentError, match="stick hung"):
        await hybrid.async_update_readings()

    assert [event.address for event in mock_modbus_unit.read_events] == [
        STATE_REGISTER,
        0x0434,
        GRID_REGISTER,
        OFFGRID_REGISTER,
        OFFGRID_THREE_PHASE_REGISTER,
        PV_REGISTER,
    ]
    assert hybrid.connected


async def test_a_lossy_link_keeps_the_poll(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """Three timeouts in a row are lost replies, not a hung link."""
    await hybrid.async_update()
    for address in THREE_IN_A_ROW:
        mock_modbus_unit.fail_read(address, ModbusTimeoutError("reply lost"))

    report = await hybrid.async_update_readings()

    assert set(report.failed) == {"grid", "offgrid", "offgrid_three_phase"}
    assert "pv_1_2" in report.updated


async def test_blocks_that_never_answered_may_time_out_in_a_row(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """A model's absent blocks time out on every poll, which is no hang."""
    mock_modbus_unit.fail_read(ENERGY_REGISTER, ModbusTimeoutError("absent"))
    mock_modbus_unit.fail_read(METER_ENERGY_REGISTER, ModbusTimeoutError("absent"))
    await hybrid.async_update_readings()

    report = await hybrid.async_update_readings()

    assert set(report.failed) == {"energy", "meter_energy"}


async def test_an_answer_breaks_a_run_of_timeouts(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    for address in THREE_IN_A_ROW:
        mock_modbus_unit.fail_read(address, ModbusTimeoutError("slow block"))
    fail_then(
        monkeypatch,
        mock_modbus_unit,
        BATTERY_TOTALS_REGISTER,
        ModbusTimeoutError("slow once"),
        None,
    )

    report = await hybrid.async_update_readings()

    assert set(report.failed) == {"grid", "offgrid", "offgrid_three_phase"}


async def test_a_retry_does_not_take_its_failures_for_a_run(
    hybrid: SofarInverter, mock_modbus_unit: MockModbusUnit
) -> None:
    """Failures apart in the poll sit side by side in its retry."""
    await hybrid.async_update()
    for address in (*THREE_IN_A_ROW, BATTERY_TOTALS_REGISTER):
        mock_modbus_unit.fail_read(address, ModbusTimeoutError("slow block"))

    report = await hybrid.async_update_readings()

    assert set(report.failed) == {
        "grid",
        "offgrid",
        "offgrid_three_phase",
        "battery_totals",
    }


async def test_detection_on_an_open_link_raises_silence(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    mock_modbus_unit.fail_read(SERIAL_REGISTER, ModbusTimeoutError("asleep"))

    with pytest.raises(InverterSilentError):
        await SofarInverter.async_detect(mock_modbus_unit)


async def test_detection_keeps_a_gateway_error(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """The config flow reports a gateway error as is."""
    mock_modbus_unit.fail_requests(GatewayTargetError())

    with pytest.raises(GatewayTargetError):
        await SofarInverter.async_detect(mock_modbus_unit)


@pytest.mark.parametrize("poll", POLLS)
@pytest.mark.parametrize(
    "errors",
    [
        pytest.param({}, id="gateway"),
        pytest.param({GRID_REGISTER: ModbusTimeoutError("no grid")}, id="with_timeout"),
    ],
)
async def test_a_silent_gateway_poll_raises(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
    poll: Callable[[SofarInverter], Awaitable[UpdateReport]],
    errors: dict[int, Exception],
) -> None:
    await hybrid.async_update()
    answer_with(monkeypatch, mock_modbus_unit, errors)

    with pytest.raises(InverterSilentError) as info:
        await poll(hybrid)

    assert isinstance(info.value.__cause__, ExceptionGroup)


async def test_a_refusal_proves_the_inverter_is_there(
    hybrid: SofarInverter,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    answer_with(
        monkeypatch, mock_modbus_unit, {GRID_REGISTER: IllegalDataAddressError()}
    )

    report = await hybrid.async_update_readings()

    assert not report.updated
    assert isinstance(report.failed["grid"], IllegalDataAddressError)


async def test_a_silent_gateway_poll_on_a_closed_link_raises_a_plain_timeout(
    hybrid: SofarInverter,
    mock_modbus_connection: MockModbusConnection,
    mock_modbus_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await hybrid.async_update()
    mock_modbus_unit.fail_requests(GatewayTargetError())
    drop_link_on_read(monkeypatch, mock_modbus_connection, mock_modbus_unit)

    with pytest.raises(ModbusTimeoutError) as info:
        await hybrid.async_update_readings()

    assert type(info.value) is ModbusTimeoutError
    assert isinstance(info.value.__cause__, ExceptionGroup)


async def test_an_empty_poll_reports(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """An unknown serial without masks polls nothing at all."""
    mock_modbus_unit.holding.update(HOLDING)
    inverter = SofarInverter(mock_modbus_unit, serial_number="NOPE000000001")

    report = await inverter.async_update_readings()

    assert report == UpdateReport()


def test_every_silence_is_one_catchable_timeout() -> None:
    assert issubclass(InverterSilentError, SilentError)
    assert issubclass(BatteryTowerSilentError, SilentError)
    assert issubclass(SilentError, ModbusTimeoutError)
    assert not issubclass(BatteryTowerSilentError, InverterSilentError)

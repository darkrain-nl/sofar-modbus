"""The G1 map, pinned to literal words dumped from two units in #122."""

from __future__ import annotations

import pytest
from modbus_connection import (
    GatewayTargetError,
    IllegalDataAddressError,
    ModbusDesyncError,
    ModbusProtocolError,
    ModbusTimeoutError,
)
from modbus_connection.mock import MockModbusConnection, MockModbusUnit

from sofar_modbus import (
    FAULTS_BY_ID,
    FaultCategory,
    InverterSilentError,
    SofarLegacyInverter,
)
from sofar_modbus.legacy import (
    LEGACY_FAULTS,
    LEGACY_FAULTS_BY_ID,
    LegacyFault1,
    PvRunMode,
    identify,
)
from sofar_modbus.legacy.device import MESSAGE_SPACING
from sofar_modbus.legacy.pv import _REGISTER_FAULTS
from sofar_modbus.variants import PV, X1, X3, InverterType

from .conftest import drop_link_on_read

# Input registers 0x2000-0x200F (the identity record), as each inverter
# answered them on 2026-12-19.
KTLX_IDENTITY_WORDS = [
    0x0001, 0x5346, 0x3445, 0x5330, 0x3035, 0x4C38, 0x4537, 0x3738,
    0x5633, 0x3030, 0x5631, 0x3030, 0x5633, 0x3030, 0x5633, 0x3030,
]  # fmt: skip
TLG3_IDENTITY_WORDS = [
    0x000B, 0x5341, 0x3345, 0x5332, 0x3136, 0x4E41, 0x5832, 0x3936,
    0x5633, 0x3635, 0x5632, 0x3030, 0x5633, 0x3635, 0x5633, 0x3635,
]  # fmt: skip

# Holding registers 0x0000-0x0020, as each inverter answered them.
KTLX_HOLDING_WORDS = [
    0x0002, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x1650, 0x0032,
    0x034A, 0x0000, 0x001B, 0x0000, 0x001A, 0xFFC0, 0x1386, 0x0940,
    0x0063, 0x0954, 0x0064, 0x0944, 0x0063, 0x0000, 0x839B, 0x0000,
    0x68FB, 0x00A5, 0x0167, 0x001D, 0x002B, 0x1958, 0x1645, 0x0353,
    0x003C,
]  # fmt: skip
TLG3_HOLDING_WORDS = [
    0x0002, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x04B6, 0x003F,
    0x0000, 0x0000, 0x0007, 0x0000, 0x0006, 0x0000, 0x1385, 0x094E,
    0x0026, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x186E, 0x0000,
    0x3455, 0x0031, 0x0252, 0x001E, 0x002E, 0x0EB6, 0x0000, 0x0000,
    0x003C,
]  # fmt: skip


def _load(unit: MockModbusUnit, serial: list[int], holding: list[int]) -> None:
    unit.load_raw(
        {
            "input": {0x2000 + offset: word for offset, word in enumerate(serial)},
            "holding": dict(enumerate(holding)),
        }
    )


@pytest.fixture
def ktlx_unit(mock_modbus_unit: MockModbusUnit) -> MockModbusUnit:
    """The three-phase KTL-X, as dumped."""
    _load(mock_modbus_unit, KTLX_IDENTITY_WORDS, KTLX_HOLDING_WORDS)
    return mock_modbus_unit


@pytest.fixture
def tlg3_unit(mock_modbus_unit: MockModbusUnit) -> MockModbusUnit:
    """The single-phase TL-G3, as dumped."""
    _load(mock_modbus_unit, TLG3_IDENTITY_WORDS, TLG3_HOLDING_WORDS)
    return mock_modbus_unit


def test_identify_keys_on_the_family() -> None:
    assert identify("SF4ES005L8E778") == (PV | X3, "KTL-X")
    assert identify("SA3ES216NAX296") == (PV | X1, "TL-G3")
    assert identify("ZA3ES216NAX296") == (PV | X1, "TL-G3")
    assert identify("SH1ES005L8E778") == (PV | X1, None)
    assert identify("SM1ES005L8E778") == (InverterType(0), None)
    assert identify("WHAT") == (InverterType(0), None)


@pytest.mark.parametrize(
    ("serial", "model", "pv_inputs"),
    [
        ("SF4ES005L8E778", "KTL-X", 2),
        ("SA3ES216NAX296", "TL-G3", 1),
        ("SA1ES216NAX296", None, 1),
        ("SJ2X1234", None, 2),
        ("WHAT", None, 2),
    ],
)
def test_serial_prefix_names_the_model_series(
    mock_modbus_unit: MockModbusUnit, serial: str, model: str | None, pv_inputs: int
) -> None:
    inverter = SofarLegacyInverter(mock_modbus_unit, serial_number=serial)
    assert inverter.model == model
    assert inverter.pv_inputs == pv_inputs


async def test_identity_record_holds_the_versions(ktlx_unit: MockModbusUnit) -> None:
    inverter = await SofarLegacyInverter.async_detect(ktlx_unit)
    identity = inverter.identity
    assert identity.production_code == 0x0001
    assert identity.software_version == "V300"
    assert identity.hardware_version == "V100"
    assert identity.dsp_version == "V300"
    assert identity.vice_dsp_version == "V300"


@pytest.mark.parametrize(
    ("fixture", "serial", "inverter_type", "model"),
    [
        ("ktlx_unit", "SF4ES005L8E778", PV | X3, "KTL-X"),
        ("tlg3_unit", "SA3ES216NAX296", PV | X1, "TL-G3"),
    ],
)
async def test_detect_reads_the_serial_from_the_input_registers(
    request: pytest.FixtureRequest,
    fixture: str,
    serial: str,
    inverter_type: InverterType,
    model: str,
) -> None:
    unit: MockModbusUnit = request.getfixturevalue(fixture)
    inverter = await SofarLegacyInverter.async_detect(unit)
    assert inverter.serial_number == serial
    assert inverter.inverter_type == inverter_type
    assert not inverter.unrecognized
    assert inverter.model == model
    assert [(e.register_type, e.address, e.count) for e in unit.read_events] == [
        ("input", 0x2000, 16)
    ]


async def test_three_phase_values(ktlx_unit: MockModbusUnit) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    report = await inverter.async_update()
    assert report.updated == {"pv"}
    pv = inverter.pv
    assert pv.run_mode is PvRunMode.NORMAL
    assert [pv.fault_1, pv.fault_2, pv.fault_3, pv.fault_4, pv.fault_5] == [0] * 5
    assert pv.pv_voltage_1 == pytest.approx(571.2)
    assert pv.pv_current_1 == pytest.approx(0.50)
    assert pv.pv_voltage_2 == pytest.approx(84.2)
    assert pv.pv_current_2 == pytest.approx(0.0)
    assert pv.pv_power_1 == pytest.approx(0.27)
    assert pv.pv_power_2 == pytest.approx(0.0)
    assert pv.pv_power_total == pytest.approx(0.27)
    assert pv.active_power == pytest.approx(0.26)
    assert pv.reactive_power == pytest.approx(-0.64)  # signed
    assert pv.grid_frequency == pytest.approx(49.98)
    assert pv.voltage_r == pytest.approx(236.8)
    assert pv.current_r == pytest.approx(0.99)
    assert pv.voltage_s == pytest.approx(238.8)
    assert pv.current_s == pytest.approx(1.00)
    assert pv.voltage_t == pytest.approx(237.2)
    assert pv.current_t == pytest.approx(0.99)
    assert pv.total_production == 33691
    assert pv.total_time == 26875
    assert pv.today_production == pytest.approx(1.65)
    assert pv.today_time == 359
    assert pv.module_temperature == 29
    assert pv.inner_temperature == 43
    assert pv.bus_voltage == pytest.approx(648.8)
    assert pv.pv_voltage_1_check == pytest.approx(570.1)
    assert pv.pv_voltage_2_check == pytest.approx(85.1)
    assert pv.countdown == 60
    assert pv.total_production_corrected.value == 33691
    assert pv.today_production_corrected.value == pytest.approx(1.65)


async def test_single_phase_values(tlg3_unit: MockModbusUnit) -> None:
    inverter = SofarLegacyInverter(tlg3_unit, serial_number="SA3ES216NAX296")
    await inverter.async_update()
    pv = inverter.pv
    assert pv.run_mode is PvRunMode.NORMAL
    assert pv.pv_voltage_1 == pytest.approx(120.6)
    assert pv.pv_current_1 == pytest.approx(0.63)
    assert pv.pv_power_1 == pytest.approx(0.07)
    assert pv.active_power == pytest.approx(0.06)
    assert pv.reactive_power == pytest.approx(0.0)
    assert pv.grid_frequency == pytest.approx(49.97)
    assert pv.voltage_r == pytest.approx(238.2)
    assert pv.current_r == pytest.approx(0.38)
    # One map for both: the phases a single-phase inverter lacks read zero.
    assert [pv.voltage_s, pv.current_s, pv.voltage_t, pv.current_t] == [0] * 4
    assert pv.total_production == 6254
    assert pv.total_time == 13397
    assert pv.today_production == pytest.approx(0.49)
    assert pv.today_time == 594
    assert pv.module_temperature == 30
    assert pv.inner_temperature == 46
    assert pv.bus_voltage == pytest.approx(376.6)
    # This model's second processor reports no PV voltage.
    assert pv.pv_voltage_1_check == pytest.approx(0.0)


async def test_a_poll_is_one_request(ktlx_unit: MockModbusUnit) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()
    assert [(e.register_type, e.address, e.count) for e in ktlx_unit.read_events] == [
        ("holding", 0x0000, 33)
    ]


async def test_raw_holds_both_blocks_and_can_leave_the_serial_out(
    ktlx_unit: MockModbusUnit,
) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    raw = await inverter.async_read_raw()
    assert raw["input"] == {
        0x2000 + offset: word for offset, word in enumerate(KTLX_IDENTITY_WORDS)
    }
    assert raw["holding"] == dict(enumerate(KTLX_HOLDING_WORDS))
    assert "input" not in await inverter.async_read_raw(redact_serial=True)


async def test_detect_on_a_silent_inverter_says_so(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    """An unserved address times out on this generation instead of refusing."""
    mock_modbus_unit.fail_requests(ModbusTimeoutError("no answer"))
    with pytest.raises(InverterSilentError):
        await SofarLegacyInverter.async_detect(mock_modbus_unit)


async def test_detect_holds_the_gap_while_it_reads(
    ktlx_unit: MockModbusUnit, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The identity read already waits out another device's reply."""
    gaps: list[float] = []
    read = ktlx_unit.read_input_registers

    async def record(address: int, count: int) -> list[int]:
        gaps.append(ktlx_unit.message_spacing)
        return await read(address, count)

    monkeypatch.setattr(ktlx_unit, "read_input_registers", record)
    await SofarLegacyInverter.async_detect(ktlx_unit)
    assert gaps == [MESSAGE_SPACING]
    assert ktlx_unit.message_spacing == MESSAGE_SPACING


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (ModbusTimeoutError("no answer"), InverterSilentError),
        (IllegalDataAddressError(), IllegalDataAddressError),
    ],
    ids=["silent", "refused"],
)
async def test_a_failed_detect_clears_the_gap(
    mock_modbus_unit: MockModbusUnit, error: Exception, raised: type[Exception]
) -> None:
    """A unit that is not a G1 inverter keeps its own pace."""
    mock_modbus_unit.fail_requests(error)
    with pytest.raises(raised):
        await SofarLegacyInverter.async_detect(mock_modbus_unit)
    assert mock_modbus_unit.message_spacing == 0.0


async def test_a_known_inverter_holds_the_gap(ktlx_unit: MockModbusUnit) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()
    assert ktlx_unit.message_spacing == MESSAGE_SPACING


async def test_a_poll_restores_the_gap_a_failed_detect_cleared(
    ktlx_unit: MockModbusUnit,
) -> None:
    """A probe on the same unit ID, as in a reconfigure, costs one poll at most."""
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()
    ktlx_unit.fail_requests(ModbusTimeoutError("no answer"))
    with pytest.raises(InverterSilentError):
        await SofarLegacyInverter.async_detect(ktlx_unit)
    assert ktlx_unit.message_spacing == 0.0
    ktlx_unit.fail_requests(None)
    await inverter.async_update()
    assert ktlx_unit.message_spacing == MESSAGE_SPACING


async def test_a_silent_poll_says_so(ktlx_unit: MockModbusUnit) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    ktlx_unit.fail_requests(ModbusTimeoutError("no answer"))
    with pytest.raises(InverterSilentError):
        await inverter.async_update()


def _miss_once(
    monkeypatch: pytest.MonkeyPatch, unit: MockModbusUnit, error: Exception
) -> None:
    """Let the next read fail with ``error``, as one bad exchange does."""
    read = unit.read_holding_registers
    missed = False

    async def miss_first(address: int, count: int) -> list[int]:
        nonlocal missed
        if not missed:
            missed = True
            await read(address, count)
            raise error
        return await read(address, count)

    monkeypatch.setattr(unit, "read_holding_registers", miss_first)


@pytest.mark.parametrize(
    "error",
    [
        ModbusTimeoutError("no answer"),
        ModbusProtocolError("bad CRC"),
        GatewayTargetError(),
    ],
    ids=["lost", "garbled", "gateway"],
)
async def test_a_miss_after_an_answered_poll_is_retried(
    ktlx_unit: MockModbusUnit, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()
    _miss_once(monkeypatch, ktlx_unit, error)
    report = await inverter.async_update()
    assert report.updated == {"pv"}
    assert len(ktlx_unit.read_events) == 3


async def test_a_reply_that_drops_the_link_is_not_retried(
    mock_modbus_connection: MockModbusConnection,
    ktlx_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A desync closes the link; reconnecting is the caller's call."""
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()
    drop_link_on_read(monkeypatch, mock_modbus_connection, ktlx_unit)
    ktlx_unit.fail_read(0x0000, ModbusDesyncError("another exchange"))
    report = await inverter.async_update()
    assert isinstance(report.failed["pv"], ModbusDesyncError)
    assert len(ktlx_unit.read_events) == 2


@pytest.mark.parametrize("answered_before", [False, True], ids=["cold", "after_answer"])
async def test_a_gateway_error_that_stays_reads_as_asleep(
    ktlx_unit: MockModbusUnit, answered_before: bool
) -> None:
    """Some gateways answer for a sleeping inverter instead of staying silent."""
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    if answered_before:
        await inverter.async_update()
    ktlx_unit.fail_requests(GatewayTargetError())
    with pytest.raises(InverterSilentError):
        await inverter.async_update()
    assert len(ktlx_unit.read_events) == (3 if answered_before else 1)


async def test_a_silent_first_poll_is_not_retried(ktlx_unit: MockModbusUnit) -> None:
    """Until the inverter has answered, silence reads as asleep."""
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    ktlx_unit.fail_requests(ModbusTimeoutError("no answer"))
    with pytest.raises(InverterSilentError):
        await inverter.async_update()
    assert len(ktlx_unit.read_events) == 1


async def test_an_inverter_falling_asleep_costs_one_retry(
    ktlx_unit: MockModbusUnit,
) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()
    ktlx_unit.fail_requests(ModbusTimeoutError("no answer"))
    with pytest.raises(InverterSilentError):
        await inverter.async_update()
    assert len(ktlx_unit.read_events) == 3
    with pytest.raises(InverterSilentError):
        await inverter.async_update()
    assert len(ktlx_unit.read_events) == 4


async def test_a_refused_poll_does_not_earn_a_retry(
    ktlx_unit: MockModbusUnit,
) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    ktlx_unit.fail_read(0x0000, IllegalDataAddressError())
    await inverter.async_update()
    ktlx_unit.fail_read(0x0000, ModbusTimeoutError("no answer"))
    with pytest.raises(InverterSilentError):
        await inverter.async_update()
    assert len(ktlx_unit.read_events) == 2


async def test_a_refused_poll_is_reported_not_raised(
    ktlx_unit: MockModbusUnit,
) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    ktlx_unit.fail_read(0x0000, IllegalDataAddressError())
    report = await inverter.async_update()
    assert not report.updated
    assert isinstance(report.failed["pv"], IllegalDataAddressError)


async def test_a_timeout_that_closes_the_link_stays_a_plain_timeout(
    mock_modbus_connection: MockModbusConnection,
    ktlx_unit: MockModbusUnit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Silence only means a quiet inverter while the link is up."""
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()
    drop_link_on_read(monkeypatch, mock_modbus_connection, ktlx_unit)
    ktlx_unit.fail_read(0x0000, ModbusTimeoutError("adapter gone"))
    with pytest.raises(ModbusTimeoutError) as caught:
        await inverter.async_update()
    assert type(caught.value) is ModbusTimeoutError
    # A closed link is not retried; reconnecting is the caller's call.
    assert len(ktlx_unit.read_events) == 2


def test_unknown_and_storage_serials_are_unrecognized(
    mock_modbus_unit: MockModbusUnit,
) -> None:
    for serial in ("SM1E1234", "SE1E1234", "WHAT"):
        inverter = SofarLegacyInverter(mock_modbus_unit, serial_number=serial)
        assert inverter.unrecognized


def test_fault_table_is_complete() -> None:
    # 51 assigned bits across 0x0001-0x0005; 0x0003 is reserved whole.
    assert len(LEGACY_FAULTS) == 51
    assert len({fault.id for fault in LEGACY_FAULTS}) == 51
    assert len({fault.key for fault in LEGACY_FAULTS}) == 51
    assert LEGACY_FAULTS_BY_ID == {fault.id: fault for fault in LEGACY_FAULTS}


def test_each_fault_sits_on_the_bit_its_id_names() -> None:
    # Bit n of fault word k is ID 16(k-1)+n+1.
    mapped = {
        fault.id: (int(register.__name__.removeprefix("LegacyFault")), value)
        for register, bits in _REGISTER_FAULTS.items()
        for value, fault in bits.items()
    }
    assert set(mapped) == set(LEGACY_FAULTS_BY_ID)
    for fault_id, (word, value) in mapped.items():
        assert value == 1 << (fault_id - 1 - 16 * (word - 1))


def test_shared_keys_keep_the_modern_category() -> None:
    modern = {fault.key: fault.category for fault in FAULTS_BY_ID.values()}
    shared = [fault for fault in LEGACY_FAULTS if fault.key in modern]
    assert len(shared) == 35
    for fault in shared:
        assert fault.category is modern[fault.key]


def test_g1_ids_mean_other_faults_than_modern_ones() -> None:
    assert LegacyFault1.ID012_LEAKAGE_CURRENT_FAULTS == 1 << 11
    assert LEGACY_FAULTS_BY_ID[12].key == "leakage_current_faults"
    assert FAULTS_BY_ID[12].key == "inverter_voltage_error"


async def test_active_faults_decode_the_fault_words(ktlx_unit: MockModbusUnit) -> None:
    ktlx_unit.holding[0x0001] = 0x0001 | 0x0040  # ID001, reserved ID007
    ktlx_unit.holding[0x0002] = 0x2000  # ID030
    ktlx_unit.holding[0x0003] = 0xFFFF  # reserved word
    ktlx_unit.holding[0x0004] = 0x0080  # ID056
    ktlx_unit.holding[0x0005] = 0x0080 | 0x1000  # reserved ID072, ID077
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    await inverter.async_update()

    assert {(f.id, f.key, f.category) for f in inverter.pv.active_faults} == {
        (1, "grid_over_voltage", FaultCategory.GRID),
        (30, "pv_transient_software_overcurrent", FaultCategory.PV),
        (56, "low_insulation_impedance", FaultCategory.INSULATION),
        (77, "relay_permanent_failure", FaultCategory.INTERNAL),
    }


async def test_no_active_faults_before_a_poll_or_on_clean_words(
    ktlx_unit: MockModbusUnit,
) -> None:
    inverter = SofarLegacyInverter(ktlx_unit, serial_number="SF4ES005L8E778")
    assert inverter.pv.active_faults == frozenset()
    await inverter.async_update()
    assert inverter.pv.fault_1 == LegacyFault1(0)
    assert inverter.pv.active_faults == frozenset()

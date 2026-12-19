"""The top-level object for an older-generation (G1) Sofar PV inverter."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Self

from modbus_connection.model import Device, Raw

from ..device import _silent_on_open_link
from ..model import UpdateReport
from ..variants import PV, X1, X3, InverterType
from .identity import LegacyIdentity
from .pv import LegacyPv

if TYPE_CHECKING:
    from modbus_connection import ModbusUnit

_LOGGER = logging.getLogger(__name__)

# This generation reports no model name; the serial's prefix is all there is.
# Each entry: prefix, inverter type, model series, PV inputs (MPPT). A model
# series and a single PV input are listed only where a unit confirmed them.
_SERIAL_PREFIXES: tuple[tuple[str, InverterType, str | None, int], ...] = (
    ("SA1", PV | X1, None, 2),
    ("SA3", PV | X1, "TL-G3", 1),
    ("SB1", PV | X1, None, 2),
    ("ZA3", PV | X1, None, 2),
    ("SC1", PV | X3, None, 2),
    ("SD1", PV | X3, None, 2),
    ("SF4", PV | X3, "KTL-X", 2),
    ("SH1", PV | X3, None, 2),
    ("SJ2", PV | X3, None, 2),
    ("SL1", PV | X3, None, 2),
    ("SM1", PV, None, 2),
)
# The storage inverters of this generation read another map (0x0200).
_STORAGE_PREFIXES = ("SE1E", "SM1E", "ZE1E", "ZM1E")

_READINGS = ("pv",)


def identify(serial: str) -> InverterType:
    """The inverter type a serial number implies, or ``InverterType(0)``.

    A storage inverter's serial also returns ``InverterType(0)``: its map is
    not this one.
    """
    return _lookup(serial)[0]


def _lookup(serial: str) -> tuple[InverterType, str | None, int]:
    """The type, model series and PV input count a serial number implies."""
    if not serial.startswith(_STORAGE_PREFIXES):
        for prefix, invertertype, model, pv_inputs in _SERIAL_PREFIXES:
            if serial.startswith(prefix):
                return invertertype, model, pv_inputs
    return InverterType(0), None, 2


class SofarLegacyInverter(Device):
    """An older-generation Sofar PV inverter reached through a ``ModbusUnit``.

    Read-only and RTU only. Everything it reports comes from one holding
    block, so a poll is a single request.
    """

    model: str | None
    """The model series the serial's prefix names; the inverter reports none."""

    pv_inputs: int
    """How many PV inputs (MPPT) the model has. Both are always read."""

    def __init__(
        self,
        unit: ModbusUnit,
        *,
        serial_number: str,
        inverter_type: InverterType | None = None,
        timeout: float | None = None,
    ) -> None:
        """Set up the sub-systems."""
        super().__init__(unit)
        unit.require_timeout(timeout)
        detected, self.model, self.pv_inputs = _lookup(serial_number)
        if inverter_type is None and detected:
            _LOGGER.debug("Serial %s identifies as %s", serial_number, detected.name)
        elif inverter_type is None:
            _LOGGER.debug("Serial %s matches no known model", serial_number)
        self.serial_number = serial_number
        self.inverter_type = detected if inverter_type is None else inverter_type
        self.identity = LegacyIdentity(unit)
        self.pv = LegacyPv(unit)

    @classmethod
    async def async_detect(
        cls, unit: ModbusUnit, *, timeout: float | None = None
    ) -> Self:
        """Build an inverter for a caller that does not know its serial.

        Raises ``InverterSilentError`` when the link is open and nothing
        answers, as ``SofarInverter.async_detect()`` does.
        """
        unit.require_timeout(timeout)
        identity = LegacyIdentity(unit)
        with _silent_on_open_link(unit, keep_gateway_error=True):
            await identity.async_update(notify=False)
        serial = identity.serial_number
        assert serial is not None
        device = cls(unit, serial_number=serial.strip(), timeout=timeout)
        device.identity = identity
        return device

    @property
    def unrecognized(self) -> bool:
        """Whether the serial names no PV inverter of this generation."""
        return PV not in self.inverter_type

    @property
    def readings_components(self) -> tuple[str, ...]:
        """The components a poll reads."""
        return _READINGS

    @property
    def expected_components(self) -> frozenset[str]:
        """Every component this inverter serves."""
        return frozenset(_READINGS)

    async def async_update(self) -> UpdateReport:
        """Refresh everything this inverter reports.

        Same contract as ``SofarInverter``: a dead link raises, and so does
        an open one nothing answers on, as ``InverterSilentError``.
        """
        with _silent_on_open_link(self.modbus_unit, keep_gateway_error=False):
            return await self.async_poll(_READINGS)

    async def async_read_raw(
        self, names: Iterable[str] | None = None, *, redact_serial: bool = False
    ) -> Raw:
        """Every register this inverter reads, undecoded, for diagnostics.

        ``redact_serial=True`` leaves the serial number's registers out.
        Nothing notifies here: a diagnostics download is not a poll.
        """
        if names is None:
            names = _READINGS if redact_serial else ("identity", *_READINGS)
        return await super().async_read_raw(names)

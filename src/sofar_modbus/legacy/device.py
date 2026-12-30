"""The top-level object for an older-generation (G1) Sofar PV inverter."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Self

from modbus_connection import GatewayTargetError, ModbusTimeoutError
from modbus_connection.model import Device, Raw

from ..device import _silent_on_open_link
from ..model import UpdateReport
from ..variants import PV, X1, X3, InverterType
from .identity import LegacyIdentity
from .pv import LegacyPv

if TYPE_CHECKING:
    from modbus_connection import ModbusUnit

_LOGGER = logging.getLogger(__name__)

_SINGLE = PV | X1
_THREE = PV | X3

# Serial characters 2-3 name the family; the first is only the brand. Each
# family: type, model series, PV inputs this map reads. The storage and
# hybrid families (E1, M1) read another map and are left out.
_FAMILIES: dict[str, tuple[InverterType, str | None, int]] = {
    "A1": (_SINGLE, None, 1),
    "A3": (_SINGLE, "TL-G3", 1),
    "B1": (_SINGLE, None, 2),
    "C1": (_THREE, None, 2),
    "C2": (_THREE, None, 2),
    "C3": (_THREE, None, 2),
    "C4": (_THREE, None, 2),
    "D1": (_THREE, None, 2),
    "D3": (_THREE, None, 2),
    "D4": (_THREE, None, 2),
    "F1": (_THREE, "KTL-X", 2),
    "F2": (_THREE, "KTL-X", 2),
    "F3": (_THREE, "KTL-X", 2),
    "F4": (_THREE, "KTL-X", 2),
    "G1": (_THREE, None, 2),
    "G3": (_THREE, None, 2),
    "G4": (_THREE, None, 2),
    "H1": (_SINGLE, None, 2),
    "I1": (_THREE, None, 2),
    "J1": (_THREE, None, 2),
    "J2": (_THREE, None, 2),
    "K1": (_SINGLE, None, 2),
    "L1": (_THREE, None, 2),
    "N1": (_THREE, None, 2),
}

_READINGS = ("pv",)

MESSAGE_SPACING = 0.05
"""Gap held around each request, from detection on.

A G1 inverter misses a request that follows another device's reply too
closely, and a poll of one request gives a tuner nothing to learn from.
"""


def identify(serial: str) -> tuple[InverterType, str | None]:
    """Type and model series of a serial; ``InverterType(0)`` if unknown."""
    invertertype, model, _ = _lookup(serial)
    return invertertype, model


def _lookup(serial: str) -> tuple[InverterType, str | None, int]:
    """Family entry of a serial, keyed on characters 2-3."""
    return _FAMILIES.get(serial[1:3], (InverterType(0), None, 2))


class SofarLegacyInverter(Device):
    """A G1 PV inverter: read-only, and every poll is a single request."""

    model: str | None
    """The family's model series; the inverter reports no model name."""

    pv_inputs: int
    """PV inputs the map reads for this family; the G1 map has no PV3."""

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
        self._last_poll_answered = False

    @classmethod
    async def async_detect(
        cls, unit: ModbusUnit, *, timeout: float | None = None
    ) -> Self:
        """Build from the identity record; silence raises like the modern."""
        unit.require_timeout(timeout)
        unit.set_message_spacing(MESSAGE_SPACING)
        identity = LegacyIdentity(unit)
        try:
            with _silent_on_open_link(unit, keep_gateway_error=True):
                await identity.async_update(notify=False)
        except BaseException:
            unit.set_message_spacing(0.0)
            raise
        serial = identity.serial_number
        assert serial is not None
        device = cls(unit, serial_number=serial.strip(), timeout=timeout)
        device.identity = identity
        return device

    @property
    def unrecognized(self) -> bool:
        """Whether the serial names no PV family of this generation."""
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
        """Refresh everything, with the same contract as ``SofarInverter``.

        A poll is one request, so one that goes unanswered right after an
        answered poll is retried once rather than taking every reading down.
        """
        unit = self.modbus_unit
        unit.set_message_spacing(MESSAGE_SPACING)
        answered, self._last_poll_answered = self._last_poll_answered, False
        with _silent_on_open_link(unit, keep_gateway_error=False):
            try:
                report = await self.async_poll(_READINGS)
            except ModbusTimeoutError:
                if not (answered and unit.connected):
                    raise
                report = UpdateReport()
            # Only after an answer, so a sleeping inverter costs one retry.
            if answered and not report.updated and unit.connected:
                _LOGGER.debug("%s missed a poll, retrying", self.serial_number)
                report = await self.async_poll(_READINGS)
            # A gateway answers for a sleeping inverter with an error.
            if isinstance(err := report.failed.get("pv"), GatewayTargetError):
                raise err
        self._last_poll_answered = bool(report.updated)
        return report

    async def async_read_raw(
        self, names: Iterable[str] | None = None, *, redact_serial: bool = False
    ) -> Raw:
        """Undecoded registers for diagnostics, without notifying anyone."""
        if names is None:
            names = _READINGS if redact_serial else ("identity", *_READINGS)
        return await super().async_read_raw(names)

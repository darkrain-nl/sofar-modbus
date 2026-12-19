"""The identity record, which this map keeps in the input registers."""

from __future__ import annotations

from modbus_connection.model import integer, string

from ..model import SofarComponent
from ..variants import InverterType


class LegacyIdentity(SofarComponent):
    """The inverter's identity record, the spec's "independent space".

    Input 0x2000-0x200F: the production code, the 14-character serial, then
    the software and hardware versions. The spec marks 0x200C-0x200F
    reserved; both units put their DSP and vice DSP versions there. The
    board answers any read in this range with the record from its start,
    whatever address the read asks for, and times out on a read of more
    than 16 registers. So the record is read whole, from 0x2000, in one
    request.

    The production code is kept raw: the spec's table of codes does not
    match these units (it maps 1 to 6 kW, and the 5 kW KTL-X sends 1; the
    TL-G3's 0x000B is not in it), so it is no power rating.
    """

    applies_to = InverterType(0)
    register_space = "input"
    max_span = 16

    production_code = integer(0x2000, signed=False)
    serial_number = string(0x2001, 7)
    software_version = string(0x2008, 2)
    hardware_version = string(0x200A, 2)
    dsp_version = string(0x200C, 2)
    vice_dsp_version = string(0x200E, 2)

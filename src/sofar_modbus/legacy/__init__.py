"""The older Sofar register map: the 1-40kW G1 PV inverters.

Read-only. The serial number lives in the input registers at 0x2002, and
everything else in one holding block from 0x0000. The storage inverters of
that generation (the 0x0200 block) are not covered.
"""

from .device import SofarLegacyInverter, identify
from .enums import PvRunMode
from .identity import LegacyIdentity
from .pv import LegacyPv

__all__ = [
    "LegacyIdentity",
    "LegacyPv",
    "PvRunMode",
    "SofarLegacyInverter",
    "identify",
]

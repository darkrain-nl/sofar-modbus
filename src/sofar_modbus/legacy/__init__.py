"""The G1 PV inverters: identity at input 0x2000, readings from 0x0000."""

from .device import SofarLegacyInverter, identify
from .enums import LegacyFault1, LegacyFault2, LegacyFault4, LegacyFault5, PvRunMode
from .faults import LEGACY_FAULTS, LEGACY_FAULTS_BY_ID
from .identity import LegacyIdentity
from .pv import LegacyPv

__all__ = [
    "LEGACY_FAULTS",
    "LEGACY_FAULTS_BY_ID",
    "LegacyFault1",
    "LegacyFault2",
    "LegacyFault4",
    "LegacyFault5",
    "LegacyIdentity",
    "LegacyPv",
    "PvRunMode",
    "SofarLegacyInverter",
    "identify",
]

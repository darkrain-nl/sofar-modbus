"""Option maps of the older register map, as enums."""

from __future__ import annotations

from enum import IntEnum


class PvRunMode(IntEnum):
    """Operating state, register 0x0000."""

    WAITING = 0
    CHECKING = 1
    NORMAL = 2
    FAULT = 3
    PERMANENT_FAULT = 4

"""Tune a link to what its own traffic says it needs."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from modbus_connection import (
    ModbusDesyncError,
    ModbusTimeoutError,
    ServerDeviceBusyError,
)

from .tuning import LinkTuning, TimedUnit

if TYPE_CHECKING:
    from collections.abc import Set

    from modbus_connection.model import UpdateReport

_LOGGER = logging.getLogger(__name__)

SPACING_STEPS = (0.02, 0.03, 0.05)
"""Gaps to try between frames, narrowest first.

The widest adds two seconds to a poll of forty reads.
"""

CROWDED_POLLS = 3
"""Polls carrying a crowded line before widening; a desync needs one."""

QUIET_POLLS = 20
"""Polls without a sign of crowding before trying one step narrower."""

MAX_QUIET_POLLS = 160
"""The most patience a line that keeps crowding is allowed to earn."""

CONNECT_DELAYS = (0.25, 0.5, 1.0, 2.0)
"""Pauses to try after the link opens, shortest first."""

FAILED_OPENS = 2
"""Opening requests that went unanswered before asking for a pause."""

ANSWERED_OPENS = 10
"""Opens answered at once before trying one pause shorter."""


class LinkTuner:
    """Hold a link to the timing its own traffic says it needs."""

    def __init__(self, unit: TimedUnit) -> None:
        self._unit = unit
        self._spacing = 0.0
        self._crowded = 0
        self._quiet = 0
        self._required_quiet = QUIET_POLLS
        self._answered: set[str] = set()
        self._delay = 0.0
        self._opens = 0
        self._failed_opens = 0
        self._bad_opens = 0
        self._answered_opens = 0
        self._clean_opens = 0

    @property
    def tuning(self) -> LinkTuning:
        """What is being asked of the link as things stand."""
        return LinkTuning(spacing=self._spacing, connect_delay=self._delay)

    @property
    def answered(self) -> Set[str]:
        """Components that have answered a poll at least once."""
        return self._answered

    def observe(self, report: UpdateReport) -> None:
        """Take one poll's outcome in, between polls and nowhere else."""
        self._observe_spacing(report)
        self._observe_opening()
        # Last, so a first answer never makes its own poll look crowded.
        self._answered |= report.updated

    def observe_failure(self) -> None:
        """Take in a poll that raised rather than reporting.

        It named no component, so only its opens count.
        """
        self._observe_opening()

    def _observe_spacing(self, report: UpdateReport) -> None:
        """Widen the gap for a line dropping frames, narrow it for a quiet one."""
        if any(isinstance(err, ModbusDesyncError) for err in report.failed.values()):
            # A reply to another exchange is never ambiguous.
            self._widen("a reply desynced")
            return
        if self._crowding(report):
            self._quiet = 0
            self._crowded += 1
            if self._crowded >= CROWDED_POLLS:
                self._widen("the line is crowded")
            return
        self._crowded = 0
        self._quiet += 1
        if self._quiet >= self._required_quiet:
            self._narrow()

    def _crowding(self, report: UpdateReport) -> bool:
        """Whether the failures read as a line that cannot keep up.

        Silence from a component that never answered is a model's.
        """
        return any(
            isinstance(err, ServerDeviceBusyError)
            or (isinstance(err, ModbusTimeoutError) and name in self._answered)
            for name, err in report.failed.items()
        )

    def _widen(self, why: str) -> None:
        """Take the next wider gap, and grow more patient."""
        self._crowded = self._quiet = 0
        wider = [gap for gap in SPACING_STEPS if gap > self._spacing]
        if not wider:
            _LOGGER.debug(
                "Not widening the %s s frame gap (%s): it is the widest",
                self._spacing,
                why,
            )
            return
        _LOGGER.debug("Widening the frame gap to %s s: %s", wider[0], why)
        self._spacing = wider[0]
        self._unit.set_message_spacing(self._spacing)
        self._required_quiet = min(self._required_quiet * 2, MAX_QUIET_POLLS)

    def _narrow(self) -> None:
        """Give one step of the gap back to a line that has stayed quiet."""
        self._quiet = 0
        if not self._spacing:
            return
        narrower = [gap for gap in SPACING_STEPS if gap < self._spacing]
        self._spacing = narrower[-1] if narrower else 0.0
        _LOGGER.debug(
            "Narrowing the frame gap to %s s after %d quiet polls",
            self._spacing,
            self._required_quiet,
        )
        self._unit.set_message_spacing(self._spacing)

    def _observe_opening(self) -> None:
        """Pause after the link opens for a device that needs one."""
        opens = self._unit.opens - self._opens
        failed = self._unit.failed_opens - self._failed_opens
        self._clean_opens += self._unit.answered_opens - self._answered_opens
        self._opens, self._failed_opens = self._unit.opens, self._unit.failed_opens
        self._answered_opens = self._unit.answered_opens
        if failed:
            self._lengthen(failed)
            return
        if opens:
            self._bad_opens = 0
        if self._clean_opens >= ANSWERED_OPENS:
            self._shorten()

    def _lengthen(self, failed: int) -> None:
        """Take the next pause once unanswered opens form a pattern."""
        self._clean_opens = 0
        self._bad_opens += failed
        if self._bad_opens < FAILED_OPENS:
            return
        bad_opens, self._bad_opens = self._bad_opens, 0
        longer = [pause for pause in CONNECT_DELAYS if pause > self._delay]
        if not longer:
            _LOGGER.debug(
                "Not lengthening the %s s connect delay (%d unanswered opens): "
                "it is the longest",
                self._delay,
                bad_opens,
            )
            return
        _LOGGER.debug(
            "Pausing %s s after the link opens: %d opening requests went unanswered",
            longer[0],
            bad_opens,
        )
        self._delay = longer[0]
        self._unit.require_connect_delay(self._delay)

    def _shorten(self) -> None:
        """Give one step of the pause back to a link that opens cleanly."""
        self._clean_opens = 0
        if not self._delay:
            return
        shorter = [pause for pause in CONNECT_DELAYS if pause < self._delay]
        self._delay = shorter[-1] if shorter else 0.0
        _LOGGER.debug(
            "Shortening the connect delay to %s s after %d opens answered at once",
            self._delay,
            ANSWERED_OPENS,
        )
        self._unit.require_connect_delay(self._delay)

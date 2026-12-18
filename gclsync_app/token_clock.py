# SPDX-License-Identifier: GPL-3.0-or-later
"""Elapsed time for OAuth deadlines, including Linux suspend."""

from functools import partial
import time


def _select_clock():
    # Choose once. Switching clocks mid-session would mix different time bases.
    try:
        clock = partial(time.clock_gettime, time.CLOCK_BOOTTIME)
        clock()  # The kernel may lack a clock exposed by the Python build.
    except (AttributeError, OSError, ValueError):
        return time.monotonic
    return clock


now = _select_clock()

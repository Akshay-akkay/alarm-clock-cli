"""Shared by the test files."""

import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import alarm_clock

# No daylight saving: UTC+5:30 all year. Used for everything except the
# daylight-saving tests, so those are the only ones that depend on clock changes.
KOLKATA = ZoneInfo("Asia/Kolkata")

# So that child processes can import the package without it being installed.
CHILD_ENV = {**os.environ, "PYTHONPATH": str(Path(alarm_clock.__file__).parents[1])}


def ist(*parts):
    """A moment on the clock in Kolkata."""
    return datetime(*parts, tzinfo=KOLKATA)

"""A terminal alarm clock for macOS."""

import sys

# `python3` on a Mac is often the system's older Python. Without this check it
# fails on the first import with a traceback that says nothing useful. This
# file is deliberately written so that old Pythons can still read it.
if sys.version_info < (3, 11):
    raise SystemExit(
        "alarm needs Python 3.11 or newer. This is Python %d.%d." % sys.version_info[:2]
    )

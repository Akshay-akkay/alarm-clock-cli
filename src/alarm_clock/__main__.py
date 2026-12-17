"""Lets `python -m alarm_clock` work without installing the package."""

import sys

from alarm_clock.cli import main

sys.exit(main())

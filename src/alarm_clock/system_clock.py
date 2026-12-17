"""The two things we read from the system: the time and the time zone.

Everything else is handed these as arguments, so it can be tested with a
fixed time and any zone.
"""

import os
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

# On macOS this is a link to a file such as
# /var/db/timezone/zoneinfo/Asia/Kolkata.
LOCALTIME_LINK = Path("/etc/localtime")


def now() -> datetime:
    return datetime.now(UTC)


def local_zone() -> tzinfo:
    """The system time zone, with its daylight-saving rules.

    `datetime.now().astimezone().tzinfo` is not enough: it is a fixed offset,
    correct today and wrong for a daily alarm on the far side of a clock
    change. We need the named zone, so we read the name the way the system
    stores it. Read again on each call, so a changed zone is picked up.
    """
    name = os.environ.get("TZ", "").removeprefix(":") or zone_name_from_link(
        LOCALTIME_LINK
    )
    if name:
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError, OSError):
            pass
    # No usable name. A fixed offset is right for now, which beats refusing to run.
    return datetime.now().astimezone().tzinfo


def knows_clock_changes(zone: tzinfo) -> bool:
    """False for the fixed-offset fallback above, which is only right today.
    Callers use this to tell the user, rather than be quietly wrong later."""
    return isinstance(zone, ZoneInfo)


def zone_name_from_link(link: Path) -> str:
    """ "Asia/Kolkata" from a link to ".../zoneinfo/Asia/Kolkata", or ""."""
    try:
        target = os.readlink(link)
    except OSError:
        return ""
    _, found, name = target.rpartition("zoneinfo/")
    return name if found else ""

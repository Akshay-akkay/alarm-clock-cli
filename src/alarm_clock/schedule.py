"""Time parsing and scheduling rules.

Nothing in this module reads the system clock, the system time zone, a file or
a sound device. Callers pass in `now` and `tz`. That is what lets the tests
cover midnight, weekdays and daylight saving without waiting or patching.

Datetimes passed in must be timezone-aware. Datetimes returned are in UTC.
"""

import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import Enum
from itertools import pairwise

# An alarm found up to this late still rings. Later than this, it is reported
# as missed instead (DESIGN.md, D4).
GRACE = timedelta(minutes=10)

MAX_DELAY = timedelta(days=365)

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EVERY_DAY = frozenset(range(7))

_CLOCK = re.compile(r"([0-9]{1,2}):([0-9]{2})\s*(am|pm)?")
_DELAY = re.compile(r"(?:([0-9]{1,6})h)?(?:([0-9]{1,6})m)?(?:([0-9]{1,6})s)?")


class ScheduleError(ValueError):
    """Input the user got wrong. The message can be printed as it is."""


# --- Reading what the user typed -------------------------------------------


def parse_when(text: str) -> time | timedelta:
    """Read a clock time ("07:30", "7:30pm") or a delay ("10m", "1h30m").

    A clock time comes back as a `time`, a delay as a `timedelta`.
    """
    cleaned = text.strip().lower()
    if match := _CLOCK.fullmatch(cleaned):
        return _clock_time(text, match)
    if cleaned and (match := _DELAY.fullmatch(cleaned)):
        return _delay(text, match)
    raise ScheduleError(
        f"Can't read {text!r} as a time. "
        "Use a clock time like 07:30 or 7:30pm, or a delay like 10m or 1h30m."
    )


def _clock_time(text: str, match: re.Match[str]) -> time:
    hour, minute, suffix = int(match[1]), int(match[2]), match[3]
    if minute > 59:
        raise ScheduleError(f"Can't read {text!r}: minutes must be 00 to 59.")
    if suffix:
        if not 1 <= hour <= 12:
            raise ScheduleError(
                f"Can't read {text!r}: with am or pm, the hour must be 1 to 12."
            )
        hour = hour % 12 + (12 if suffix == "pm" else 0)
    elif hour > 23:
        raise ScheduleError(f"Can't read {text!r}: the hour must be 0 to 23.")
    return time(hour, minute)


def _delay(text: str, match: re.Match[str]) -> timedelta:
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    delay = timedelta(hours=hours, minutes=minutes, seconds=seconds)
    if delay <= timedelta(0):
        raise ScheduleError(f"Can't use {text!r}: a delay must be longer than zero.")
    if delay > MAX_DELAY:
        raise ScheduleError(f"Can't use {text!r}: a delay can be at most 365 days.")
    return delay


def parse_days(text: str) -> frozenset[int]:
    """Read "mon,wed,fri" into weekday numbers, where Monday is 0."""
    days = set()
    for part in text.split(","):
        name = part.strip().lower()
        if name not in DAY_NAMES:
            raise ScheduleError(
                f"Can't read {name!r} as a day. "
                f"Use {', '.join(DAY_NAMES)}, separated by commas."
            )
        days.add(DAY_NAMES.index(name))
    return frozenset(days)


# --- When an alarm is due --------------------------------------------------


def resolve_local(day: date, clock: time, tz: tzinfo) -> datetime:
    """The instant at which a wall clock in `tz` reads `clock` on `day`.

    Two days a year that reading is not simple (DESIGN.md, D3):

    - The time is skipped when clocks go forward. We use the UTC offset from
      before the change, which lands the same distance after the change:
      02:30 becomes 03:30.
    - The time happens twice when clocks go back. We take the first.

    `fold=0` asks for exactly both of these (PEP 495).
    """
    local = datetime.combine(day, clock, tzinfo=tz).replace(fold=0)
    return local.astimezone(UTC)


def next_occurrence(
    clock: time, days: frozenset[int], after: datetime, tz: tzinfo
) -> datetime:
    """The first instant strictly after `after` when it is `clock` on one of `days`.

    "Strictly after" is what makes a time that has already passed today mean
    tomorrow, and what stops an alarm from being due again the moment it has
    been handled.
    """
    after = as_utc(after)
    if not days:
        raise ValueError("days must not be empty")
    today = after.astimezone(tz).date()
    # Offsets 0 to 7: today may already have passed, and then the same weekday
    # next week is the furthest a match can be.
    for offset in range(8):
        day = today + timedelta(days=offset)
        if day.weekday() in days:
            candidate = resolve_local(day, clock, tz)
            if candidate > after:
                return candidate
    raise AssertionError("unreachable: eight days always contain a matching day")


# --- Wait, ring, or report as missed ---------------------------------------


class Action(Enum):
    WAIT = "wait"
    RING = "ring"
    MISSED = "missed"


@dataclass(frozen=True)
class Verdict:
    """What to do about one alarm right now.

    `due` is the occurrence the verdict is about: the next one for WAIT, the
    one to ring for RING, the most recent one for MISSED.

    `missed` lists occurrences that will not ring because they are more than
    GRACE old. A RING verdict can carry some too: the watcher was closed for
    three days and reopened two minutes after today's alarm.
    """

    action: Action
    due: datetime
    late_by: timedelta = timedelta(0)
    missed: tuple[datetime, ...] = ()


def check_once(at: datetime, now: datetime) -> Verdict:
    """Decide what to do about an alarm due at one fixed instant."""
    return _judge(as_utc(at), as_utc(now), earlier=())


def check_repeat(
    clock: time, days: frozenset[int], after: datetime, now: datetime, tz: tzinfo
) -> Verdict:
    """Decide what to do about a repeating alarm.

    `after` is the last occurrence that was dealt with, or the moment the
    alarm was created. Every occurrence between `after` and `now` is
    accounted for in one verdict, so a week of missed days gives one report
    and not seven rings.
    """
    now = as_utc(now)
    passed: list[datetime] = []
    upcoming = next_occurrence(clock, days, after, tz)
    while upcoming <= now:
        passed.append(upcoming)
        following = next_occurrence(clock, days, upcoming, tz)
        if following <= upcoming:
            # A bug in next_occurrence would otherwise spin here forever, and a
            # watcher that hangs in silence is the one failure we must not have.
            raise RuntimeError("next_occurrence did not move forward")
        upcoming = following
    if not passed:
        return Verdict(Action.WAIT, upcoming)
    *earlier, latest = passed
    return _judge(latest, now, earlier=tuple(earlier))


def check_snoozed_repeat(
    snoozed_until: datetime,
    clock: time,
    days: frozenset[int],
    after: datetime,
    now: datetime,
    tz: tzinfo,
) -> Verdict:
    """Decide what to do about a repeating alarm that has been snoozed.

    While the snooze is waiting or ringing it is all that matters: the next
    regular occurrence is most of a day away.

    If the snooze itself was missed, whole days may have been missed since
    then too. Those go into the same verdict, so that the user gets one report
    and not two, and today's occurrence still rings if it is recent enough.
    """
    snooze = check_once(snoozed_until, now)
    if snooze.action is not Action.MISSED:
        return snooze
    regular = check_repeat(clock, days, after, now, tz)
    if regular.action is Action.WAIT:
        return snooze
    return replace(regular, missed=(*snooze.missed, *regular.missed))


def _judge(due: datetime, now: datetime, earlier: tuple[datetime, ...]) -> Verdict:
    if due > now:
        return Verdict(Action.WAIT, due)
    late_by = now - due
    if late_by <= GRACE:
        return Verdict(Action.RING, due, late_by, missed=earlier)
    return Verdict(Action.MISSED, due, late_by, missed=(*earlier, due))


# --- Showing times to the user ---------------------------------------------


def humanize(delta: timedelta) -> str:
    """A short duration: "9h 42m", "1m 30s", "45s".

    Shows the largest unit and the one below it, rounded down.
    """
    seconds = max(0, int(delta.total_seconds()))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    amounts = ((days, "d"), (hours, "h"), (minutes, "m"), (seconds, "s"))
    # Each unit beside the one below it. Seconds have nothing below them.
    for (amount, unit), (below, below_unit) in pairwise((*amounts, (0, ""))):
        if amount:
            return f"{amount}{unit} {below}{below_unit}" if below else f"{amount}{unit}"
    return "0s"


def describe_moment(moment: datetime, tz: tzinfo) -> str:
    """For example "Fri 18 Dec 07:30"."""
    return f"{as_utc(moment).astimezone(tz):%a %d %b %H:%M}"


def describe_due(due: datetime, now: datetime, tz: tzinfo) -> str:
    """For example "Fri 18 Dec 07:30 (in 9h 42m)"."""
    return f"{describe_moment(due, tz)} (in {humanize(due - now)})"


def as_utc(moment: datetime) -> datetime:
    """The same instant in UTC. A datetime with no time zone is refused,
    because guessing its zone is how an alarm ends up hours off."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("naive datetime: pass one with a time zone")
    return moment.astimezone(UTC)

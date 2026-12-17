"""The `alarm` command: reads arguments, prints results.

Exit codes: 0 for success, 1 when something is wrong with the stored alarms or
the alarm asked for, 2 when the command was typed wrongly.

`alarm run` is the watcher. It stays open until Ctrl+C, which is the normal
way to stop it, so that exits with 0 too.
"""

import argparse
import os
import sys
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

from alarm_clock import system_clock, watcher
from alarm_clock.ringer import Ringer
from alarm_clock.schedule import (
    DAY_NAMES,
    EVERY_DAY,
    Action,
    ScheduleError,
    describe_due,
    describe_moment,
    humanize,
    next_occurrence,
    parse_days,
    parse_when,
)
from alarm_clock.store import Alarm, Store, StoreError

# Set this to keep the alarms somewhere else. The tests use it.
HOME_VARIABLE = "ALARM_CLOCK_HOME"

# Set this to "off" and `alarm run` shows alarms without making a sound.
SOUND_VARIABLE = "ALARM_CLOCK_SOUND"

NO_WATCHER = (
    "Note: no watcher is running, so nothing will ring. "
    "Start one with `alarm run` and leave it open."
)

ZONE_UNKNOWN = (
    "Note: can't tell which time zone this Mac is in, so the current UTC offset "
    "is used. Alarms set by clock time may ring an hour off after a clock "
    "change. Set TZ to fix this, for example TZ=Europe/London."
)


class UsageError(Exception):
    """The command was typed wrongly. The message can be printed as it is."""


def default_folder() -> Path:
    override = os.environ.get(HOME_VARIABLE)
    if override:
        return Path(override)
    return Path.home() / "Library" / "Application Support" / "alarm-clock"


def main(
    argv: list[str] | None = None,
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
    folder: Path | None = None,
) -> int:
    """Run one command. `now`, `tz` and `folder` are for the tests."""
    args = _parser().parse_args(argv)
    store = Store(folder if folder is not None else default_folder())
    now = now if now is not None else system_clock.now()
    if tz is None:
        tz = system_clock.local_zone()
        if not system_clock.knows_clock_changes(tz):
            print(ZONE_UNKNOWN, file=sys.stderr)
    try:
        return _COMMANDS[args.command](args, store, now, tz)
    except (ScheduleError, UsageError) as error:
        return _fail(error, 2)
    except (StoreError, OSError) as error:
        return _fail(error, 1)


def _fail(error: Exception, code: int) -> int:
    print(f"alarm: {error}", file=sys.stderr)
    return code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="alarm",
        description="A terminal alarm clock. Alarms ring while `alarm run` is open.",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    add = commands.add_parser("add", help="add an alarm")
    add.add_argument(
        "when",
        metavar="WHEN",
        help="a clock time (07:30, 7:30pm) or a delay (10m, 1h30m)",
    )
    add.add_argument("--label", "-l", default="", help="what the alarm is for")
    repeat = add.add_mutually_exclusive_group()
    repeat.add_argument("--daily", action="store_true", help="repeat every day")
    repeat.add_argument(
        "--days", metavar="DAYS", help="repeat on these days, for example mon,wed,fri"
    )

    commands.add_parser("list", help="show the alarms")

    remove = commands.add_parser("remove", help="remove an alarm")
    remove.add_argument("id", metavar="ID", type=int, help="the id shown by `alarm list`")

    commands.add_parser(
        "run", help="watch the clock and ring the alarms; leave it open in a terminal"
    )

    return parser


# --- commands --------------------------------------------------------------


def _add(args: argparse.Namespace, store: Store, now: datetime, tz: tzinfo) -> int:
    # Read everything the user typed before storing anything, so that a
    # mistake in one argument never leaves a half-meant alarm behind.
    when = parse_when(args.when)
    label = _clean_label(args.label)
    days = _repeat_days(args)

    if isinstance(when, timedelta):
        if days is not None:
            raise UsageError(
                f"A delay like {args.when} rings once, so it can't be combined "
                "with --daily or --days. Use a clock time such as 07:30."
            )
        alarm = store.add(label, at=now + when)
    elif days is None:
        alarm = store.add(label, at=next_occurrence(when, EVERY_DAY, now, tz))
    else:
        alarm = store.add(label, clock=when, days=days, after=now)

    # Say exactly when it will ring, so a misread time shows up now and not
    # at the moment the alarm fails to go off.
    due = alarm.check(now, tz).due
    then = f", then every {_every(alarm)}" if alarm.repeats else ""
    print(f"Added {alarm.name}. Rings {describe_due(due, now, tz)}{then}.")
    _note_if_no_watcher(store)
    return 0


def _repeat_days(args: argparse.Namespace) -> frozenset[int] | None:
    """The days asked for with --daily or --days. None for an alarm that
    rings once."""
    if args.daily:
        return EVERY_DAY
    if args.days is not None:
        return parse_days(args.days)
    return None


def _list(args: argparse.Namespace, store: Store, now: datetime, tz: tzinfo) -> int:
    alarms = store.load()
    if not alarms:
        print('No alarms. Add one with: alarm add 07:30 --label "Standup"')
        return 0

    rows = []
    for alarm in alarms:
        matters_at, when = _status(alarm, now, tz)
        cells = (str(alarm.id), when, _repeats_column(alarm), alarm.label)
        rows.append((matters_at, alarm.id, cells))
    # Soonest first. The id settles a tie, so the order never changes by chance.
    rows.sort(key=lambda row: row[:2])

    _print_table([("ID", "WHEN", "REPEATS", "LABEL"), *(cells for _, _, cells in rows)])
    _note_if_no_watcher(store)
    return 0


def _print_table(rows: list[tuple[str, ...]]) -> None:
    """Print the rows in columns, each as wide as its longest cell."""
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def _remove(args: argparse.Namespace, store: Store, now: datetime, tz: tzinfo) -> int:
    alarm = store.remove(args.id)
    print(f"Removed {alarm.name}.")
    return 0


def _run(args: argparse.Namespace, store: Store, now: datetime, tz: tzinfo) -> int:
    # `now` and `tz` are from the moment the command started. The watcher
    # runs for hours, so it reads the clock and the time zone itself.
    silent = os.environ.get(SOUND_VARIABLE) == "off"
    ringer = Ringer(command=None) if silent else Ringer()
    try:
        watcher.run(store, ringer)
    except KeyboardInterrupt:
        print("\nStopped. Alarms won't ring until `alarm run` is started again.")
    return 0


_COMMANDS = {"add": _add, "list": _list, "remove": _remove, "run": _run}


# --- wording ---------------------------------------------------------------


def _status(alarm: Alarm, now: datetime, tz: tzinfo) -> tuple[datetime, str]:
    """When the alarm matters next, and how to say it. Sorted on the first."""
    if alarm.finished:
        # A one-off that was missed or went unanswered. It stays listed until
        # removed, so that there is a second place to find out.
        return alarm.at, f"{alarm.outcome.value} {describe_moment(alarm.at, tz)}"
    verdict = alarm.check(now, tz)
    if verdict.action is Action.WAIT:
        when = describe_due(verdict.due, now, tz)
        if alarm.snoozed_until is not None:
            when += ", snoozed"
        elif alarm.outcome is not None:
            when += f", last: {alarm.outcome.value}"
        return verdict.due, when
    if verdict.action is Action.RING:
        # A repeating alarm can be due now and have missed earlier days too.
        earlier = f", missed {len(verdict.missed)}" if verdict.missed else ""
        return verdict.due, f"due now ({humanize(verdict.late_by)} late){earlier}"
    # Too late to ring, and no watcher has recorded the miss yet.
    if not alarm.repeats:
        return verdict.due, f"missed {describe_moment(verdict.due, tz)}"
    upcoming = next_occurrence(alarm.clock, alarm.days, now, tz)
    missed = len(verdict.missed)
    return upcoming, f"{describe_due(upcoming, now, tz)}, missed {missed}"


def _day_names(alarm: Alarm) -> list[str]:
    return [DAY_NAMES[day] for day in sorted(alarm.days)]


def _every(alarm: Alarm) -> str:
    """For a sentence: "day", or "mon, wed, fri"."""
    return "day" if alarm.days == EVERY_DAY else ", ".join(_day_names(alarm))


def _repeats_column(alarm: Alarm) -> str:
    """For the table: "once", "daily", or "mon,wed,fri"."""
    if not alarm.repeats:
        return "once"
    return "daily" if alarm.days == EVERY_DAY else ",".join(_day_names(alarm))


def _clean_label(text: str) -> str:
    label = " ".join(text.split())
    if not label.isprintable():
        # A label is printed to the terminal later. Escape codes in it could
        # hide or rewrite what the watcher shows.
        raise UsageError("A label can't contain control characters.")
    return label


def _note_if_no_watcher(store: Store) -> None:
    if not store.watcher_running():
        # The note goes to stderr and the result went to stdout. Flush first,
        # or the note can overtake the result when the output is piped.
        sys.stdout.flush()
        print(NO_WATCHER, file=sys.stderr)

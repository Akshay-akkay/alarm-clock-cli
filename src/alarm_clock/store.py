"""Alarms on disk: one JSON file shared by every `alarm` command.

`alarm add` and `alarm run` are separate processes, so three things have to
hold (DESIGN.md, D5):

- Two commands never overwrite each other. Every read-change-write happens
  while holding a lock.
- A crash never leaves a half-written file. Each save writes a new file and
  renames it over the old one, and a rename is all-or-nothing.
- A file we cannot read is never replaced. We stop and say so.

The locks are `flock` locks. The kernel drops them when the process holding
them ends, however it ends, so a crash cannot leave a stale lock behind the
way a pid file can.
"""

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, time, tzinfo
from pathlib import Path
from time import monotonic, sleep

from alarm_clock.schedule import EVERY_DAY, Verdict, as_utc, check_once, check_repeat

FORMAT_VERSION = 1

# How long `alarm run` keeps trying for the watcher lock before deciding that
# another watcher really holds it. See Store.watcher_lock.
WATCHER_START_WAIT = 0.3  # seconds

# Times in the file must fall in these years. The program only ever writes
# times close to now. One near either end of the calendar cannot be converted
# between time zones or stepped forward a day, so it is treated as damage.
_YEARS = range(1970, 9000)


class StoreError(Exception):
    """Something the user needs to be told. The message can be printed as it is."""


class NoSuchAlarm(StoreError):
    pass


class WatcherAlreadyRunning(StoreError):
    pass


@dataclass(frozen=True)
class Alarm:
    """One alarm. It is either a one-off or repeating, never both.

    One-off: `at` is the instant it is due.

    Repeating: `clock` is the wall-clock time, `days` the weekdays (Monday is
    0), and `after` the last occurrence that was dealt with, or the moment the
    alarm was created. The next due time is worked out from these each time
    rather than stored, so it follows the local clock through a clock change
    or a change of time zone.
    """

    id: int
    label: str
    at: datetime | None = None
    clock: time | None = None
    days: frozenset[int] = frozenset()
    after: datetime | None = None

    def __post_init__(self) -> None:
        repeat_parts = (self.clock is not None, bool(self.days), self.after is not None)
        if self.at is not None:
            if any(repeat_parts):
                raise ValueError("an alarm is one-off or repeating, not both")
        elif not all(repeat_parts):
            raise ValueError("an alarm needs `at`, or all of `clock`, `days` and `after`")
        if not self.days <= EVERY_DAY:
            raise ValueError("days must be 0 (Monday) to 6 (Sunday)")
        # Held in UTC, so the file never depends on the zone an alarm was
        # typed in. as_utc also refuses a time with no zone.
        for name in ("at", "after"):
            moment = getattr(self, name)
            if moment is not None:
                object.__setattr__(self, name, as_utc(moment))

    @property
    def repeats(self) -> bool:
        return self.at is None

    def check(self, now: datetime, tz: tzinfo) -> Verdict:
        """Wait, ring, or report as missed. See schedule.py."""
        if self.at is not None:
            return check_once(self.at, now)
        return check_repeat(self.clock, self.days, self.after, now, tz)


@dataclass
class Contents:
    """Everything in the file. `next_id` only goes up, so an id is never reused."""

    next_id: int = 1
    alarms: list[Alarm] = field(default_factory=list)


class Store:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.path = self.folder / "alarms.json"
        # The lock is a separate file on purpose. Saving replaces alarms.json
        # with a new file, and a lock on a file that has been replaced no
        # longer protects anything.
        self._lock_path = self.folder / "alarms.lock"
        self._watcher_lock_path = self.folder / "watcher.lock"

    # --- reading and changing alarms ---------------------------------------

    def load(self) -> list[Alarm]:
        """The alarms as they are now. Needs no lock: a save is one rename, so
        a reader sees the whole old file or the whole new one."""
        return self._read().alarms

    @contextmanager
    def editing(self) -> Iterator[Contents]:
        """Change the alarms while no other command can.

        Yields the current contents. Change them in place; they are saved when
        the block ends. If the block raises, nothing is saved.
        """
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # waits its turn; released on close
            contents = self._read()
            yield contents
            self._write(contents)

    def add(
        self,
        label: str,
        *,
        at: datetime | None = None,
        clock: time | None = None,
        days: frozenset[int] = frozenset(),
        after: datetime | None = None,
    ) -> Alarm:
        with self.editing() as contents:
            alarm = Alarm(
                contents.next_id,
                label,
                at=at,
                clock=clock,
                days=frozenset(days),
                after=after,
            )
            contents.alarms.append(alarm)
            contents.next_id += 1
        return alarm

    def remove(self, alarm_id: int) -> Alarm:
        with self.editing() as contents:
            for alarm in contents.alarms:
                if alarm.id == alarm_id:
                    contents.alarms.remove(alarm)
                    return alarm
            raise NoSuchAlarm(
                f"No alarm with id {alarm_id}. Run `alarm list` to see the ids."
            )

    # --- the watcher -------------------------------------------------------

    @contextmanager
    def watcher_lock(self) -> Iterator[None]:
        """Held by `alarm run` for as long as it runs.

        Refuses a second watcher, so that nothing rings twice.
        """
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self._watcher_lock_path, "a") as handle:
            # `add` and `list` hold this lock for a few microseconds while
            # they look for a watcher (watcher_running). A real watcher holds
            # it for as long as it runs. So keep trying for a moment: only a
            # real watcher is still in the way at the end of it.
            give_up_at = monotonic() + WATCHER_START_WAIT
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if monotonic() >= give_up_at:
                        raise WatcherAlreadyRunning(
                            "Another `alarm run` is already running. "
                            "Use that one, or close it first."
                        ) from None
                    sleep(0.01)
            yield

    def watcher_running(self) -> bool:
        try:
            handle = open(self._watcher_lock_path, "rb")
        except FileNotFoundError:
            return False
        with handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False

    # --- the file ----------------------------------------------------------

    def _read(self) -> Contents:
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return Contents()
        try:
            return _contents_from_json(json.loads(data.decode("utf-8")))
        except KeyError as error:
            reason = f"{error} is missing"
        except (ValueError, TypeError, OverflowError) as error:
            # OverflowError: a date too close to the ends of the calendar.
            reason = str(error)
        raise StoreError(
            f"Can't read the alarm file {self.path}: {reason}. "
            "It has not been changed. Fix it or move it away, then try again."
        )

    def _write(self, contents: Contents) -> None:
        text = json.dumps(_contents_to_json(contents), indent=2) + "\n"
        temporary = self.path.with_name(self.path.name + ".tmp")
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)


# --- JSON ------------------------------------------------------------------
# Reading is strict. A file we only half understand is treated as unreadable,
# because guessing at it and saving the guess would destroy what was there.
# That includes fields we do not know: the next save would drop them.

_TOP_FIELDS = {"version", "next_id", "alarms"}
_ONCE_FIELDS = {"id", "label", "at"}
_REPEAT_FIELDS = {"id", "label", "clock", "days", "after"}


def _contents_to_json(contents: Contents) -> dict:
    return {
        "version": FORMAT_VERSION,
        "next_id": contents.next_id,
        "alarms": [_alarm_to_json(alarm) for alarm in contents.alarms],
    }


def _alarm_to_json(alarm: Alarm) -> dict:
    if alarm.repeats:
        return {
            "id": alarm.id,
            "label": alarm.label,
            "clock": alarm.clock.strftime("%H:%M"),
            "days": sorted(alarm.days),
            "after": alarm.after.isoformat(),
        }
    return {"id": alarm.id, "label": alarm.label, "at": alarm.at.isoformat()}


def _contents_from_json(raw: object) -> Contents:
    if not isinstance(raw, dict):
        raise TypeError("the top level is not an object")
    if raw["version"] != FORMAT_VERSION:
        raise ValueError(
            f"it is format version {raw['version']!r} and this program reads "
            f"version {FORMAT_VERSION}"
        )
    if set(raw) != _TOP_FIELDS:
        raise ValueError(f"the top level has the fields {sorted(raw)}")
    if not isinstance(raw["alarms"], list):
        raise TypeError("`alarms` is not a list")
    alarms = [_alarm_from_json(item) for item in raw["alarms"]]
    ids = [alarm.id for alarm in alarms]
    if len(set(ids)) != len(ids):
        raise ValueError("two alarms have the same id")
    next_id = _positive_int(raw["next_id"], "next_id")
    # Never hand out an id that is in use, even if next_id was edited by hand.
    return Contents(next_id=max([next_id, *(i + 1 for i in ids)]), alarms=alarms)


def _alarm_from_json(raw: object) -> Alarm:
    if not isinstance(raw, dict):
        raise TypeError("an alarm is not an object")
    if set(raw) not in (_ONCE_FIELDS, _REPEAT_FIELDS):
        raise ValueError(
            f"an alarm has the fields {sorted(raw)}, which is neither a one-off "
            "nor a repeating alarm"
        )
    alarm_id = _positive_int(raw["id"], "id")
    label = raw["label"]
    if not isinstance(label, str):
        raise TypeError(f"alarm {alarm_id}: the label is not text")
    if "at" in raw:
        return Alarm(alarm_id, label, at=_instant(raw["at"]))
    days = raw["days"]
    if not isinstance(days, list) or not all(type(day) is int for day in days):
        raise TypeError(f"alarm {alarm_id}: `days` is not a list of numbers")
    return Alarm(
        alarm_id,
        label,
        clock=datetime.strptime(raw["clock"], "%H:%M").time(),
        days=frozenset(days),
        after=_instant(raw["after"]),
    )


def _positive_int(value: object, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"`{name}` is not a positive whole number")
    return value


def _instant(text: object) -> datetime:
    if not isinstance(text, str):
        raise TypeError("a time is not text")
    moment = as_utc(datetime.fromisoformat(text))
    if moment.year not in _YEARS:
        raise ValueError(
            f"the time {text} is not between the years {_YEARS.start} and "
            f"{_YEARS.stop - 1}"
        )
    return moment

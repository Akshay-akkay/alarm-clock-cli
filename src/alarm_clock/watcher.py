"""`alarm run`: look at the clock once a second and ring what is due.

Two rules shape this file.

It compares the wall clock to each alarm's due time on every look. It does not
sleep until the next alarm. A long sleep does not advance while the laptop is
asleep, and would not notice an alarm added from another terminal
(DESIGN.md, D4).

It records what happened to an alarm only after the ring has ended. If the
watcher dies during a ring, nothing was recorded, so the next watcher rings it
again or reports it as missed. An alarm can ring twice that way. It can never
be lost in silence (DESIGN.md, D6).
"""

import time
from collections.abc import Callable
from datetime import datetime, timedelta, tzinfo

from alarm_clock import system_clock
from alarm_clock.ringer import Answer, Ringer
from alarm_clock.schedule import Action, Verdict, describe_due, describe_moment, humanize
from alarm_clock.store import Alarm, Outcome, Store

SNOOZE = timedelta(minutes=5)

# Seconds between looks at the clock.
TICK = 1.0

# An alarm rung within this of its time counts as on time. Looking once a
# second means every alarm is a fraction of a second late, and saying so
# would be noise.
ON_TIME = timedelta(seconds=5)

Checked = list[tuple[Alarm, Verdict]]

# For a ring that ended without a snooze: what to record, and what to say.
_ENDINGS = {
    Answer.DISMISSED: (Outcome.DISMISSED, "Dismissed."),
    Answer.UNANSWERED: (
        Outcome.UNANSWERED,
        "No answer, so it stopped. `alarm list` shows it as unanswered.",
    ),
}


def _print(line: str) -> None:
    # Flushed, so that the line shows at once even when the output is piped.
    print(line, flush=True)


def run(
    store: Store,
    ringer: Ringer,
    *,
    now: Callable[[], datetime] = system_clock.now,
    zone: Callable[[], tzinfo] = system_clock.local_zone,
    sleep: Callable[[float], None] = time.sleep,
    say: Callable[[str], None] = _print,
) -> None:
    """Watch until interrupted. Refuses to start beside another watcher."""
    with store.watcher_lock():
        watcher = Watcher(store, ringer, now=now, zone=zone, say=say)
        watcher.start()
        while True:
            watcher.tick()
            sleep(TICK)


class Watcher:
    def __init__(
        self,
        store: Store,
        ringer: Ringer,
        *,
        now: Callable[[], datetime],
        zone: Callable[[], tzinfo],
        say: Callable[[str], None],
    ) -> None:
        self._store = store
        self._ringer = ringer
        self._now = now
        # Asked on every look, so a change of time zone is followed.
        self._zone = zone
        self._say = say
        self._known: set[int] = set()

    def start(self) -> None:
        """Say what is being watched."""
        now, tz = self._now(), self._zone()
        checked = self._check_all(now, tz)
        self._known = {alarm.id for alarm, _ in checked}
        count = len(checked)
        self._say(
            f"Watching {count} alarm{'' if count == 1 else 's'}. "
            "Leave this open; press Ctrl+C to stop."
        )
        waiting = [
            (verdict.due, alarm.id, alarm)
            for alarm, verdict in checked
            if verdict.action is Action.WAIT
        ]
        if waiting:
            due, _, alarm = min(waiting)
            self._say(f"Next: {alarm.name}, {describe_due(due, now, tz)}.")

    def tick(self) -> None:
        """One look at the clock."""
        now, tz = self._now(), self._zone()
        checked = self._check_all(now, tz)
        self._announce_new(checked, now, tz)
        self._report_missed(checked, now, tz)
        ringing = [
            (alarm, verdict) for alarm, verdict in checked if verdict.action is Action.RING
        ]
        if ringing:
            self._ring(ringing, tz)

    def _check_all(self, now: datetime, tz: tzinfo) -> Checked:
        # Read from disk on every look: `add` and `remove` in another terminal
        # change the file, and that is how the watcher hears about it.
        alarms = self._store.load()
        return [(alarm, alarm.check(now, tz)) for alarm in alarms if not alarm.finished]

    def _announce_new(self, checked: Checked, now: datetime, tz: tzinfo) -> None:
        """Confirm, in the watcher's own terminal, alarms added since it started."""
        for alarm, verdict in checked:
            if alarm.id not in self._known:
                self._known.add(alarm.id)
                if verdict.action is Action.WAIT:
                    self._say(
                        f"Picked up {alarm.name}. Rings {describe_due(verdict.due, now, tz)}."
                    )

    def _report_missed(self, checked: Checked, now: datetime, tz: tzinfo) -> None:
        """Report occurrences that are too late to ring, and record them."""
        changes: dict[int, Alarm | None] = {}
        for alarm, verdict in checked:
            if not verdict.missed:
                continue
            self._say(self._missed_line(alarm, verdict, now, tz))
            if verdict.action is Action.MISSED:
                changes[alarm.id] = alarm.resolved(verdict.due, Outcome.MISSED)
            # Otherwise today's occurrence is about to ring, and recording that
            # ring moves the alarm past these earlier ones too.
        self._store.apply(changes)

    def _ring(self, ringing: Checked, tz: tzinfo) -> None:
        """Ring everything that is due together, then record what happened."""
        answer = self._ringer.ring(
            [self._ring_line(alarm, verdict, tz) for alarm, verdict in ringing]
        )
        # Nothing has been recorded up to here, on purpose. See the module
        # docstring. Ctrl+C during the ring leaves by the line above.
        now = self._now()  # the ring may have lasted two minutes
        changes: dict[int, Alarm | None]
        if answer is Answer.SNOOZED:
            until = now + SNOOZE
            changes = {alarm.id: alarm.snoozed(verdict.due, until) for alarm, verdict in ringing}
            result = f"Snoozed until {until.astimezone(tz):%H:%M}."
        else:
            outcome, result = _ENDINGS[answer]
            changes = {alarm.id: alarm.resolved(verdict.due, outcome) for alarm, verdict in ringing}
        self._store.apply(changes)
        self._say(result)

    @staticmethod
    def _missed_line(alarm: Alarm, verdict: Verdict, now: datetime, tz: tzinfo) -> str:
        """One line per alarm, however many days it missed."""
        latest = verdict.missed[-1]
        if len(verdict.missed) == 1:
            return (
                f"Missed {alarm.name}: it was due {describe_moment(latest, tz)}, "
                f"{humanize(now - latest)} ago."
            )
        return (
            f"Missed {alarm.name} {len(verdict.missed)} times, "
            f"most recently {describe_moment(latest, tz)}."
        )

    @staticmethod
    def _ring_line(alarm: Alarm, verdict: Verdict, tz: tzinfo) -> str:
        line = f"ALARM {verdict.due.astimezone(tz):%H:%M}: {alarm.name}"
        if verdict.due == alarm.snoozed_until:
            # Only when it is the snooze that is ringing. A repeating alarm
            # whose snooze was missed can be ringing for today instead.
            line += ", snoozed"
        if verdict.late_by > ON_TIME:
            line += f", {humanize(verdict.late_by)} late"
        return line

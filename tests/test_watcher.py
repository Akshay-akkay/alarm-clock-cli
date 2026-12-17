"""The watcher, with a clock the test moves by hand and a ringer that answers
as the test tells it to. Nothing here waits or makes a sound."""

from dataclasses import replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import KOLKATA, ist

from alarm_clock.cli import main
from alarm_clock.ringer import Answer
from alarm_clock.schedule import EVERY_DAY
from alarm_clock.store import Alarm, Outcome, Store, StoreError, WatcherAlreadyRunning
from alarm_clock.watcher import SNOOZE, Watcher, run

LONDON = ZoneInfo("Europe/London")

# A Thursday evening.
NOW = ist(2026, 12, 17, 21, 48)
TEA = NOW + timedelta(minutes=10)  # 21:58
FRIDAY_9 = ist(2026, 12, 18, 9, 0)

WATCHING = "Leave this open; press Ctrl+C to stop."


class FakeClock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


class FakeRinger:
    """Records what it was asked to ring and gives the answers it was told to.

    An answer that is an exception is raised instead, like Ctrl+C mid-ring.
    """

    def __init__(self, clock):
        self.clock = clock
        self.rings = []
        self.answers = []
        self.takes = timedelta(0)
        self.during = None

    def ring(self, lines):
        self.rings.append(list(lines))
        if self.during is not None:
            self.during()
        answer = self.answers.pop(0) if self.answers else Answer.DISMISSED
        if isinstance(answer, BaseException):
            raise answer
        self.clock.moment += self.takes
        return answer


class World:
    def __init__(self, folder):
        self.store = Store(folder)
        self.clock = FakeClock(NOW)
        self.ringer = FakeRinger(self.clock)
        self.said = []
        self.zone = KOLKATA

    def watcher(self):
        return Watcher(
            self.store,
            self.ringer,
            now=self.clock,
            zone=lambda: self.zone,
            say=self.said.append,
        )

    def restart(self):
        """Close the watcher and open a new one, as after Ctrl+C or a crash.
        Only what is on disk carries over."""
        watcher = self.watcher()
        watcher.start()
        self.said.clear()
        return watcher

    def tick_at(self, moment, watcher):
        self.clock.moment = moment
        watcher.tick()

    def daily_standup(self):
        return self.store.add("Standup", clock=time(9, 0), days=EVERY_DAY, after=NOW)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path / "data")


# --- one-off alarms --------------------------------------------------------


def test_nothing_rings_before_its_time(world):
    world.store.add("Tea", at=TEA)
    watcher = world.restart()

    world.tick_at(TEA - timedelta(seconds=1), watcher)

    assert world.ringer.rings == []
    assert world.said == []
    assert len(world.store.load()) == 1


def test_a_one_off_rings_when_due_and_is_gone_once_dismissed(world):
    world.store.add("Tea", at=TEA)
    watcher = world.restart()

    world.tick_at(TEA, watcher)

    assert world.ringer.rings == [["ALARM 21:58: alarm 1 (Tea)"]]
    assert world.said == ["Dismissed."]
    assert world.store.load() == []

    watcher.tick()
    assert len(world.ringer.rings) == 1


def test_an_alarm_with_no_label_rings_by_its_number(world):
    world.store.add("", at=TEA)
    world.tick_at(TEA, world.restart())
    assert world.ringer.rings == [["ALARM 21:58: alarm 1"]]


def test_an_unanswered_one_off_stays_listed_and_never_rings_again(world):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [Answer.UNANSWERED]
    world.ringer.takes = timedelta(minutes=2)
    watcher = world.restart()

    world.tick_at(TEA, watcher)

    assert world.store.load() == [Alarm(1, "Tea", at=TEA, outcome=Outcome.UNANSWERED)]
    assert world.said == ["No answer, so it stopped. `alarm list` shows it as unanswered."]

    watcher.tick()
    world.restart().tick()
    assert len(world.ringer.rings) == 1
    assert world.said == []


# --- late and missed (DESIGN.md, D4) ---------------------------------------


def test_a_fraction_of_a_second_late_is_not_called_late(world):
    world.store.add("Tea", at=TEA)
    world.tick_at(TEA + timedelta(seconds=0.9), world.restart())
    assert world.ringer.rings == [["ALARM 21:58: alarm 1 (Tea)"]]


def test_a_little_late_rings_and_says_how_late(world):
    world.store.add("Tea", at=TEA)
    world.tick_at(TEA + timedelta(minutes=3), world.restart())
    assert world.ringer.rings == [["ALARM 21:58: alarm 1 (Tea), 3m late"]]


def test_exactly_ten_minutes_late_still_rings(world):
    world.store.add("Tea", at=TEA)
    world.tick_at(TEA + timedelta(minutes=10), world.restart())
    assert world.ringer.rings == [["ALARM 21:58: alarm 1 (Tea), 10m late"]]


def test_more_than_ten_minutes_late_is_reported_as_missed_and_does_not_ring(world):
    world.store.add("Tea", at=TEA)
    watcher = world.restart()

    world.tick_at(TEA + timedelta(minutes=11), watcher)

    assert world.ringer.rings == []
    assert world.said == ["Missed alarm 1 (Tea): it was due Thu 17 Dec 21:58, 11m ago."]
    assert world.store.load() == [Alarm(1, "Tea", at=TEA, outcome=Outcome.MISSED)]


def test_a_miss_is_reported_once_not_on_every_look_or_every_restart(world):
    world.store.add("Tea", at=TEA)
    watcher = world.restart()
    world.tick_at(TEA + timedelta(minutes=11), watcher)
    assert len(world.said) == 1

    watcher.tick()
    assert len(world.said) == 1

    world.restart().tick()
    assert world.said == []
    assert world.ringer.rings == []


# --- snooze ----------------------------------------------------------------


def test_snooze_rings_again_five_minutes_after_the_answer_and_survives_a_restart(world):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [Answer.SNOOZED, Answer.DISMISSED]
    world.ringer.takes = timedelta(seconds=20)
    watcher = world.restart()

    world.tick_at(TEA, watcher)

    assert SNOOZE == timedelta(minutes=5)
    until = TEA + timedelta(seconds=20) + SNOOZE
    assert world.store.load() == [Alarm(1, "Tea", at=TEA, snoozed_until=until)]
    assert world.said == ["Snoozed until 22:03."]

    world.tick_at(until - timedelta(seconds=1), watcher)
    assert len(world.ringer.rings) == 1

    world.tick_at(until, world.restart())
    assert world.ringer.rings[1] == ["ALARM 22:03: alarm 1 (Tea), snoozed"]
    assert world.store.load() == []


def test_a_snoozed_alarm_can_be_snoozed_again(world):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [Answer.SNOOZED, Answer.SNOOZED, Answer.DISMISSED]
    watcher = world.restart()

    world.tick_at(TEA, watcher)
    world.tick_at(TEA + SNOOZE, watcher)
    world.tick_at(TEA + SNOOZE + SNOOZE, watcher)

    assert [lines[0] for lines in world.ringer.rings] == [
        "ALARM 21:58: alarm 1 (Tea)",
        "ALARM 22:03: alarm 1 (Tea), snoozed",
        "ALARM 22:08: alarm 1 (Tea), snoozed",
    ]
    assert world.store.load() == []


def test_a_snooze_that_comes_due_while_the_watcher_is_closed_is_missed(world):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [Answer.SNOOZED]
    world.tick_at(TEA, world.restart())

    world.tick_at(TEA + SNOOZE + timedelta(minutes=11), world.restart())

    assert len(world.ringer.rings) == 1
    assert world.said == ["Missed alarm 1 (Tea): it was due Thu 17 Dec 22:03, 11m ago."]
    # Kept at the snooze time, the time that was just reported.
    assert world.store.load() == [Alarm(1, "Tea", at=TEA + SNOOZE, outcome=Outcome.MISSED)]


def listed(world, capsys, now):
    """What `alarm list` prints at `now`."""
    capsys.readouterr()
    assert main(["list"], now=now, tz=KOLKATA, folder=world.store.folder) == 0
    return capsys.readouterr().out


def test_list_shows_a_missed_snooze_at_the_same_time_the_watcher_reports(world, capsys):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [Answer.SNOOZED]
    world.tick_at(TEA, world.restart())
    later = TEA + SNOOZE + timedelta(minutes=11)

    before_the_watcher_saw_it = listed(world, capsys, later)
    world.tick_at(later, world.restart())
    after_the_watcher_recorded_it = listed(world, capsys, later)

    assert world.said == ["Missed alarm 1 (Tea): it was due Thu 17 Dec 22:03, 11m ago."]
    assert "missed Thu 17 Dec 22:03" in before_the_watcher_saw_it
    assert "missed Thu 17 Dec 22:03" in after_the_watcher_recorded_it


def test_list_shows_an_unanswered_snooze_at_the_time_it_rang(world, capsys):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [Answer.SNOOZED, Answer.UNANSWERED]
    watcher = world.restart()
    world.tick_at(TEA, watcher)

    world.tick_at(TEA + SNOOZE, watcher)

    assert world.ringer.rings[1] == ["ALARM 22:03: alarm 1 (Tea), snoozed"]
    assert "unanswered Thu 17 Dec 22:03" in listed(world, capsys, TEA + timedelta(hours=1))


# --- repeating alarms ------------------------------------------------------


def test_a_repeating_alarm_rings_each_day_and_only_once_a_day(world):
    world.daily_standup()
    watcher = world.restart()

    world.tick_at(FRIDAY_9, watcher)

    assert world.ringer.rings == [["ALARM 09:00: alarm 1 (Standup)"]]
    assert world.store.load() == [
        Alarm(
            1,
            "Standup",
            clock=time(9, 0),
            days=EVERY_DAY,
            after=FRIDAY_9,
            outcome=Outcome.DISMISSED,
        )
    ]

    world.tick_at(FRIDAY_9 + timedelta(seconds=1), watcher)
    world.tick_at(FRIDAY_9 + timedelta(hours=23, minutes=59), watcher)
    assert len(world.ringer.rings) == 1

    world.tick_at(FRIDAY_9 + timedelta(days=1), watcher)
    assert len(world.ringer.rings) == 2


def test_a_repeating_alarm_only_rings_on_its_days(world):
    world.store.add("Review", clock=time(9, 0), days=frozenset({0, 2, 4}), after=NOW)
    watcher = world.restart()

    world.tick_at(FRIDAY_9, watcher)
    world.tick_at(FRIDAY_9 + timedelta(days=1), watcher)  # Saturday
    world.tick_at(FRIDAY_9 + timedelta(days=2), watcher)  # Sunday
    assert len(world.ringer.rings) == 1
    assert world.said == ["Dismissed."]

    world.tick_at(FRIDAY_9 + timedelta(days=3), watcher)  # Monday
    assert len(world.ringer.rings) == 2


def test_several_missed_days_give_one_line_and_no_rings(world):
    world.daily_standup()
    watcher = world.restart()

    world.tick_at(ist(2026, 12, 21, 15, 0), watcher)  # Monday afternoon

    assert world.ringer.rings == []
    assert world.said == ["Missed alarm 1 (Standup) 4 times, most recently Mon 21 Dec 09:00."]
    [standup] = world.store.load()
    assert standup.after == ist(2026, 12, 21, 9, 0)
    assert standup.outcome is Outcome.MISSED

    watcher.tick()
    assert len(world.said) == 1

    world.tick_at(ist(2026, 12, 22, 9, 0), watcher)
    assert world.ringer.rings == [["ALARM 09:00: alarm 1 (Standup)"]]


def test_todays_alarm_rings_late_and_the_earlier_days_are_reported_as_missed(world):
    world.daily_standup()
    watcher = world.restart()

    world.tick_at(ist(2026, 12, 20, 9, 3), watcher)  # Sunday, three minutes late

    assert world.said == [
        "Missed alarm 1 (Standup) 2 times, most recently Sat 19 Dec 09:00.",
        "Dismissed.",
    ]
    assert world.ringer.rings == [["ALARM 09:00: alarm 1 (Standup), 3m late"]]
    assert world.store.load()[0].after == ist(2026, 12, 20, 9, 0)

    watcher.tick()
    assert len(world.said) == 2
    assert len(world.ringer.rings) == 1


def test_snoozing_a_repeating_alarm_rings_it_again_and_keeps_its_schedule(world):
    world.daily_standup()
    world.ringer.answers = [Answer.SNOOZED, Answer.DISMISSED]
    watcher = world.restart()

    world.tick_at(FRIDAY_9, watcher)
    [standup] = world.store.load()
    assert standup.snoozed_until == FRIDAY_9 + SNOOZE
    assert standup.after == FRIDAY_9

    world.tick_at(FRIDAY_9 + SNOOZE, watcher)
    assert world.ringer.rings[1] == ["ALARM 09:05: alarm 1 (Standup), snoozed"]
    [standup] = world.store.load()
    assert standup.snoozed_until is None
    assert standup.outcome is Outcome.DISMISSED

    world.tick_at(FRIDAY_9 + timedelta(hours=1), watcher)
    assert len(world.ringer.rings) == 2
    world.tick_at(FRIDAY_9 + timedelta(days=1), watcher)
    assert world.ringer.rings[2] == ["ALARM 09:00: alarm 1 (Standup)"]


def test_a_missed_snooze_and_the_days_after_it_are_reported_in_one_line(world):
    world.daily_standup()
    world.ringer.answers = [Answer.SNOOZED]
    world.tick_at(FRIDAY_9, world.restart())
    watcher = world.restart()

    world.tick_at(ist(2026, 12, 21, 15, 0), watcher)  # Monday afternoon

    # The snooze, then Saturday, Sunday and Monday.
    assert world.said == ["Missed alarm 1 (Standup) 4 times, most recently Mon 21 Dec 09:00."]
    assert len(world.ringer.rings) == 1
    [standup] = world.store.load()
    assert standup.snoozed_until is None
    assert standup.after == ist(2026, 12, 21, 9, 0)
    assert standup.outcome is Outcome.MISSED

    watcher.tick()
    world.tick_at(ist(2026, 12, 21, 15, 1), watcher)
    assert len(world.said) == 1

    world.tick_at(ist(2026, 12, 22, 9, 0), watcher)
    assert world.ringer.rings[1] == ["ALARM 09:00: alarm 1 (Standup)"]


def test_a_missed_snooze_is_reported_and_todays_alarm_still_rings(world):
    world.daily_standup()
    world.ringer.answers = [Answer.SNOOZED, Answer.DISMISSED]
    world.tick_at(FRIDAY_9, world.restart())
    watcher = world.restart()

    world.tick_at(FRIDAY_9 + timedelta(days=1, minutes=2), watcher)  # Saturday 09:02

    assert world.said == [
        "Missed alarm 1 (Standup): it was due Fri 18 Dec 09:05, 23h 57m ago.",
        "Dismissed.",
    ]
    # Today's alarm, two minutes late. It is not the snooze, so it does not say so.
    assert world.ringer.rings[1] == ["ALARM 09:00: alarm 1 (Standup), 2m late"]
    [standup] = world.store.load()
    assert standup.snoozed_until is None
    assert standup.after == FRIDAY_9 + timedelta(days=1)

    watcher.tick()
    assert len(world.said) == 2
    assert len(world.ringer.rings) == 2


def test_a_missed_snooze_with_no_day_passed_is_one_miss_and_the_schedule_carries_on(world):
    world.daily_standup()
    world.ringer.answers = [Answer.SNOOZED]
    world.tick_at(FRIDAY_9, world.restart())
    watcher = world.restart()

    world.tick_at(FRIDAY_9 + timedelta(hours=1), watcher)

    assert world.said == ["Missed alarm 1 (Standup): it was due Fri 18 Dec 09:05, 55m ago."]
    watcher.tick()
    assert len(world.said) == 1

    world.tick_at(FRIDAY_9 + timedelta(days=1), watcher)
    assert world.ringer.rings[1] == ["ALARM 09:00: alarm 1 (Standup)"]


# --- several alarms --------------------------------------------------------


LATER_ALARM = Alarm(3, "Later", at=TEA + timedelta(hours=1))

AFTER_ONE_ANSWER_FOR_BOTH = {
    Answer.SNOOZED: [
        Alarm(1, "Tea", at=TEA, snoozed_until=TEA + SNOOZE),
        Alarm(2, "Call", at=TEA, snoozed_until=TEA + SNOOZE),
        LATER_ALARM,
    ],
    Answer.DISMISSED: [LATER_ALARM],
    Answer.UNANSWERED: [
        Alarm(1, "Tea", at=TEA, outcome=Outcome.UNANSWERED),
        Alarm(2, "Call", at=TEA, outcome=Outcome.UNANSWERED),
        LATER_ALARM,
    ],
}


@pytest.mark.parametrize("answer", AFTER_ONE_ANSWER_FOR_BOTH, ids=lambda answer: answer.value)
def test_alarms_due_at_the_same_moment_ring_together_and_share_the_answer(world, answer):
    world.store.add("Tea", at=TEA)
    world.store.add("Call", at=TEA)
    world.store.add("Later", at=TEA + timedelta(hours=1))
    world.ringer.answers = [answer]
    watcher = world.restart()

    world.tick_at(TEA, watcher)

    assert world.ringer.rings == [
        ["ALARM 21:58: alarm 1 (Tea)", "ALARM 21:58: alarm 2 (Call)"]
    ]
    assert world.store.load() == AFTER_ONE_ANSWER_FOR_BOTH[answer]

    watcher.tick()  # neither rings a second time
    assert len(world.ringer.rings) == 1


def test_a_repeating_alarm_and_a_one_off_due_together_share_a_dismissal(world):
    world.daily_standup()
    world.store.add("Call", at=FRIDAY_9)
    watcher = world.restart()

    world.tick_at(FRIDAY_9, watcher)

    assert world.ringer.rings == [
        ["ALARM 09:00: alarm 1 (Standup)", "ALARM 09:00: alarm 2 (Call)"]
    ]
    [standup] = world.store.load()
    assert (standup.after, standup.outcome) == (FRIDAY_9, Outcome.DISMISSED)


def test_an_alarm_that_comes_due_during_a_ring_rings_next_and_says_it_is_late(world):
    world.store.add("Tea", at=TEA)
    world.store.add("Call", at=TEA + timedelta(minutes=1))
    world.ringer.takes = timedelta(minutes=2)
    watcher = world.restart()

    world.tick_at(TEA, watcher)
    assert world.ringer.rings == [["ALARM 21:58: alarm 1 (Tea)"]]

    watcher.tick()  # the clock now reads 22:00, after the two-minute ring
    assert world.ringer.rings[1] == ["ALARM 21:59: alarm 2 (Call), 1m late"]
    assert world.store.load() == []


# --- crashes, and changes made from another terminal -----------------------


def test_ctrl_c_during_a_ring_records_nothing_so_the_alarm_rings_again(world):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [KeyboardInterrupt()]
    watcher = world.restart()
    before = world.store.path.read_bytes()

    with pytest.raises(KeyboardInterrupt):
        world.tick_at(TEA, watcher)

    assert world.store.path.read_bytes() == before
    assert world.said == []

    world.tick_at(TEA + timedelta(minutes=5), world.restart())
    assert world.ringer.rings[1] == ["ALARM 21:58: alarm 1 (Tea), 5m late"]
    assert world.store.load() == []


def test_ctrl_c_during_a_ring_then_a_long_gap_is_reported_as_missed(world):
    world.store.add("Tea", at=TEA)
    world.ringer.answers = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        world.tick_at(TEA, world.restart())

    world.tick_at(TEA + timedelta(hours=1), world.restart())

    assert len(world.ringer.rings) == 1
    assert world.said == ["Missed alarm 1 (Tea): it was due Thu 17 Dec 21:58, 1h ago."]
    assert world.store.load() == [Alarm(1, "Tea", at=TEA, outcome=Outcome.MISSED)]


@pytest.mark.parametrize("answer", [Answer.SNOOZED, Answer.UNANSWERED, Answer.DISMISSED])
def test_an_alarm_removed_while_it_rings_stays_removed(world, answer):
    world.store.add("Tea", at=TEA)
    world.store.add("Other", at=TEA + timedelta(hours=1))
    world.ringer.answers = [answer]
    world.ringer.during = lambda: world.store.remove(1)

    world.tick_at(TEA, world.restart())

    assert [alarm.label for alarm in world.store.load()] == ["Other"]


def test_an_alarm_added_from_another_terminal_is_picked_up_and_confirmed(world):
    watcher = world.restart()
    world.store.add("Tea", at=TEA)

    watcher.tick()
    assert world.said == ["Picked up alarm 1 (Tea). Rings Thu 17 Dec 21:58 (in 10m)."]

    watcher.tick()
    assert len(world.said) == 1

    world.tick_at(TEA, watcher)
    assert world.ringer.rings == [["ALARM 21:58: alarm 1 (Tea)"]]


def test_an_alarm_removed_from_another_terminal_does_not_ring(world):
    world.store.add("Tea", at=TEA)
    watcher = world.restart()
    world.store.remove(1)

    world.tick_at(TEA, watcher)

    assert world.ringer.rings == []


def test_an_unreadable_alarm_file_stops_the_watcher_with_the_reason(world):
    world.store.add("Tea", at=TEA)
    watcher = world.restart()
    world.store.path.write_text("{ not json")

    with pytest.raises(StoreError, match="has not been changed"):
        watcher.tick()
    assert world.store.path.read_text() == "{ not json"


# --- time zones ------------------------------------------------------------


def test_a_repeating_alarm_follows_the_local_clock_to_a_new_time_zone(world):
    world.store.add("Wake", clock=time(7, 30), days=EVERY_DAY, after=NOW)
    watcher = world.restart()
    world.zone = LONDON  # flew to London overnight

    world.tick_at(ist(2026, 12, 18, 7, 30), watcher)  # 07:30 in Kolkata is 02:00 in London
    assert world.ringer.rings == []

    world.tick_at(datetime(2026, 12, 18, 7, 30, tzinfo=LONDON), watcher)
    assert world.ringer.rings == [["ALARM 07:30: alarm 1 (Wake)"]]


def test_a_one_off_keeps_its_instant_in_a_new_time_zone(world):
    world.store.add("Tea", at=TEA)
    watcher = world.restart()
    world.zone = LONDON

    world.tick_at(TEA, watcher)

    # The same instant, shown on the London clock: 21:58 in Kolkata is 16:28.
    assert world.ringer.rings == [["ALARM 16:28: alarm 1 (Tea)"]]


# --- starting and running --------------------------------------------------


def test_start_says_how_many_alarms_and_which_is_next(world):
    world.store.add("Standup", at=ist(2026, 12, 18, 7, 30))
    world.store.add("Tea", at=TEA)
    old = world.store.add("Old", at=NOW - timedelta(hours=1))
    world.store.apply({old.id: replace(old, outcome=Outcome.MISSED)})

    watcher = world.watcher()
    watcher.start()

    assert world.said == [
        f"Watching 2 alarms. {WATCHING}",
        "Next: alarm 2 (Tea), Thu 17 Dec 21:58 (in 10m).",
    ]

    watcher.tick()  # the alarms it started with are not "picked up" again
    assert len(world.said) == 2


def test_start_with_one_alarm_or_none(world):
    world.watcher().start()
    assert world.said == [f"Watching 0 alarms. {WATCHING}"]

    world.said.clear()
    world.store.add("Tea", at=TEA)
    world.watcher().start()
    assert world.said[0] == f"Watching 1 alarm. {WATCHING}"


def test_a_finished_one_off_is_left_alone(world):
    old = world.store.add("Old", at=TEA)
    world.store.apply({old.id: replace(old, outcome=Outcome.UNANSWERED)})
    before = world.store.path.read_bytes()

    world.tick_at(TEA + timedelta(days=3), world.restart())

    assert world.ringer.rings == []
    assert world.said == []
    assert world.store.path.read_bytes() == before


def test_run_holds_the_watcher_lock_and_keeps_looking_until_interrupted(world):
    world.store.add("Tea", at=TEA)
    world.clock.moment = TEA - timedelta(seconds=2)
    naps = []

    def nap(seconds):
        naps.append(seconds)
        assert world.store.watcher_running()
        world.clock.moment += timedelta(seconds=seconds)
        if len(naps) == 4:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(
            world.store,
            world.ringer,
            now=world.clock,
            zone=lambda: KOLKATA,
            sleep=nap,
            say=world.said.append,
        )

    assert naps == [1.0, 1.0, 1.0, 1.0]
    assert world.said == [
        f"Watching 1 alarm. {WATCHING}",
        "Next: alarm 1 (Tea), Thu 17 Dec 21:58 (in 2s).",
        "Dismissed.",
    ]
    assert world.ringer.rings == [["ALARM 21:58: alarm 1 (Tea)"]]
    assert not world.store.watcher_running()


def test_run_refuses_to_start_beside_another_watcher(world):
    world.store.add("Tea", at=TEA)
    world.clock.moment = TEA

    def must_not_get_this_far(seconds):
        pytest.fail("a second watcher started looking")

    with world.store.watcher_lock():
        with pytest.raises(WatcherAlreadyRunning):
            run(
                Store(world.store.folder),
                world.ringer,
                now=world.clock,
                zone=lambda: KOLKATA,
                sleep=must_not_get_this_far,
                say=world.said.append,
            )

    assert world.said == []
    assert world.ringer.rings == []

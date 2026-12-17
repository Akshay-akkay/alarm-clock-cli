import fcntl
import json
import os
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from time import monotonic

import pytest
from conftest import CHILD_ENV, KOLKATA

from alarm_clock.schedule import Action
from alarm_clock.store import (
    Alarm,
    NoSuchAlarm,
    Outcome,
    Store,
    StoreError,
    WatcherAlreadyRunning,
)

LATER = datetime(2027, 1, 1, 7, 30, tzinfo=UTC)
CREATED = datetime(2026, 12, 17, 16, 18, tzinfo=UTC)
WEEKDAYS = frozenset({0, 1, 2, 3, 4})


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data")


def reopened(store):
    """A second Store on the same folder: only what reached the disk."""
    return Store(store.folder)


# --- the Alarm record ------------------------------------------------------


def test_alarm_is_one_off_or_repeating_never_both_or_neither():
    Alarm(1, "", at=LATER)
    Alarm(1, "", clock=time(9, 0), days=WEEKDAYS, after=CREATED)
    with pytest.raises(ValueError):
        Alarm(1, "")
    with pytest.raises(ValueError):
        Alarm(1, "", at=LATER, clock=time(9, 0), days=WEEKDAYS, after=CREATED)
    with pytest.raises(ValueError):
        Alarm(1, "", clock=time(9, 0), days=frozenset(), after=CREATED)
    with pytest.raises(ValueError):
        Alarm(1, "", clock=time(9, 0), days=frozenset({7}), after=CREATED)
    with pytest.raises(ValueError, match="naive"):
        Alarm(1, "", at=datetime(2027, 1, 1, 7, 30))


def test_an_alarm_holds_its_times_in_utc_whatever_zone_they_came_in():
    one_pm_in_kolkata = datetime(2027, 1, 1, 13, 0, tzinfo=KOLKATA)
    once = Alarm(1, "", at=one_pm_in_kolkata)
    assert once.at.utcoffset() == timedelta(0)
    assert once == Alarm(1, "", at=LATER)

    repeating = Alarm(2, "", clock=time(9, 0), days=WEEKDAYS, after=one_pm_in_kolkata)
    assert repeating.after.utcoffset() == timedelta(0)


def test_alarm_check_uses_the_scheduling_rules():
    once = Alarm(1, "", at=LATER)
    assert once.check(LATER, KOLKATA).action is Action.RING

    daily = Alarm(2, "", clock=time(9, 0), days=WEEKDAYS, after=CREATED)
    verdict = daily.check(CREATED, KOLKATA)
    assert verdict.action is Action.WAIT
    # Created Thursday 21:48 in Kolkata, so the next 09:00 is Friday.
    assert verdict.due == datetime(2026, 12, 18, 9, 0, tzinfo=KOLKATA)


def test_alarm_name():
    assert Alarm(3, "Tea", at=LATER).name == "alarm 3 (Tea)"
    assert Alarm(3, "", at=LATER).name == "alarm 3"


def test_a_snoozed_alarm_is_checked_against_its_snooze_time():
    snoozed = Alarm(1, "", at=LATER, snoozed_until=LATER + timedelta(minutes=5))

    assert snoozed.check(LATER + timedelta(minutes=4), KOLKATA).action is Action.WAIT
    verdict = snoozed.check(LATER + timedelta(minutes=5), KOLKATA)
    assert verdict.action is Action.RING
    assert verdict.due == LATER + timedelta(minutes=5)


def snoozed_daily_standup():
    """Daily at 09:00 in Kolkata. Friday's was snoozed until 09:05 and then
    nobody was there for the snooze."""
    friday = datetime(2026, 12, 18, 9, 0, tzinfo=KOLKATA)
    alarm = Alarm(
        1,
        "Standup",
        clock=time(9, 0),
        days=frozenset(range(7)),
        after=friday,
        snoozed_until=friday + timedelta(minutes=5),
    )
    return alarm, friday


def test_a_missed_snooze_on_a_repeating_alarm_is_one_miss_if_no_day_has_passed():
    alarm, friday = snoozed_daily_standup()
    snooze = friday + timedelta(minutes=5)

    verdict = alarm.check(friday + timedelta(hours=1), KOLKATA)

    assert verdict.action is Action.MISSED
    assert verdict.due == snooze
    assert verdict.missed == (snooze,)


def test_a_missed_snooze_and_the_missed_days_after_it_are_one_verdict():
    alarm, friday = snoozed_daily_standup()
    day = timedelta(days=1)

    verdict = alarm.check(friday + 3 * day + timedelta(hours=6), KOLKATA)  # Monday 15:00

    assert verdict.action is Action.MISSED
    assert verdict.due == friday + 3 * day
    assert verdict.missed == (
        friday + timedelta(minutes=5),  # the snooze
        friday + day,
        friday + 2 * day,
        friday + 3 * day,
    )


def test_a_missed_snooze_does_not_stop_todays_alarm_from_ringing():
    alarm, friday = snoozed_daily_standup()
    saturday = friday + timedelta(days=1)

    verdict = alarm.check(saturday + timedelta(minutes=2), KOLKATA)

    assert verdict.action is Action.RING
    assert verdict.due == saturday
    assert verdict.late_by == timedelta(minutes=2)
    assert verdict.missed == (friday + timedelta(minutes=5),)


def test_a_snooze_that_is_waiting_or_due_is_all_that_matters_on_a_repeating_alarm():
    alarm, friday = snoozed_daily_standup()
    snooze = friday + timedelta(minutes=5)

    assert alarm.check(friday + timedelta(minutes=4), KOLKATA).action is Action.WAIT
    ringing = alarm.check(snooze + timedelta(minutes=10), KOLKATA)
    assert ringing.action is Action.RING
    assert ringing.due == snooze
    assert ringing.missed == ()


def test_only_a_one_off_with_an_outcome_is_finished():
    assert not Alarm(1, "", at=LATER).finished
    assert not Alarm(1, "", at=LATER, snoozed_until=LATER).finished
    assert Alarm(1, "", at=LATER, outcome=Outcome.MISSED).finished
    assert Alarm(1, "", at=LATER, outcome=Outcome.UNANSWERED).finished

    repeating = Alarm(
        2, "", clock=time(9, 0), days=WEEKDAYS, after=CREATED, outcome=Outcome.MISSED
    )
    assert not repeating.finished


def test_an_alarm_refuses_an_outcome_that_is_not_one_or_a_finished_snooze():
    with pytest.raises(ValueError, match="Outcome"):
        Alarm(1, "", at=LATER, outcome="missed")
    with pytest.raises(ValueError, match="finished"):
        Alarm(1, "", at=LATER, outcome=Outcome.MISSED, snoozed_until=LATER)
    with pytest.raises(ValueError, match="naive"):
        Alarm(1, "", at=LATER, snoozed_until=datetime(2027, 1, 1, 7, 35))


def test_what_becomes_of_a_one_off():
    once = Alarm(1, "Tea", at=LATER, snoozed_until=LATER + timedelta(minutes=5))

    assert once.resolved(LATER, Outcome.DISMISSED) is None
    for outcome in (Outcome.MISSED, Outcome.UNANSWERED):
        assert once.resolved(LATER, outcome) == Alarm(1, "Tea", at=LATER, outcome=outcome)

    # When it was the snooze that rang or was missed, the snooze time is the
    # one kept. The watcher reports that time, and `alarm list` reads this.
    snooze = LATER + timedelta(minutes=5)
    for outcome in (Outcome.MISSED, Outcome.UNANSWERED):
        assert once.resolved(snooze, outcome) == Alarm(1, "Tea", at=snooze, outcome=outcome)

    until = LATER + timedelta(minutes=9)
    assert once.snoozed(LATER, until) == Alarm(1, "Tea", at=LATER, snoozed_until=until)


def test_what_becomes_of_a_repeating_alarm():
    repeating = Alarm(2, "Review", clock=time(9, 0), days=WEEKDAYS, after=CREATED)
    due = CREATED + timedelta(hours=11)
    until = due + timedelta(minutes=5)

    for outcome in Outcome:
        assert repeating.resolved(due, outcome) == replace(
            repeating, after=due, outcome=outcome
        )
    assert repeating.snoozed(due, until) == replace(repeating, after=due, snoozed_until=until)

    # When the snooze itself has rung: the snooze is cleared, and `after`
    # never moves backwards.
    snoozed = repeating.snoozed(due, until)
    done = snoozed.resolved(until, Outcome.DISMISSED)
    assert done == replace(repeating, after=until, outcome=Outcome.DISMISSED)
    assert snoozed.resolved(CREATED - timedelta(days=1), Outcome.MISSED).after == due


# --- reading and writing ---------------------------------------------------


def test_nothing_stored_yet_is_an_empty_list_and_creates_nothing(store):
    assert store.load() == []
    assert not store.watcher_running()
    assert not store.folder.exists()


def test_a_one_off_alarm_survives_a_restart(store):
    added = store.add("Standup", at=LATER)

    assert added == Alarm(1, "Standup", at=LATER)
    assert reopened(store).load() == [added]


def test_a_repeating_alarm_survives_a_restart(store):
    added = store.add("Review", clock=time(9, 0), days=WEEKDAYS, after=CREATED)

    assert added == Alarm(1, "Review", clock=time(9, 0), days=WEEKDAYS, after=CREATED)
    assert reopened(store).load() == [added]


def test_times_are_stored_in_utc_whatever_zone_they_came_in(store):
    store.add("Standup", at=datetime(2027, 1, 1, 13, 0, tzinfo=KOLKATA))

    stored = json.loads(store.path.read_text())["alarms"][0]["at"]
    assert stored == "2027-01-01T07:30:00+00:00"


def test_a_time_without_a_zone_is_refused(store):
    with pytest.raises(ValueError, match="naive"):
        store.add("Standup", at=datetime(2027, 1, 1, 7, 30))
    assert not store.path.exists()


def test_the_file_is_readable_json(store):
    store.add("Standup", at=LATER)
    store.add("Review", clock=time(9, 0), days=frozenset({4, 0, 2}), after=CREATED)

    assert json.loads(store.path.read_text()) == {
        "version": 1,
        "next_id": 3,
        "alarms": [
            {"id": 1, "label": "Standup", "at": "2027-01-01T07:30:00+00:00"},
            {
                "id": 2,
                "label": "Review",
                "clock": "09:00",
                "days": [0, 2, 4],
                "after": "2026-12-17T16:18:00+00:00",
            },
        ],
    }


def test_a_snooze_and_an_outcome_survive_a_restart(store):
    once = store.add("Tea", at=LATER)
    repeating = store.add("Review", clock=time(9, 0), days=WEEKDAYS, after=CREATED)
    snoozed = replace(once, snoozed_until=LATER + timedelta(minutes=5))
    missed = replace(repeating, outcome=Outcome.MISSED)

    store.apply({1: snoozed, 2: missed})

    assert reopened(store).load() == [snoozed, missed]
    raw = json.loads(store.path.read_text())["alarms"]
    assert raw[0]["snoozed_until"] == "2027-01-01T07:35:00+00:00"
    assert "outcome" not in raw[0]
    assert raw[1]["outcome"] == "missed"
    assert "snoozed_until" not in raw[1]


def test_labels_keep_their_characters(store):
    store.add('Tea ☕ "break"\\', at=LATER)
    assert reopened(store).load()[0].label == 'Tea ☕ "break"\\'


# --- ids -------------------------------------------------------------------


def test_ids_count_up(store):
    assert [store.add("", at=LATER).id for _ in range(3)] == [1, 2, 3]


def test_an_id_is_never_reused_even_after_removing_the_newest(store):
    store.add("one", at=LATER)
    store.add("two", at=LATER)
    store.remove(2)

    assert reopened(store).add("three", at=LATER).id == 3


def test_an_id_in_use_is_never_handed_out_even_if_next_id_is_wrong(store):
    store.add("one", at=LATER)
    store.add("two", at=LATER)
    raw = json.loads(store.path.read_text())
    raw["next_id"] = 1  # edited by hand
    store.path.write_text(json.dumps(raw))

    assert store.add("three", at=LATER).id == 3


# --- remove ----------------------------------------------------------------


def test_remove_returns_the_alarm_and_takes_it_off_disk(store):
    store.add("one", at=LATER)
    two = store.add("two", at=LATER)

    assert store.remove(2) == two
    assert [alarm.label for alarm in reopened(store).load()] == ["one"]


def test_removing_an_unknown_id_says_so_and_changes_nothing(store):
    store.add("one", at=LATER)
    before = store.path.read_bytes()

    with pytest.raises(NoSuchAlarm, match="No alarm with id 7"):
        store.remove(7)
    assert store.path.read_bytes() == before


# --- apply -----------------------------------------------------------------


def test_apply_replaces_and_removes_by_id_and_leaves_the_rest(store):
    one = store.add("one", at=LATER)
    two = store.add("two", at=LATER)
    three = store.add("three", at=LATER)

    store.apply({1: replace(one, outcome=Outcome.MISSED), 2: None})

    assert reopened(store).load() == [replace(one, outcome=Outcome.MISSED), three]
    assert store.add("four", at=LATER).id == 4  # removing this way frees no id either
    assert two not in store.load()


def test_apply_does_not_bring_back_an_alarm_that_was_removed_meanwhile(store):
    one = store.add("one", at=LATER)
    store.add("two", at=LATER)
    store.remove(1)

    store.apply({1: replace(one, snoozed_until=LATER)})

    assert [alarm.label for alarm in reopened(store).load()] == ["two"]


def test_apply_with_nothing_to_change_touches_nothing(store):
    store.apply({})
    assert not store.folder.exists()


# --- failure half way through ----------------------------------------------


def test_an_error_while_editing_saves_nothing(store):
    store.add("one", at=LATER)
    before = store.path.read_bytes()

    with pytest.raises(RuntimeError):
        with store.editing() as contents:
            contents.alarms.clear()
            raise RuntimeError("something went wrong half way")

    assert store.path.read_bytes() == before


def test_a_crash_during_a_save_leaves_the_old_file_whole(store, monkeypatch):
    store.add("one", at=LATER)
    before = store.path.read_bytes()

    def crash(source, destination):
        raise OSError("power cut before the rename")

    monkeypatch.setattr(os, "replace", crash)
    with pytest.raises(OSError):
        store.add("two", at=LATER)
    monkeypatch.undo()

    assert store.path.read_bytes() == before
    assert [alarm.label for alarm in store.load()] == ["one"]
    # And the leftover temporary file does not get in the way of the next save.
    store.add("two", at=LATER)
    assert [alarm.label for alarm in reopened(store).load()] == ["one", "two"]


def test_a_save_leaves_no_temporary_file_behind(store):
    store.add("one", at=LATER)
    assert sorted(path.name for path in store.folder.iterdir()) == [
        "alarms.json",
        "alarms.lock",
    ]


# --- a file we cannot read -------------------------------------------------

GOOD_ONCE = {"id": 1, "label": "x", "at": "2027-01-01T07:30:00+00:00"}
GOOD_REPEAT = {
    "id": 2,
    "label": "y",
    "clock": "09:00",
    "days": [0, 2],
    "after": "2026-12-17T16:18:00+00:00",
}


def file_with(*alarms, **changes):
    return json.dumps({"version": 1, "next_id": 9, "alarms": list(alarms), **changes})


UNREADABLE = {
    "empty file": "",
    "not json": "alarms: none",
    "cut off half way": file_with(GOOD_ONCE)[:40],
    "not utf-8": b"\xff\xfe\x00",
    "a list at the top": "[]",
    "no version": json.dumps({"next_id": 1, "alarms": []}),
    "a newer version": file_with(version=2),
    "alarms is not a list": file_with(alarms={}),
    "no next_id": json.dumps({"version": 1, "alarms": []}),
    "an unknown field at the top": file_with(GOOD_ONCE, theme="dark"),
    "an unknown field in an alarm": file_with({**GOOD_ONCE, "sound": "Glass"}),
    "next_id is not a number": file_with(next_id="3"),
    "next_id is zero": file_with(next_id=0),
    "an alarm is not an object": file_with("alarm"),
    "no id": file_with({"label": "x", "at": GOOD_ONCE["at"]}),
    "id is text": file_with({**GOOD_ONCE, "id": "1"}),
    "id is true": file_with({**GOOD_ONCE, "id": True}),
    "no label": file_with({"id": 1, "at": GOOD_ONCE["at"]}),
    "label is a number": file_with({**GOOD_ONCE, "label": 5}),
    "time is not a time": file_with({**GOOD_ONCE, "at": "soon"}),
    "time is a number": file_with({**GOOD_ONCE, "at": 1798788600}),
    "time has no zone": file_with({**GOOD_ONCE, "at": "2027-01-01T07:30:00"}),
    "time before the calendar starts": file_with(
        {**GOOD_ONCE, "at": "0001-01-01T00:00:00+05:00"}
    ),
    "time at the end of the calendar": file_with(
        {**GOOD_ONCE, "at": "9999-12-31T23:59:59+00:00"}
    ),
    "time centuries ago": file_with({**GOOD_ONCE, "at": "1066-10-14T09:00:00+00:00"}),
    "repeating since the end of the calendar": file_with(
        {**GOOD_REPEAT, "after": "9999-12-25T00:00:00+00:00"}
    ),
    "an outcome we do not know": file_with({**GOOD_ONCE, "outcome": "exploded"}),
    "outcome is empty": file_with({**GOOD_ONCE, "outcome": None}),
    "snooze time is not a time": file_with({**GOOD_ONCE, "snoozed_until": "later"}),
    "snooze time has no zone": file_with(
        {**GOOD_REPEAT, "snoozed_until": "2027-01-01T07:35:00"}
    ),
    "finished and snoozed at once": file_with(
        {**GOOD_ONCE, "outcome": "missed", "snoozed_until": "2027-01-01T07:35:00+00:00"}
    ),
    "two alarms share an id": file_with(GOOD_ONCE, {**GOOD_REPEAT, "id": 1}),
    "one-off and repeating at once": file_with({**GOOD_REPEAT, "at": GOOD_ONCE["at"]}),
    "neither one-off nor repeating": file_with({"id": 1, "label": "x"}),
    "clock out of range": file_with({**GOOD_REPEAT, "clock": "25:00"}),
    "clock with seconds": file_with({**GOOD_REPEAT, "clock": "09:00:30"}),
    "no days": file_with({**GOOD_REPEAT, "days": []}),
    "day out of range": file_with({**GOOD_REPEAT, "days": [7]}),
    "days are names": file_with({**GOOD_REPEAT, "days": ["mon"]}),
    "days is text": file_with({**GOOD_REPEAT, "days": "0,2"}),
    "no after": file_with({k: v for k, v in GOOD_REPEAT.items() if k != "after"}),
}


def test_the_good_examples_really_are_readable(store):
    store.folder.mkdir(parents=True)
    store.path.write_text(file_with(GOOD_ONCE, GOOD_REPEAT))
    assert [alarm.id for alarm in store.load()] == [1, 2]

    snoozed = {**GOOD_ONCE, "snoozed_until": "2027-01-01T07:35:00+00:00"}
    missed = {**GOOD_REPEAT, "outcome": "missed"}
    store.path.write_text(file_with(snoozed, missed))
    assert [alarm.id for alarm in store.load()] == [1, 2]


@pytest.mark.parametrize("content", UNREADABLE.values(), ids=UNREADABLE.keys())
def test_an_unreadable_file_is_reported_and_never_changed(store, content):
    store.folder.mkdir(parents=True)
    data = content if isinstance(content, bytes) else content.encode()
    store.path.write_bytes(data)

    with pytest.raises(StoreError) as error:
        store.load()
    assert str(store.path) in str(error.value)
    assert "has not been changed" in str(error.value)

    with pytest.raises(StoreError):
        store.add("new", at=LATER)
    with pytest.raises(StoreError):
        store.remove(1)
    assert store.path.read_bytes() == data


# --- two commands at once --------------------------------------------------


def test_a_second_writer_waits_for_the_first(store):
    finished = threading.Event()

    def second_writer():
        reopened(store).add("second", at=LATER)
        finished.set()

    with store.editing() as contents:
        thread = threading.Thread(target=second_writer)
        thread.start()
        # It must still be waiting. Without the lock it would be done in a
        # few milliseconds, and its alarm would then be overwritten below.
        assert not finished.wait(0.3)
        contents.alarms.append(Alarm(contents.next_id, "first", at=LATER))
        contents.next_id += 1

    thread.join(timeout=10)
    assert finished.is_set()
    alarms = store.load()
    assert [(alarm.id, alarm.label) for alarm in alarms] == [(1, "first"), (2, "second")]


ADD_TWENTY = """
import sys
from datetime import UTC, datetime
from pathlib import Path
from alarm_clock.store import Store

store = Store(Path(sys.argv[1]))
for number in range(20):
    store.add(f"{sys.argv[2]}-{number}", at=datetime(2027, 1, 1, tzinfo=UTC))
"""


def test_six_processes_adding_at_once_lose_nothing(store):
    writers = [
        subprocess.Popen(
            [sys.executable, "-c", ADD_TWENTY, str(store.folder), str(number)],
            env=CHILD_ENV,
        )
        for number in range(6)
    ]
    for writer in writers:
        assert writer.wait(timeout=60) == 0

    alarms = store.load()
    assert len(alarms) == 120
    assert sorted(alarm.id for alarm in alarms) == list(range(1, 121))
    assert len({alarm.label for alarm in alarms}) == 120


# --- only one watcher ------------------------------------------------------


def test_watcher_lock_shows_a_watcher_is_running_and_then_that_it_is_not(store):
    assert not store.watcher_running()
    with store.watcher_lock():
        assert store.watcher_running()
        assert reopened(store).watcher_running()
    assert not store.watcher_running()


def test_a_second_watcher_is_refused(store):
    with store.watcher_lock():
        with pytest.raises(WatcherAlreadyRunning, match="already running"):
            with reopened(store).watcher_lock():
                pytest.fail("a second watcher was let in")
    # And once the first has gone, a new one can start.
    with reopened(store).watcher_lock():
        pass


def test_a_watcher_that_starts_while_a_command_is_looking_waits_and_gets_in(store):
    # `add` and `list` hold the watcher lock for an instant while they look
    # for a watcher. Here that instant is stretched to 0.15 seconds. The
    # watcher must wait it out, not report that another watcher is running.
    store.folder.mkdir(parents=True)
    with open(store.folder / "watcher.lock", "a") as looking:
        fcntl.flock(looking, fcntl.LOCK_SH)
        done_looking = threading.Timer(0.15, fcntl.flock, [looking, fcntl.LOCK_UN])
        done_looking.start()
        try:
            started = monotonic()
            with store.watcher_lock():
                assert monotonic() - started >= 0.1  # it did have to wait
                assert store.watcher_running()
        finally:
            done_looking.cancel()
            done_looking.join()


def test_a_real_second_watcher_is_refused_after_a_short_wait_not_at_once_or_never(store):
    with store.watcher_lock():
        started = monotonic()
        with pytest.raises(WatcherAlreadyRunning):
            with reopened(store).watcher_lock():
                pytest.fail("a second watcher was let in")
        assert 0.25 <= monotonic() - started < 2


HOLD_WATCHER_LOCK = """
import sys
import time
from pathlib import Path
from alarm_clock.store import Store

with Store(Path(sys.argv[1])).watcher_lock():
    print("ready", flush=True)
    time.sleep(60)
"""


def test_a_watcher_in_another_process_is_seen_and_a_killed_one_leaves_no_lock(store):
    watcher = subprocess.Popen(
        [sys.executable, "-c", HOLD_WATCHER_LOCK, str(store.folder)],
        stdout=subprocess.PIPE,
        text=True,
        env=CHILD_ENV,
    )
    try:
        assert watcher.stdout.readline().strip() == "ready"
        assert store.watcher_running()
        with pytest.raises(WatcherAlreadyRunning):
            with store.watcher_lock():
                pytest.fail("a second watcher was let in")

        watcher.kill()  # no chance to clean up after itself
        watcher.wait(timeout=10)

        assert not store.watcher_running()
        with store.watcher_lock():
            pass
    finally:
        watcher.kill()
        watcher.wait(timeout=10)
        watcher.stdout.close()

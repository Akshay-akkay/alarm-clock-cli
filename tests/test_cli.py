import json
import subprocess
import sys
from datetime import time, timedelta
from pathlib import Path

import pytest
from conftest import CHILD_ENV, KOLKATA, ist

from alarm_clock import watcher
from alarm_clock.cli import HOME_VARIABLE, SOUND_VARIABLE, default_folder, main
from alarm_clock.ringer import AFPLAY
from alarm_clock.schedule import EVERY_DAY
from alarm_clock.store import Alarm, Outcome, Store

# A Thursday evening. The same moment as the example in DESIGN.md.
NOW = ist(2026, 12, 17, 21, 48)


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def alarm(folder, capsys):
    """Run one `alarm` command at a fixed time. Returns (exit code, stdout, stderr)."""

    def run(*argv, now=NOW):
        code = main(list(argv), now=now, tz=KOLKATA, folder=folder)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def stored(folder):
    return Store(folder).load()


# --- add -------------------------------------------------------------------


def test_add_a_clock_time_says_exactly_when_it_rings(alarm, folder):
    code, out, _ = alarm("add", "07:30", "--label", "Standup")

    assert code == 0
    assert out == "Added alarm 1 (Standup). Rings Fri 18 Dec 07:30 (in 9h 42m).\n"
    assert stored(folder) == [Alarm(1, "Standup", at=ist(2026, 12, 18, 7, 30))]


def test_add_a_time_still_to_come_today_is_today(alarm, folder):
    code, out, _ = alarm("add", "11:30pm")

    assert code == 0
    assert out == "Added alarm 1. Rings Thu 17 Dec 23:30 (in 1h 42m).\n"
    assert stored(folder) == [Alarm(1, "", at=ist(2026, 12, 17, 23, 30))]


def test_add_a_delay(alarm, folder):
    code, out, _ = alarm("add", "10m", "-l", "Tea")

    assert code == 0
    assert out == "Added alarm 1 (Tea). Rings Thu 17 Dec 21:58 (in 10m).\n"
    assert stored(folder) == [Alarm(1, "Tea", at=NOW + timedelta(minutes=10))]


def test_add_daily(alarm, folder):
    code, out, _ = alarm("add", "09:00", "--daily", "--label", "Standup")

    assert code == 0
    assert out == (
        "Added alarm 1 (Standup). Rings Fri 18 Dec 09:00 (in 11h 12m), then every day.\n"
    )
    assert stored(folder) == [
        Alarm(1, "Standup", clock=time(9, 0), days=EVERY_DAY, after=NOW)
    ]


def test_add_chosen_days_rings_on_the_next_chosen_day(alarm, folder):
    code, out, _ = alarm("add", "09:00", "--days", "sat,mon", "--label", "Review")

    assert code == 0
    assert out == (
        "Added alarm 1 (Review). Rings Sat 19 Dec 09:00 (in 1d 11h), "
        "then every mon, sat.\n"
    )
    assert stored(folder) == [
        Alarm(1, "Review", clock=time(9, 0), days=frozenset({0, 5}), after=NOW)
    ]


def test_add_tidies_the_label(alarm, folder):
    alarm("add", "10m", "--label", "  stand\tup\n now  ")
    assert stored(folder)[0].label == "stand up now"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("add", "tomorrow"), "Can't read 'tomorrow' as a time"),
        (("add", "25:00"), "the hour must be 0 to 23"),
        (("add", "07:30", "--days", "mon,funday"), "Can't read 'funday' as a day"),
        (("add", "07:30", "--days", ""), "as a day"),
        (("add", "10m", "--daily"), "can't be combined with --daily or --days"),
        (("add", "10m", "--days", "mon"), "can't be combined with --daily or --days"),
        (("add", "10m", "--label", "red \x1b[31m alert"), "control characters"),
    ],
)
def test_add_typed_wrongly_explains_and_stores_nothing(alarm, folder, argv, message):
    code, out, err = alarm(*argv)

    assert code == 2
    assert out == ""
    assert err.startswith("alarm: ")
    assert message in err
    assert not folder.exists()


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("add",),
        ("add", "07:30", "--daily", "--days", "mon"),
        ("remove", "three"),
        ("snooze",),
    ],
)
def test_argparse_refuses_malformed_commands(alarm, folder, argv):
    with pytest.raises(SystemExit) as exit_info:
        alarm(*argv)
    assert exit_info.value.code == 2
    assert not folder.exists()


# --- the "no watcher" note -------------------------------------------------


def test_add_and_list_warn_when_no_watcher_is_running(alarm):
    _, _, err = alarm("add", "10m")
    assert "no watcher is running" in err
    assert "alarm run" in err

    _, _, err = alarm("list")
    assert "no watcher is running" in err


def test_add_and_list_say_nothing_extra_while_a_watcher_is_running(alarm, folder):
    with Store(folder).watcher_lock():
        assert alarm("add", "10m")[2] == ""
        assert alarm("list")[2] == ""


# --- list ------------------------------------------------------------------


def test_list_with_no_alarms_says_how_to_add_one(alarm, folder):
    code, out, err = alarm("list")

    assert code == 0
    assert out == 'No alarms. Add one with: alarm add 07:30 --label "Standup"\n'
    assert err == ""
    assert not folder.exists()


def test_list_shows_the_soonest_first(alarm):
    alarm("add", "07:30", "--label", "Standup")
    alarm("add", "10m", "--label", "Tea")
    alarm("add", "09:00", "--days", "mon,wed,fri", "--label", "Review")
    alarm("add", "06:00", "--daily")

    code, out, _ = alarm("list")

    assert code == 0
    assert out.splitlines() == [
        "ID  WHEN                           REPEATS      LABEL",
        "2   Thu 17 Dec 21:58 (in 10m)      once         Tea",
        "4   Fri 18 Dec 06:00 (in 8h 12m)   daily",
        "1   Fri 18 Dec 07:30 (in 9h 42m)   once         Standup",
        "3   Fri 18 Dec 09:00 (in 11h 12m)  mon,wed,fri  Review",
    ]


def test_list_counts_down_as_time_passes(alarm):
    alarm("add", "07:30")
    _, out, _ = alarm("list", now=ist(2026, 12, 18, 7, 29, 15))
    assert "Fri 18 Dec 07:30 (in 45s)" in out


def test_list_shows_a_one_off_that_is_due_and_not_yet_rung(alarm):
    alarm("add", "10m", "--label", "Tea")
    _, out, _ = alarm("list", now=NOW + timedelta(minutes=13))
    assert "due now (3m late)" in out


def test_list_shows_a_missed_one_off_as_missed(alarm):
    alarm("add", "10m", "--label", "Tea")
    _, out, _ = alarm("list", now=NOW + timedelta(hours=1))
    assert out.splitlines()[1].split() == ["1", "missed", "Thu", "17", "Dec", "21:58", "once", "Tea"]


def test_list_shows_the_next_time_and_how_many_a_repeating_alarm_missed(alarm):
    alarm("add", "09:00", "--daily", "--label", "Standup")
    _, out, _ = alarm("list", now=NOW + timedelta(days=3))
    assert "Mon 21 Dec 09:00 (in 11h 12m), missed 3" in out


def test_list_shows_earlier_misses_even_when_todays_alarm_is_still_due(alarm):
    # "It is never dropped silently": the 18th and 19th were missed, and the
    # 20th is three minutes late and can still ring.
    alarm("add", "09:00", "--daily", "--label", "Standup")
    _, out, _ = alarm("list", now=ist(2026, 12, 20, 9, 3))
    assert "due now (3m late), missed 2" in out


def test_list_does_not_mention_misses_when_there_are_none(alarm):
    alarm("add", "09:00", "--daily")
    _, out, _ = alarm("list", now=ist(2026, 12, 18, 9, 3))
    assert "due now (3m late)" in out
    assert "missed" not in out


def test_list_shows_a_snoozed_alarm_with_the_time_it_will_ring_again(alarm, folder):
    alarm("add", "10m", "--label", "Tea")
    [tea] = stored(folder)
    Store(folder).apply({1: tea.snoozed(tea.at, NOW + timedelta(minutes=17))})

    _, out, _ = alarm("list", now=NOW + timedelta(minutes=13))

    assert out.splitlines()[1] == "1   Thu 17 Dec 22:05 (in 4m), snoozed  once     Tea"


@pytest.mark.parametrize("outcome", [Outcome.MISSED, Outcome.UNANSWERED])
def test_list_keeps_showing_a_one_off_that_was_missed_or_went_unanswered(
    alarm, folder, outcome
):
    alarm("add", "10m", "--label", "Tea")
    [tea] = stored(folder)
    Store(folder).apply({1: tea.resolved(tea.at, outcome)})

    _, out, _ = alarm("list", now=NOW + timedelta(days=2))

    assert out.splitlines()[1].split() == [
        "1", outcome.value, "Thu", "17", "Dec", "21:58", "once", "Tea",
    ]  # fmt: skip


def test_list_shows_how_a_repeating_alarm_last_ended(alarm, folder):
    alarm("add", "09:00", "--daily", "--label", "Standup")
    [standup] = stored(folder)
    Store(folder).apply({1: standup.resolved(ist(2026, 12, 18, 9, 0), Outcome.UNANSWERED)})

    _, out, _ = alarm("list", now=ist(2026, 12, 18, 9, 30))

    assert "Sat 19 Dec 09:00 (in 23h 30m), last: unanswered" in out


def test_list_says_nothing_about_last_time_for_an_alarm_that_has_not_rung(alarm):
    alarm("add", "09:00", "--daily")
    _, out, _ = alarm("list")
    assert "last:" not in out
    assert "snoozed" not in out


# --- remove ----------------------------------------------------------------


def test_remove(alarm, folder):
    alarm("add", "07:30", "--label", "Standup")
    alarm("add", "10m")

    assert alarm("remove", "1") == (0, "Removed alarm 1 (Standup).\n", "")
    assert alarm("remove", "2") == (0, "Removed alarm 2.\n", "")
    assert stored(folder) == []


def test_remove_an_unknown_id(alarm, folder):
    alarm("add", "10m")
    code, out, err = alarm("remove", "7")

    assert code == 1
    assert out == ""
    assert err == "alarm: No alarm with id 7. Run `alarm list` to see the ids.\n"
    assert len(stored(folder)) == 1


def test_a_removed_id_is_not_given_to_the_next_alarm(alarm):
    alarm("add", "10m")
    alarm("add", "20m")
    alarm("remove", "2")
    _, out, _ = alarm("add", "30m")
    assert out.startswith("Added alarm 3.")


# --- run -------------------------------------------------------------------
# The watcher itself is tested in test_watcher.py. These cover how the command
# starts it and what happens around it.


def test_run_stops_cleanly_on_ctrl_c(alarm, monkeypatch):
    def interrupted_at_once(store, ringer):
        raise KeyboardInterrupt

    monkeypatch.setattr(watcher, "run", interrupted_at_once)

    code, out, err = alarm("run")

    assert code == 0
    assert out == "\nStopped. Alarms won't ring until `alarm run` is started again.\n"
    assert err == ""


def test_run_watches_the_same_folder_the_other_commands_use(alarm, folder, monkeypatch):
    seen = []
    monkeypatch.setattr(watcher, "run", lambda store, ringer: seen.append(store))

    alarm("run")

    assert seen[0].folder == folder


def test_run_is_refused_while_another_watcher_is_running(alarm, folder):
    with Store(folder).watcher_lock():
        code, out, err = alarm("run")

    assert code == 1
    assert out == ""
    assert err == (
        "alarm: Another `alarm run` is already running. Use that one, or close it first.\n"
    )


@pytest.mark.parametrize(
    ("setting", "command"), [(None, AFPLAY), ("off", None), ("on", AFPLAY), ("", AFPLAY)]
)
def test_run_makes_the_real_sound_unless_it_is_switched_off(
    alarm, monkeypatch, setting, command
):
    seen = []
    monkeypatch.setattr(watcher, "run", lambda store, ringer: seen.append(ringer))
    if setting is None:
        monkeypatch.delenv(SOUND_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(SOUND_VARIABLE, setting)

    alarm("run")

    assert seen[0].command == command


def test_run_with_an_unreadable_alarm_file_stops_with_the_reason(alarm, folder):
    folder.mkdir()
    (folder / "alarms.json").write_text("{ not json")

    code, out, err = alarm("run")

    assert code == 1
    assert "has not been changed" in err
    assert (folder / "alarms.json").read_text() == "{ not json"
    assert not Store(folder).watcher_running()


# --- when the stored alarms cannot be read ---------------------------------


@pytest.mark.parametrize("argv", [("add", "10m"), ("list",), ("remove", "1")])
def test_an_unreadable_alarm_file_stops_every_command_and_is_left_alone(
    alarm, folder, argv
):
    folder.mkdir()
    path = folder / "alarms.json"
    path.write_text('{"version": 1, "alarms": [{"id": 1, "lab')

    code, out, err = alarm(*argv)

    assert code == 1
    assert out == ""
    assert str(path) in err
    assert "has not been changed" in err
    assert path.read_text() == '{"version": 1, "alarms": [{"id": 1, "lab'


@pytest.mark.parametrize(
    "at",
    ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59+00:00"],
    ids=["start of the calendar", "end of the calendar"],
)
@pytest.mark.parametrize("argv", [("add", "10m"), ("list",), ("remove", "1")])
def test_a_date_at_the_edge_of_the_calendar_is_an_error_message_not_a_traceback(
    alarm, folder, at, argv
):
    folder.mkdir()
    path = folder / "alarms.json"
    content = json.dumps(
        {"version": 1, "next_id": 2, "alarms": [{"id": 1, "label": "x", "at": at}]}
    )
    path.write_text(content)

    code, out, err = alarm(*argv)

    assert code == 1
    assert out == ""
    assert "has not been changed" in err
    assert path.read_text() == content


def test_a_folder_that_cannot_be_used_is_an_error_message_not_a_traceback(alarm, tmp_path):
    blocker = tmp_path / "data"
    blocker.write_text("a file where the folder should be")

    code, out, err = alarm("add", "10m")

    assert code == 1
    assert err.startswith("alarm: ")
    assert blocker.read_text() == "a file where the folder should be"


# --- when the time zone cannot be found ------------------------------------


def test_says_so_when_it_cannot_tell_the_time_zone(folder, capsys, monkeypatch):
    monkeypatch.setenv("TZ", "Not/AZone")

    code = main(["add", "09:00", "--daily"], now=NOW, folder=folder)

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.startswith("Added alarm 1.")
    assert "can't tell which time zone" in captured.err
    assert "TZ=" in captured.err


def test_says_nothing_about_the_time_zone_when_it_is_known(folder, capsys, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/London")

    main(["add", "09:00", "--daily"], now=NOW, folder=folder)

    assert "time zone" not in capsys.readouterr().err


# --- where the alarms are kept ---------------------------------------------


def test_default_folder(monkeypatch, tmp_path):
    monkeypatch.delenv(HOME_VARIABLE, raising=False)
    assert default_folder() == Path.home() / "Library/Application Support/alarm-clock"

    monkeypatch.setenv(HOME_VARIABLE, str(tmp_path))
    assert default_folder() == tmp_path


def test_the_real_program_end_to_end_with_the_real_clock(tmp_path):
    """Nothing injected: a separate process, the system clock and time zone."""
    env = {**CHILD_ENV, HOME_VARIABLE: str(tmp_path / "data")}

    def run(*argv):
        return subprocess.run(
            [sys.executable, "-m", "alarm_clock", *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    added = run("add", "90m", "--label", "Tea")
    assert added.returncode == 0, added.stderr
    assert added.stdout.startswith("Added alarm 1 (Tea). Rings ")
    assert "(in 1h 29m)" in added.stdout or "(in 1h 30m)" in added.stdout
    assert "no watcher is running" in added.stderr

    listed = run("list")
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.splitlines()[1].endswith("once     Tea")

    assert run("remove", "1").stdout == "Removed alarm 1 (Tea).\n"
    assert run("list").stdout.startswith("No alarms.")
    assert run("add", "nonsense").returncode == 2
    assert (tmp_path / "data" / "alarms.json").exists()

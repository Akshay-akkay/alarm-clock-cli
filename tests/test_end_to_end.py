"""The real program, end to end.

Every test here starts `python -m alarm_clock` as its own process, the way a
user would in two terminal tabs: one running `alarm run`, one typing commands.
Nothing is injected. The clock, the time zone, the file locks and the
processes are all real. Only two things differ from normal use: the alarms
live in a temporary folder, and the sound is switched off.

These are the slow tests, a few seconds each, because they wait for real time
to pass.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from conftest import CHILD_ENV

from alarm_clock import system_clock
from alarm_clock.cli import HOME_VARIABLE, SOUND_VARIABLE
from alarm_clock.schedule import EVERY_DAY
from alarm_clock.store import Outcome, Store

PROGRAM = [sys.executable, "-m", "alarm_clock"]


class Watching:
    """A running `alarm run`, with what it has printed so far."""

    def __init__(self, process, keys=None):
        self._process = process
        self._keys = keys  # the keyboard end, when stdin is a pseudo-terminal
        self._lines = []
        self._new_line = threading.Condition()
        self._searched = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self._process.stdout:
            with self._new_line:
                self._lines.append((datetime.now(UTC), line.rstrip("\n")))
                self._new_line.notify_all()

    @property
    def output(self):
        with self._new_line:
            return "\n".join(line for _, line in self._lines)

    def wait_for(self, text, timeout=20):
        """Wait until a line containing `text` is printed, looking only at
        lines not matched before. Returns (when it was seen, the line)."""
        give_up_at = time.monotonic() + timeout
        with self._new_line:
            while True:
                for index in range(self._searched, len(self._lines)):
                    if text in self._lines[index][1]:
                        self._searched = index + 1
                        return self._lines[index]
                remaining = give_up_at - time.monotonic()
                assert remaining > 0, (
                    f"never saw {text!r}. The watcher printed:\n"
                    + "\n".join(line for _, line in self._lines)
                )
                self._new_line.wait(remaining)

    def type(self, text):
        if self._keys is not None:
            os.write(self._keys, text.encode())
        else:
            self._process.stdin.write(text)
            self._process.stdin.flush()

    def is_running(self):
        return self._process.poll() is None

    def ctrl_c(self):
        self._process.send_signal(signal.SIGINT)
        return self._process.wait(timeout=20)

    def kill(self):
        """End it with no chance to clean up, like a crash or a power cut."""
        self._process.kill()
        self._process.wait(timeout=20)

    def close(self):
        if self.is_running():
            self._process.kill()
            self._process.wait(timeout=20)
        if self._process.stdin is not None:
            self._process.stdin.close()
        self._process.stdout.close()
        if self._keys is not None:
            os.close(self._keys)


class Program:
    def __init__(self, home):
        self.home = home
        self.store = Store(home)
        self._env = {**CHILD_ENV, HOME_VARIABLE: str(home), SOUND_VARIABLE: "off"}
        self._watchers = []

    def alarm(self, *argv):
        """Run one command to the end, as in a second terminal tab."""
        return subprocess.run(
            [*PROGRAM, *argv], env=self._env, capture_output=True, text=True, timeout=30
        )

    def run(self, terminal=False):
        """Start `alarm run`. With `terminal`, its stdin is a pseudo-terminal,
        as it is when a person runs it; otherwise it is a pipe."""
        keys = None
        if terminal:
            keys, stdin = os.openpty()
        else:
            stdin = subprocess.PIPE
        # A process inherits "ignore Ctrl+C" from whatever started it, and a
        # shell that runs the tests in the background (`pytest &`) sets exactly
        # that. The watcher would then never see the Ctrl+C these tests send.
        # A watcher in a terminal tab does not start that way, so make sure
        # this one does not either: a handler here means the default there.
        inherited = signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            process = subprocess.Popen(
                [*PROGRAM, "run"],
                env=self._env,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        finally:
            signal.signal(signal.SIGINT, inherited)
        if terminal:
            os.close(stdin)
        watching = Watching(process, keys)
        self._watchers.append(watching)
        return watching

    def close(self):
        for watching in self._watchers:
            watching.close()


@pytest.fixture
def program(tmp_path):
    program = Program(tmp_path / "data")
    yield program
    program.close()


def test_an_alarm_set_from_another_terminal_rings_on_time_once_and_only_once(program):
    """The core promise, with nothing faked."""
    watching = program.run()
    watching.wait_for("Watching 0 alarms.")

    added = program.alarm("add", "2s", "--label", "Tea")
    assert added.returncode == 0, added.stderr
    assert "no watcher" not in added.stderr
    [tea] = program.store.load()

    watching.wait_for("Picked up alarm 1 (Tea).")
    rang_at, line = watching.wait_for("ALARM ")
    assert line.endswith(": alarm 1 (Tea)")  # and not called late
    # Not early, and within two looks at the clock of the moment it was due.
    assert timedelta(0) <= rang_at - tea.at < timedelta(seconds=3)

    watching.wait_for("Press Enter to dismiss")
    watching.type("\n")
    watching.wait_for("Dismissed.")

    time.sleep(3)  # three more looks at the clock: it must not ring again
    assert watching.ctrl_c() == 0
    assert watching.output.count("ALARM ") == 1
    assert "Stopped." in watching.output
    assert program.alarm("list").stdout.startswith("No alarms.")


def test_on_a_real_terminal_a_stray_enter_is_ignored_and_a_real_one_dismisses(program):
    watching = program.run(terminal=True)
    watching.wait_for("Watching 0 alarms.")
    watching.type("\n\n")  # Enter bumped while the watcher sat idle

    assert program.alarm("add", "2s", "--label", "Tea").returncode == 0
    watching.wait_for("Press Enter to dismiss")

    time.sleep(1.5)
    assert "Dismissed." not in watching.output  # still ringing
    assert watching.is_running()

    watching.type("\n")
    watching.wait_for("Dismissed.")
    assert program.store.load() == []


def test_an_alarm_missed_while_no_watcher_ran_is_reported_and_does_not_ring(program):
    program.store.add("Standup", at=system_clock.now() - timedelta(hours=1))

    watching = program.run()
    watching.wait_for("Missed alarm 1 (Standup): it was due")
    time.sleep(2)
    assert watching.ctrl_c() == 0

    assert "ALARM " not in watching.output
    assert watching.output.count("Missed alarm 1") == 1
    assert program.store.load()[0].outcome is Outcome.MISSED
    listed = program.alarm("list").stdout
    assert "missed" in listed
    assert "Standup" in listed


def test_a_slightly_late_alarm_rings_and_says_so_and_a_snooze_is_saved(program):
    program.store.add("Standup", at=system_clock.now() - timedelta(minutes=3))

    watching = program.run()
    _, line = watching.wait_for("ALARM ")
    assert line.endswith(": alarm 1 (Standup), 3m late")
    watching.wait_for("Press Enter to dismiss")
    watching.type("s\n")
    watching.wait_for("Snoozed until")
    answered_at = system_clock.now()
    assert watching.ctrl_c() == 0

    # The snooze is on disk, five minutes from the answer, with no watcher running.
    [standup] = program.store.load()
    assert abs(standup.snoozed_until - (answered_at + timedelta(minutes=5))) < timedelta(
        seconds=5
    )
    assert ", snoozed" in program.alarm("list").stdout


def test_a_repeating_alarm_rings_for_today_and_moves_on_to_tomorrow(program):
    # Daily, at the local clock time it was two minutes ago, created yesterday.
    now = system_clock.now()
    two_minutes_ago = (now - timedelta(minutes=2)).astimezone(system_clock.local_zone())
    clock = two_minutes_ago.time().replace(second=0, microsecond=0)
    program.store.add("Standup", clock=clock, days=EVERY_DAY, after=now - timedelta(days=1))

    watching = program.run()
    _, line = watching.wait_for("ALARM ")
    assert line.startswith(f"ALARM {clock:%H:%M}: alarm 1 (Standup), 2m")
    watching.wait_for("Press Enter to dismiss")
    watching.type("\n")
    watching.wait_for("Dismissed.")
    time.sleep(2)
    assert watching.ctrl_c() == 0

    assert watching.output.count("ALARM ") == 1
    [standup] = program.store.load()
    assert standup.outcome is Outcome.DISMISSED
    assert now - timedelta(minutes=3) <= standup.after <= now
    listed = program.alarm("list").stdout
    assert "(in 23h 5" in listed
    assert "last: dismissed" in listed


def test_a_second_watcher_is_refused_and_the_first_carries_on(program):
    first = program.run()
    first.wait_for("Watching 0 alarms.")

    second = program.alarm("run")

    assert second.returncode == 1
    assert "Another `alarm run` is already running" in second.stderr
    assert first.is_running()
    assert program.alarm("add", "1s").returncode == 0
    first.wait_for("ALARM ")  # and the first one still rings


def test_a_watcher_killed_while_ringing_loses_nothing_and_the_next_one_rings_it(program):
    """DESIGN.md, D6. Nothing is recorded until the ring ends, so a crash
    during the ring means it rings again. It is never lost in silence."""
    assert program.alarm("add", "1s", "--label", "Tea").returncode == 0
    first = program.run()
    first.wait_for("Press Enter to dismiss")
    before = program.store.path.read_bytes()

    first.kill()

    assert program.store.path.read_bytes() == before
    second = program.run()  # the dead watcher's lock is gone with it
    second.wait_for("Watching 1 alarm.")
    _, line = second.wait_for("ALARM ")
    assert "alarm 1 (Tea)" in line
    second.wait_for("Press Enter to dismiss")
    second.type("\n")
    second.wait_for("Dismissed.")
    assert program.store.load() == []

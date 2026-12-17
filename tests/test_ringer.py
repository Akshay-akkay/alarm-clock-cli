"""The ringer, with a pipe or a pseudo-terminal for a keyboard and small shell
commands for a sound player. No test here makes a real sound."""

import io
import os
import shutil
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from alarm_clock import ringer as ringer_module
from alarm_clock.ringer import AFPLAY, PROMPT, Answer, Ringer


class Keyboard:
    """A pipe standing in for stdin."""

    def __init__(self):
        read_end, self._write_end = os.pipe()
        self.stdin = os.fdopen(read_end, "rb", buffering=0)
        self._timers = []

    def type(self, text):
        os.write(self._write_end, text.encode())

    def type_later(self, text, after):
        timer = threading.Timer(after, self.type, [text])
        timer.start()
        self._timers.append(timer)

    def hang_up(self):
        os.close(self._write_end)
        self._write_end = None

    def close(self):
        for timer in self._timers:
            timer.cancel()
            timer.join()
        if self._write_end is not None:
            os.close(self._write_end)
        self.stdin.close()


@pytest.fixture
def keyboard():
    keyboard = Keyboard()
    yield keyboard
    keyboard.close()


@pytest.fixture
def out():
    return io.StringIO()


def silent_ringer(keyboard, out, timeout=0.3):
    return Ringer(command=None, timeout=timeout, stdin=keyboard.stdin, out=out)


def is_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for(path, timeout=5.0):
    give_up_at = time.monotonic() + timeout
    while not (path.exists() and path.read_text().strip()):
        assert time.monotonic() < give_up_at, f"{path} never appeared"
        time.sleep(0.01)
    return path.read_text()


# --- the answer ------------------------------------------------------------


def test_shows_the_lines_and_then_how_to_answer(keyboard, out):
    keyboard.type("\n")
    silent_ringer(keyboard, out).ring(["ALARM 09:00: alarm 1 (Standup)", "ALARM 09:00: alarm 2"])

    assert out.getvalue() == (
        f"ALARM 09:00: alarm 1 (Standup)\nALARM 09:00: alarm 2\n{PROMPT}\n"
    )


def test_enter_dismisses(keyboard, out):
    keyboard.type("\n")
    assert silent_ringer(keyboard, out).ring(["ALARM"]) is Answer.DISMISSED


@pytest.mark.parametrize("typed", ["s\n", "S\n", "snooze\n", "  s  \n", "s\r\n"])
def test_s_then_enter_snoozes(keyboard, out, typed):
    keyboard.type(typed)
    assert silent_ringer(keyboard, out).ring(["ALARM"]) is Answer.SNOOZED


def test_an_answer_typed_while_it_rings_ends_the_ring_at_once(keyboard, out):
    keyboard.type_later("\n", after=0.15)
    started = time.monotonic()

    answer = silent_ringer(keyboard, out, timeout=30).ring(["ALARM"])

    assert answer is Answer.DISMISSED
    assert 0.1 <= time.monotonic() - started < 5


def test_no_answer_stops_by_itself_after_the_timeout(keyboard, out):
    started = time.monotonic()

    answer = silent_ringer(keyboard, out, timeout=0.3).ring(["ALARM"])

    assert answer is Answer.UNANSWERED
    assert 0.3 <= time.monotonic() - started < 5


def test_the_default_timeout_is_two_minutes():
    assert Ringer().timeout == 120


def test_anything_else_keeps_ringing_and_asks_again(keyboard, out):
    keyboard.type("what\n")
    keyboard.type_later("\n", after=0.15)

    answer = silent_ringer(keyboard, out, timeout=30).ring(["ALARM"])

    assert answer is Answer.DISMISSED
    assert out.getvalue().count(PROMPT) == 2


def test_anything_else_is_not_an_answer(keyboard, out):
    keyboard.type("what\nyes\n")
    assert silent_ringer(keyboard, out).ring(["ALARM"]) is Answer.UNANSWERED


def test_a_mistyped_line_does_not_restart_the_time_limit(keyboard, out):
    # One second in all. A slip at 0.8 seconds must not buy another second.
    keyboard.type_later("what\n", after=0.8)
    started = time.monotonic()

    answer = silent_ringer(keyboard, out, timeout=1.0).ring(["ALARM"])

    assert answer is Answer.UNANSWERED
    assert out.getvalue().count(PROMPT) == 2  # the slip was seen
    assert 1.0 <= time.monotonic() - started < 1.5


def test_half_a_line_is_not_an_answer_until_enter(keyboard, out):
    keyboard.type("s")
    keyboard.type_later("\n", after=0.15)
    assert silent_ringer(keyboard, out, timeout=30).ring(["ALARM"]) is Answer.SNOOZED


def test_two_answers_sent_together_answer_two_rings(keyboard, out):
    keyboard.type("s\n\n")
    ringer = silent_ringer(keyboard, out)

    assert ringer.ring(["first"]) is Answer.SNOOZED
    assert ringer.ring(["second"]) is Answer.DISMISSED
    assert ringer.ring(["third"]) is Answer.UNANSWERED


# --- when there is no keyboard to read -------------------------------------


def test_a_closed_stdin_rings_for_the_full_time_and_says_why(keyboard, out):
    # Reading a closed stdin answers "nothing" at once, every time. That must
    # not be taken for Enter, and must not spin.
    keyboard.hang_up()
    started = time.monotonic()

    answer = silent_ringer(keyboard, out, timeout=0.3).ring(["ALARM"])

    assert answer is Answer.UNANSWERED
    assert 0.3 <= time.monotonic() - started < 5
    assert out.getvalue().count("Can't read the keyboard") == 1


def test_a_stdin_that_is_not_a_real_file_is_treated_the_same(out):
    not_a_file = io.StringIO("\n")  # has no file descriptor
    ringer = Ringer(command=None, timeout=0.2, stdin=not_a_file, out=out)

    assert ringer.ring(["ALARM"]) is Answer.UNANSWERED
    assert "Can't read the keyboard" in out.getvalue()


# --- a real terminal -------------------------------------------------------


@pytest.fixture
def terminal():
    """A pseudo-terminal. Writing to `keys` is typing on its keyboard."""
    keys, terminal_end = os.openpty()
    stdin = os.fdopen(terminal_end, "rb", buffering=0)
    yield keys, stdin
    stdin.close()
    os.close(keys)


def test_an_enter_typed_before_the_ring_does_not_dismiss_it(terminal, out):
    # The watcher sits in a tab for hours. A stray Enter in that tab must not
    # silently dismiss the next alarm the moment it rings.
    keys, stdin = terminal
    os.write(keys, b"\n\n")
    time.sleep(0.05)
    ringer = Ringer(command=None, timeout=0.3, stdin=stdin, out=out)

    assert ringer.ring(["ALARM"]) is Answer.UNANSWERED


def test_an_enter_typed_during_the_ring_on_a_terminal_dismisses_it(terminal, out):
    keys, stdin = terminal
    os.write(keys, b"s\n")  # typed too early: must not count as a snooze
    time.sleep(0.05)
    typing = threading.Timer(0.2, os.write, [keys, b"\n"])
    typing.start()
    try:
        ringer = Ringer(command=None, timeout=30, stdin=stdin, out=out)
        assert ringer.ring(["ALARM"]) is Answer.DISMISSED
    finally:
        typing.cancel()
        typing.join()


CTRL_D = b"\x04"


def test_ctrl_d_on_a_terminal_is_ignored_and_enter_still_dismisses(terminal, out):
    # Ctrl+D makes one read come back empty. That is not the end of the
    # keyboard, and must not leave the alarm impossible to answer.
    keys, stdin = terminal
    typing = [
        threading.Timer(0.15, os.write, [keys, CTRL_D]),
        threading.Timer(0.4, os.write, [keys, b"\n"]),
    ]
    for timer in typing:
        timer.start()
    try:
        ringer = Ringer(command=None, timeout=30, stdin=stdin, out=out)
        assert ringer.ring(["ALARM"]) is Answer.DISMISSED
    finally:
        for timer in typing:
            timer.cancel()
            timer.join()

    assert "Can't read the keyboard" not in out.getvalue()


def test_ctrl_d_alone_is_not_an_answer(terminal, out):
    keys, stdin = terminal
    typing = threading.Timer(0.1, os.write, [keys, CTRL_D + CTRL_D])
    typing.start()
    try:
        ringer = Ringer(command=None, timeout=0.5, stdin=stdin, out=out)
        assert ringer.ring(["ALARM"]) is Answer.UNANSWERED
    finally:
        typing.cancel()
        typing.join()

    assert "Can't read the keyboard" not in out.getvalue()


def test_a_terminal_that_has_gone_away_rings_out_the_time_without_spinning(out):
    keys, terminal_end = os.openpty()
    stdin = os.fdopen(terminal_end, "rb", buffering=0)
    os.close(keys)  # the terminal window was closed
    try:
        cpu_before = time.process_time()
        started = time.monotonic()

        answer = Ringer(command=None, timeout=0.6, stdin=stdin, out=out).ring(["ALARM"])

        assert answer is Answer.UNANSWERED
        assert 0.6 <= time.monotonic() - started < 5
        assert time.process_time() - cpu_before < 0.3  # it waited, it did not spin
    finally:
        stdin.close()


# --- the time limit and a sleeping laptop ----------------------------------


class SettableClock:
    """The real wall clock, plus whatever the test adds to it."""

    def __init__(self):
        self.added = timedelta(0)

    def __call__(self):
        return datetime.now(UTC) + self.added

    def add_later(self, amount, after):
        timer = threading.Timer(after, setattr, [self, "added", amount])
        timer.start()
        return timer


def ring_on_a_side_thread(ringer, must_end_within):
    """Ring where a ring that never ends fails the test instead of hanging it.
    Returns the answer and how long the ring lasted."""
    answers = []
    thread = threading.Thread(
        target=lambda: answers.append(ringer.ring(["ALARM"])), daemon=True
    )
    started = time.monotonic()
    thread.start()
    thread.join(must_end_within)
    assert answers, f"still ringing after {must_end_within} seconds"
    return answers[0], time.monotonic() - started


def test_time_spent_asleep_counts_towards_the_limit(keyboard, out):
    # The steady clock stops while the laptop sleeps. If the lid closes during
    # a ring and opens three hours later, the ring must end, not carry on.
    clock = SettableClock()
    waking = clock.add_later(timedelta(hours=3), after=0.2)
    try:
        ringer = Ringer(command=None, timeout=120, stdin=keyboard.stdin, out=out, now=clock)

        answer, _ = ring_on_a_side_thread(ringer, must_end_within=5)

        assert answer is Answer.UNANSWERED
    finally:
        waking.cancel()
        waking.join()


def test_setting_the_clock_back_does_not_make_a_ring_last_longer(keyboard, out):
    clock = SettableClock()
    setting_back = clock.add_later(timedelta(hours=-1), after=0.1)
    try:
        ringer = Ringer(command=None, timeout=0.5, stdin=keyboard.stdin, out=out, now=clock)

        answer, lasted = ring_on_a_side_thread(ringer, must_end_within=3)

        assert answer is Answer.UNANSWERED
        assert lasted >= 0.5
    finally:
        setting_back.cancel()
        setting_back.join()


def test_an_answer_still_ends_a_long_ring_at_once(keyboard, out):
    # Waiting happens in one-second looks at the clock. An answer must not
    # have to wait for the next look.
    keyboard.type_later("\n", after=0.3)
    started = time.monotonic()

    silent_ringer(keyboard, out, timeout=120).ring(["ALARM"])

    assert time.monotonic() - started < 0.9


# --- the sound -------------------------------------------------------------


def test_the_real_sound_and_player_exist_on_this_mac():
    player, sound = AFPLAY
    assert Ringer().command == AFPLAY
    assert shutil.which(player)
    assert os.path.exists(sound)


def test_the_sound_plays_over_and_over_until_answered_and_then_stops(
    keyboard, out, tmp_path
):
    log = tmp_path / "plays"
    player = ["/bin/sh", "-c", f"echo played >> '{log}'"]
    keyboard.type_later("\n", after=1.0)

    answer = Ringer(command=player, timeout=30, stdin=keyboard.stdin, out=out).ring(["ALARM"])

    assert answer is Answer.DISMISSED
    plays = log.read_text().count("played")
    assert plays >= 2
    time.sleep(0.6)
    assert log.read_text().count("played") == plays
    assert "\a" not in out.getvalue()


def test_a_sound_still_playing_is_cut_off_when_answered(keyboard, out, tmp_path):
    pid_file = tmp_path / "pid"
    long_sound = ["/bin/sh", "-c", f"echo $$ > '{pid_file}'; exec sleep 30"]
    keyboard.type_later("\n", after=0.3)
    started = time.monotonic()

    Ringer(command=long_sound, timeout=30, stdin=keyboard.stdin, out=out).ring(["ALARM"])

    assert time.monotonic() - started < 5
    assert not is_running(int(wait_for(pid_file)))


def test_ctrl_c_during_a_ring_stops_the_sound(keyboard, out, tmp_path, monkeypatch):
    pid_file = tmp_path / "pid"
    long_sound = ["/bin/sh", "-c", f"echo $$ > '{pid_file}'; exec sleep 30"]

    def ctrl_c_once_the_sound_is_playing(*args):
        wait_for(pid_file)
        raise KeyboardInterrupt

    monkeypatch.setattr(ringer_module.select, "select", ctrl_c_once_the_sound_is_playing)

    with pytest.raises(KeyboardInterrupt):
        Ringer(command=long_sound, timeout=30, stdin=keyboard.stdin, out=out).ring(["ALARM"])

    assert not is_running(int(pid_file.read_text()))


@pytest.mark.parametrize(
    "broken_player",
    [["/usr/bin/false"], ["/no/such/player", "sound.aiff"]],
    ids=["player fails", "player is missing"],
)
def test_a_sound_that_cannot_play_becomes_the_terminal_bell_and_says_so(
    keyboard, out, broken_player
):
    ringer = Ringer(command=broken_player, timeout=0.4, stdin=keyboard.stdin, out=out)

    assert ringer.ring(["ALARM"]) is Answer.UNANSWERED

    assert out.getvalue().count("terminal bell is used instead") == 1
    assert "\a" in out.getvalue()

    # It does not try the broken player again, or say it again, next time.
    bells = out.getvalue().count("\a")
    ringer.ring(["ALARM"])
    assert out.getvalue().count("terminal bell is used instead") == 1
    assert out.getvalue().count("\a") > bells


def test_with_no_sound_command_there_is_no_sound_and_no_bell(keyboard, out):
    silent_ringer(keyboard, out, timeout=0.3).ring(["ALARM"])

    assert "\a" not in out.getvalue()
    assert "terminal bell" not in out.getvalue()
